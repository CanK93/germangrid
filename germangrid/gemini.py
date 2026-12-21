"""Gemini Developer API adapter; direct PDF + JSON Schema, free-tier compatible."""
import base64
import os
import re
import time
import httpx
from .ai import extraction_prompt, AI
from .models import Extraction

class Gemini:
    def __init__(self, *, client=None, model=None):
        key=os.getenv("GEMINI_API_KEY")
        if client is None and not key:
            raise RuntimeError("GEMINI_API_KEY fehlt (Umgebungsvariable oder GitHub Actions Secret).")
        self.model=model or os.getenv("GERMANGRID_GEMINI_MODEL","gemini-3.8-flash")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", self.model):
            raise ValueError("Ungültige Gemini-Modell-ID")
        self.client=client or httpx.Client(headers={"x-goog-api-key":key},timeout=180)

    def discover(self,name,year):
        # Google Search grounding is not offered in the free API tier.
        if not os.getenv("OPENAI_API_KEY"):
            raise RuntimeError("Gemini Free Tier: Websuche nicht verfügbar. Quelle ergänzen oder OPENAI_API_KEY für Recherche setzen.")
        return AI().discover(name,year)

    def extract(self,name,year,pdf,feedback=""):
        body={
            "contents":[{"role":"user","parts":[
                {"text":extraction_prompt(name,year,feedback)},
                {"inlineData":{"mimeType":"application/pdf","data":base64.b64encode(pdf).decode("ascii")}}
            ]}],
            "generationConfig":{
                "responseMimeType":"application/json",
                "responseJsonSchema":Extraction.model_json_schema(),
                "maxOutputTokens":32000,
            }
        }
        url=f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        for attempt in range(3):
            try:
                r=self.client.post(url,json=body)
            except httpx.TransportError:
                if attempt==2: raise RuntimeError("Gemini: Netzwerkfehler") from None
                time.sleep(2**attempt)
                continue
            if (r.status_code==429 or r.status_code>=500) and attempt<2:
                retry=r.headers.get("Retry-After","")
                time.sleep(min(60,max(2**attempt,int(retry) if retry.isdigit() else 0)))
                continue
            if r.is_error:
                # Do not log request/response bodies or headers, which may contain secrets.
                raise RuntimeError(f"Gemini HTTP {r.status_code}; Kontingent, Modell und API-Zugang prüfen")
            data=r.json()
            candidates=data.get("candidates",[])
            if not candidates or candidates[0].get("finishReason")!="STOP":
                raise RuntimeError("Gemini: keine vollständige Modellantwort")
            parts=candidates[0].get("content",{}).get("parts",[])
            content="".join(p.get("text","") for p in parts if not p.get("thought"))
            return Extraction.model_validate_json(content)
        raise RuntimeError("Gemini: keine Antwort")
