"""Gemini Developer API adapter; direct PDF + JSON Schema, free-tier compatible."""
import base64
import os
import re
import random
import time
import httpx
from .ai import extraction_prompt, AI
from .models import Extraction

FREE_MODELS = ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")
RETRYABLE = {429, 500, 502, 503, 504}

class Gemini:
    def __init__(self, *, client=None, model=None):
        key=os.getenv("GEMINI_API_KEY")
        if client is None and not key:
            raise RuntimeError("GEMINI_API_KEY fehlt (Umgebungsvariable oder GitHub Actions Secret).")
        self.requested_model=model or os.getenv("GERMANGRID_GEMINI_MODEL") or FREE_MODELS[0]
        self.model=self.requested_model
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", self.model):
            raise ValueError("Ungültige Gemini-Modell-ID")
        self.client=client or httpx.Client(headers={"x-goog-api-key":key},timeout=150)
        self.attempts=[]
        self.models=tuple(dict.fromkeys((self.requested_model,*FREE_MODELS))) if self.requested_model in FREE_MODELS else (self.requested_model,)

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
        # Retry temporary failures only. Preserve the actual model for database provenance.
        # 403/400/404 require a different fix, so do not silently switch models.
        for model in self.models:
            url=f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            for attempt in range(2):
                info={"model":model,"attempt":attempt+1}
                retry_after=0
                try:
                    r=self.client.post(url,json=body)
                except httpx.TransportError:
                    info["status"]="transport_error"
                else:
                    info["status"]=r.status_code
                    if r.status_code not in RETRYABLE:
                        self.attempts.append(info)
                        print(f"Gemini {model}: HTTP {r.status_code}",flush=True)
                        if r.is_error:
                            raise RuntimeError(f"Gemini HTTP {r.status_code} ({model}); Modell, API-Zugang oder Anfrage prüfen")
                        data=r.json()
                        candidates=data.get("candidates",[])
                        if not candidates or candidates[0].get("finishReason")!="STOP":
                            raise RuntimeError("Gemini: keine vollständige Modellantwort")
                        parts=candidates[0].get("content",{}).get("parts",[])
                        content="".join(p.get("text","") for p in parts if not p.get("thought"))
                        result=Extraction.model_validate_json(content)
                        self.model=model
                        return result
                    retry=r.headers.get("Retry-After","")
                    retry_after=int(retry) if retry.isdigit() else 0
                self.attempts.append(info)
                print(f"Gemini {model}: {info['status']} (Versuch {attempt+1}/2)",flush=True)
                if attempt==0 or model!=self.models[-1]:
                    # Respect provider Retry-After (capped to keep the CI run bounded).
                    delay=min(90,max(15,retry_after)+random.uniform(0,5))
                    print(f"Vorübergehender API-Fehler; warte {delay:.1f} s",flush=True)
                    time.sleep(delay)
        summary=", ".join(f"{a['model']}: {a['status']}" for a in self.attempts)
        raise RuntimeError(f"Gemini vorübergehend nicht verfügbar; Versuche: {summary}")
