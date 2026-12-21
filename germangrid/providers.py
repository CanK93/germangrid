"""Gemini und OpenAI hinter einer Schnittstelle: generate(schema, prompt, pdf) -> Modellobjekt."""
import base64
import os
import random
import re
import threading
import time

import httpx
from pydantic import ValidationError

from .models import Discovery

RETRYABLE = {408, 429, 500, 502, 503, 504}


class ProviderError(RuntimeError):
    """Dieser Aufruf ist gescheitert; das Dokument wird im nächsten Lauf erneut versucht."""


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
    def __init__(self, client, model, *, attempts=5, per_minute=None):
        self.client, self.model, self.attempts = client, model, attempts
        self.limiter = Limiter(per_minute or float(os.getenv("GERMANGRID_RPM", "10")))
        self.calls = 0

    def post(self, url, body):
        last = ""
        for attempt in range(self.attempts):
            self.limiter.wait()
            self.calls += 1
            wait = 0.0
            try:
                r = self.client.post(url, json=body)
            except httpx.TransportError as exc:
                last = type(exc).__name__
            else:
                if r.is_success:
                    return r.json()
                last = f"HTTP {r.status_code}"
                if r.status_code in (401, 403) or (r.status_code == 429 and
                                                   re.search(r"PerDay|insufficient_quota", r.text)):
                    raise QuotaExhausted(f"{self.model}: {last} (Schlüssel oder Tageskontingent prüfen)")
                if r.status_code not in RETRYABLE:
                    raise ProviderError(f"{self.model}: {last}")
                header = r.headers.get("Retry-After", "")
                wait = float(header) if header.isdigit() else 0.0
            if attempt + 1 < self.attempts:
                time.sleep(min(120, max(wait, 8 * 2 ** attempt) + random.uniform(0, 3)))
        raise ProviderError(f"{self.model}: nach {self.attempts} Versuchen nicht erreichbar ({last})")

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
        super().__init__(client or httpx.Client(headers={"x-goog-api-key": secret}, timeout=180),
                         model or os.getenv("GERMANGRID_GEMINI_MODEL") or "gemini-3.5-flash-lite", **kw)
        if not re.fullmatch(r"[\w.\-]+", self.model):
            raise ValueError("Ungültige Gemini-Modell-ID")

    def generate(self, schema, prompt, pdf):
        body = {"contents": [{"role": "user", "parts": [
                    {"inlineData": {"mimeType": "application/pdf", "data": base64.b64encode(pdf).decode()}},
                    {"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 32000,
                                     "responseJsonSchema": schema.model_json_schema()}}
        data = self.post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent", body)
        candidate = (data.get("candidates") or [{}])[0]
        reason = candidate.get("finishReason")
        if reason == "MAX_TOKENS":
            raise Truncated(f"{self.model}: Antwort abgeschnitten")
        if reason != "STOP":
            raise ProviderError(f"{self.model}: keine vollständige Antwort ({reason})")
        parts = candidate.get("content", {}).get("parts", [])
        return self.parse(schema, "".join(p.get("text", "") for p in parts if not p.get("thought")))


class OpenAI(Provider):
    URL = "https://api.openai.com/v1/responses"

    def __init__(self, model=None, client=None, **kw):
        secret = os.getenv("OPENAI_API_KEY")
        if client is None and not secret:
            raise QuotaExhausted("OPENAI_API_KEY fehlt")
        super().__init__(client or httpx.Client(headers={"Authorization": f"Bearer {secret}"}, timeout=240),
                         model or os.getenv("GERMANGRID_OPENAI_MODEL") or "gpt-5.2", **kw)

    def respond(self, schema, content, tools=None):
        body = {"model": self.model, "store": False, "max_output_tokens": 32000,
                "input": [{"role": "user", "content": content}],
                "text": {"format": {"type": "json_schema", "name": schema.__name__, "strict": True,
                                    "schema": schema.model_json_schema()}}}
        if tools:
            body["tools"] = tools
        data = self.post(self.URL, body)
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
            "Bundeszuschuss, keine reinen Hochlastzeitfenster. URLs nie raten; ohne Treffer leere Liste. "
            "Ist nur die Seite mit den Netzentgelten auffindbar, trage sie in beide Felder ein."}],
            [{"type": "web_search"}])


def make_provider(name, model=None):
    return {"gemini": Gemini, "openai": OpenAI}[name](model)
