"""Gemini und OpenAI hinter einer Schnittstelle: generate(schema, prompt, pdf) -> Modellobjekt."""
import base64
import hashlib
import json
import os
import random
import re
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from pydantic import ValidationError

from .models import Discovery

RETRYABLE = {408, 429, 500, 502, 503, 504}


class ProviderError(RuntimeError):
    """Dieser Aufruf ist gescheitert; das Dokument wird im nächsten Lauf erneut versucht."""


class Unavailable(ProviderError):
    """Modell gerade überlastet oder nicht erreichbar: Ausweichmodell nehmen."""


class Truncated(ProviderError):
    """Antwort zu lang: Aufgabe teilen."""


class QuotaExhausted(ProviderError):
    """Tageskontingent verbraucht oder Schlüssel gesperrt: Lauf sauber beenden."""


class Limiter:
    def __init__(self, per_minute):
        self.gap, self.next, self.lock = 60 / per_minute, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            start = max(time.monotonic(), self.next)
            self.next = start + self.gap
        time.sleep(max(0, start - time.monotonic()))


class Provider:
    def __init__(self, client, model, *, attempts=3, per_minute=None):
        self.client, self.model, self.attempts = client, model, attempts
        self.limiter = Limiter(per_minute or float(os.getenv("GERMANGRID_RPM", "15")))
        self.calls = 0
        self.paused_until = 0.0
        self.exhausted = False
        self.local = threading.local()  # Verbrauch des laufenden Aufrufs, je Thread

    def count(self, **amounts):
        if not hasattr(self.local, "usage"):
            self.local.usage = Counter()
        self.local.usage.update({k: v or 0 for k, v in amounts.items()})

    def take_usage(self):
        usage, self.local.usage = getattr(self.local, "usage", Counter()), Counter()
        return usage

    def post(self, url, body):
        last = ""
        for attempt in range(self.attempts):
            self.limiter.wait()
            self.calls += 1
            self.count(requests=1)
            wait = 0.0
            try:
                r = self.client.post(url, json=body)
            except httpx.TransportError as exc:
                last = type(exc).__name__
                if isinstance(exc, httpx.ReadTimeout) and attempt:
                    break
            else:
                if r.is_success:
                    return r.json()
                last = f"HTTP {r.status_code}"
                if r.status_code in (401, 403) or (r.status_code == 429 and
                                                   re.search(r"PerDay|insufficient_quota", r.text)):
                    limit = re.search(r'"quotaValue":\s*"(\d+)"', r.text)
                    raise QuotaExhausted(f"{self.model}: {last} (" + (f"Tageslimit {limit[1]} Anfragen" if limit else
                                         "Schlüssel, Guthaben oder Tageskontingent prüfen") + ")")
                if r.status_code not in RETRYABLE:
                    raise ProviderError(f"{self.model}: {last}")
                header = r.headers.get("Retry-After", "")
                wait = float(header) if header.isdigit() else 0.0
            if attempt + 1 < self.attempts:
                time.sleep(min(120, max(wait, 8 * 2 ** attempt) + random.uniform(0, 3)))
        raise Unavailable(f"{self.model}: nicht erreichbar ({last})")

    @staticmethod
    def parse(schema, text):
        try:
            return schema.model_validate_json(text)
        except ValidationError as exc:
            raise ProviderError(f"Antwort passt nicht zum Schema ({exc.error_count()} Fehler)") from None


class Gemini(Provider):
    def __init__(self, model=None, client=None, **kw):
        secret = os.getenv("GEMINI_API_KEY")
        if client is None and not secret:
            raise QuotaExhausted("GEMINI_API_KEY fehlt")
        super().__init__(client or httpx.Client(headers={"x-goog-api-key": secret}, timeout=150),
                         model or "gemini-3.5-flash-lite", **kw)
        if not re.fullmatch(r"[\w.\-]+", self.model):
            raise ValueError("Ungültige Gemini-Modell-ID")

    def generate(self, schema, prompt, pdf):
        body = {"contents": [{"role": "user", "parts": [
                    {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(pdf).decode()}},
                    {"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 32000,
                                     "responseJsonSchema": schema.model_json_schema()}}
        data = self.post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent", body)
        used = data.get("usageMetadata", {})
        self.count(input=used.get("promptTokenCount"), output=used.get("candidatesTokenCount"), thinking=used.get("thoughtsTokenCount"))
        candidate = (data.get("candidates") or [{}])[0]
        reason = candidate.get("finishReason")
        if reason == "MAX_TOKENS":
            raise Truncated(f"{self.model}: Antwort abgeschnitten")
        if reason != "STOP":
            raise ProviderError(f"{self.model}: keine vollständige Antwort ({reason})")
        parts = candidate.get("content", {}).get("parts", [])
        return self.parse(schema, "".join(p.get("text", "") for p in parts if not p.get("thought")))


def all_required(schema):
    """OpenAI verlangt im strengen Modus alle Felder als Pflichtfelder ohne Vorgabewert."""
    if isinstance(schema, dict):
        out = {k: all_required(v) for k, v in schema.items() if k != "default"}
        return out | {"required": list(out["properties"])} if "properties" in out else out
    return [all_required(v) for v in schema] if isinstance(schema, list) else schema


class OpenAI(Provider):
    URL = "https://api.openai.com/v1/responses"

    def __init__(self, model=None, client=None, **kw):
        secret = os.getenv("OPENAI_API_KEY")
        if client is None and not secret:
            raise QuotaExhausted("OPENAI_API_KEY fehlt")
        super().__init__(client or httpx.Client(headers={"Authorization": f"Bearer {secret}"}, timeout=240),
                         model or os.getenv("GERMANGRID_OPENAI_MODEL") or "gpt-6-luna", **kw)

    def respond(self, schema, content, tools=None):
        body = {"model": self.model, "store": False, "max_output_tokens": 32000,
                "input": [{"role": "user", "content": content}],
                "text": {"format": {"type": "json_schema", "name": schema.__name__, "strict": True,
                                    "schema": all_required(schema.model_json_schema())}}}
        if tools:
            body["tools"] = tools
        data = self.post(self.URL, body)
        used = data.get("usage") or {}
        thinking = (used.get("output_tokens_details") or {}).get("reasoning_tokens") or 0
        self.count(input=used.get("input_tokens"), output=(used.get("output_tokens") or 0) - thinking, thinking=thinking)
        if data.get("status") != "completed":
            reason = (data.get("incomplete_details") or {}).get("reason")
            raise (Truncated if reason == "max_output_tokens" else ProviderError)(f"{self.model}: {reason}")
        return self.parse(schema, "".join(c["text"] for item in data["output"] if item.get("type") == "message"
                                          for c in item.get("content", []) if c.get("type") == "output_text"))

    def generate(self, schema, prompt, pdf):
        data = "data:application/pdf;base64," + base64.b64encode(pdf).decode()
        return self.respond(schema, [{"type": "input_file", "filename": "preisblatt.pdf", "file_data": data},
                                     {"type": "input_text", "text": prompt}])

    def search(self, name, year):
        return self.respond(Discovery, [{"type": "input_text", "text":
            f"Finde das Preisblatt Netzentgelte Strom {year} des deutschen Verteilnetzbetreibers {name}. "
            "Nur die offizielle Website des Betreibers. url: direkter PDF-Link. official_page: die Seite, auf der "
            "der Link steht. Endgültige Fassung vor vorläufiger. Kein Gas, keine fiktiven Entgelte ohne "
            "Bundeszuschuss, keine reinen Hochlastzeitfenster. URLs nie raten. "
            "Findest du das PDF nicht, trage die Seite mit den Netzentgelten in beide Felder ein, sonst die Startseite "
            "des Betreibers: Von dort wird automatisch weitergesucht. Nur ohne jede offizielle Website leere Liste."}],
            [{"type": "web_search"}])


class Models:
    """Modelle in Reihenfolge der Wahl. Ist eines überlastet oder sein Kontingent leer, übernimmt das nächste.

    Mit for_document() werden Antworten auf Platte gemerkt: Nach einem Abbruch wird nur der Rest neu angefragt.
    """

    def __init__(self, providers, folder=None):
        self.providers, self.folder, self.used = providers, folder and Path(folder), set()
        self.usage = defaultdict(Counter)

    def for_document(self, folder):
        return Models(self.providers, folder)

    def generate(self, schema, prompt, pdf):
        path = self.folder and self.folder / f"{hashlib.sha256(prompt.encode()).hexdigest()[:32]}.json"
        if path and path.exists():
            head, _, text = path.read_text(encoding="utf-8").partition("\n")
            model, _, usage = head.partition("\t")
            self.used.add(model)
            self.usage[model].update(json.loads(usage or "{}"))
            return schema.model_validate_json(text)
        error = None
        for round_ in range(3):
            for p in self.providers:
                pause = p.paused_until - time.monotonic()
                if p.exhausted or (pause > 0 and round_ == 0):
                    continue
                time.sleep(max(0, pause))  # ab der zweiten Runde das Ende der Störung abwarten
                p.take_usage()
                try:
                    try:
                        result = p.generate(schema, prompt, pdf)
                    finally:
                        spent = p.take_usage()
                        self.usage[p.model].update(spent)
                except QuotaExhausted as exc:
                    p.exhausted, error = True, exc
                except Unavailable as exc:
                    p.paused_until, error = time.monotonic() + 90, exc
                else:
                    self.used.add(p.model)
                    if path:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(f"{p.model}\t{json.dumps(spent)}\n{result.model_dump_json()}", encoding="utf-8")
                    return result
            if all(p.exhausted for p in self.providers):
                raise error if isinstance(error, QuotaExhausted) else QuotaExhausted("Kontingent aller Modelle verbraucht")
        raise error


def make_models(name, names=""):
    """names: Modell-IDs mit Komma, die erste ist die bevorzugte."""
    kind = {"gemini": Gemini, "openai": OpenAI}[name]
    return Models([kind(n.strip()) for n in names.split(",") if n.strip()] or [kind()])
