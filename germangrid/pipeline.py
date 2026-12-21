import httpx
from urllib.parse import urlsplit
from .validation import validate

def download(url):
    if urlsplit(url).scheme!="https": raise ValueError("Nur HTTPS-Quellen")
    with httpx.Client(timeout=60,follow_redirects=True,headers={"User-Agent":"GermanGrid/0.1 (public electricity tariff research)"}) as c:
        with c.stream("GET",url) as r:
            r.raise_for_status()
            if r.url.scheme!="https": raise ValueError("Unsichere Weiterleitung")
            buf=bytearray()
            for chunk in r.iter_bytes():
                buf.extend(chunk)
                if len(buf)>40*1024*1024: raise ValueError("PDF größer als 40 MB")
            return bytes(buf)

def process(store, operator, year, ai, refresh=False, *, known_only=False):
    oid=operator["id"]; name=operator["name"]
    sources=store.rows("SELECT * FROM sources WHERE operator_id=? AND year=?",(oid,year))
    if not known_only and (refresh or not sources):
        found=ai.discover(name,year)
        for d in found.documents: store.add_source(oid,year,d.url,d.official_page)
        sources=store.rows("SELECT * FROM sources WHERE operator_id=? AND year=?",(oid,year))
    if not sources: store.job(oid,year,"no_source","Keine PDF-Quelle gefunden"); return
    for s in sources:
        try:
            pdf=download(s["url"])
            doc_id=store.archive(oid,year,s["url"],pdf)
            if store.rows("SELECT id FROM extractions WHERE document_id=? AND status='auto_checked'",(doc_id,)):
                store.job(oid,year,"unchanged",s["url"]); continue
            result=ai.extract(name,year,pdf)
            issues=validate(result,pdf,name,year)
            if issues:
                result=ai.extract(name,year,pdf,"\n".join(issues))
                issues=validate(result,pdf,name,year)
            status=store.save_extraction(doc_id,result,ai.model,issues)
            store.job(oid,year,status,s["url"])
        except Exception as e:
            store.job(oid,year,"error",f"{s['url']}: {type(e).__name__}: {e}")
