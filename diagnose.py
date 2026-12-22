"""Temporär: Originale ansehen."""
import base64, json, re
from concurrent.futures import ThreadPoolExecutor
import pymupdf
from germangrid import acquire as a
from germangrid.webpage import excel_to_pdf
c = a.client()
def dump(kv):
    k, u = kv; r = a.fetch(c, u, attempts=2); out = [f"@@ {k} {r.state} {u}"]
    try: doc = pymupdf.open(stream=excel_to_pdf(r.body) if r.body[:2] == b"PK" else r.body)
    except Exception as x: return "\n".join(out + [repr(x)])
    for n, p in enumerate(doc, 1):
        t = p.get_text(sort=True)
        if len(t.strip()) < 100 and n < 5:
            b = base64.b64encode(p.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY).tobytes("jpeg", jpg_quality=45)).decode()
            out += [f"IMG {k} {n} {i:04d} {b[s:s+4000]}" for i, s in enumerate(range(0, len(b), 4000))]
        else: out += [f"-- S{n}", *(re.sub(r" {3,}", "  ", l) for l in t.splitlines() if l.strip())]
    return "\n".join(out)
with ThreadPoolExecutor(8) as p:
    for o in p.map(dump, json.load(open("urls.json")).items()): print(o, flush=True)
