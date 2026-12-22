"""Temporär: fünfte Runde. Betreiber mit Lücken: alle PDF-Links der bekannten Seite."""
import csv,re,sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urljoin
from germangrid import acquire as a
P=dict(l.split("|") for l in open("pages.txt").read().split("\n") if l)
def one(t):
    o,u=t; r=a.fetch(a.client(),u,attempts=2); out=[f"## {o} {r.state} {r.detail} {u}"]
    if r.state!="ok": return "\n".join(out)
    h=r.body.decode("utf-8","replace"); ls=dict(a.parse_links(h,u))
    for m in re.finditer(r"""[^"'\\\s<>=(]+\.(?:pdf|PDF)[^"'\\\s<>)]*""",h): ls.setdefault(urljoin(u,m[0]),"")
    for l,x in ls.items():
        s=unquote(l+" "+x)
        if re.search(r"2027|[_.]27\b",s) and re.search(r"pdf|download|preis|entgelt|wpdmdl|media",s,re.I) and not re.search(r"hochlast|gas\b|gasnetz|kommunikation",s,re.I): out.append(f"   {x[:70]!r} {l[:260]}")
    return "\n".join(out[:32])
with ThreadPoolExecutor(12) as p:
    for o in p.map(one,P.items()): print(o,flush=True)
