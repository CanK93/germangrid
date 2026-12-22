"""Temporär: Restfälle."""
import base64, json, re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote
import pymupdf
from germangrid import acquire as a
from playwright.sync_api import sync_playwright
c = a.client()
ND = "https://www.stadtwerke-norderstedt.de/fileadmin/user_upload/Dokumente/Energiewirtschaftsgesetz/Strom/Lieferantenrahmenvertrag_Strom/"
KEN = "https://ken-is.de/wp/wp-content/uploads/KEN-IS-Strom-Preisblatt-Netznutzung-2027-01-01-"
RAW = [ND + "270101_Preisblatt_Strom.pdf", KEN + "vorlaeufig.pdf", KEN + "endgueltig.pdf", "https://ken-is.de/downloads/",
 "http://netze.stadtwerke-glauchau.de/featureGips/sw-glauchau/EnWGTool/Stromnetz/Netzzugang__Entgelte/Aenderung_der_Netzentgelte/vorlaeufiges-Preisblatt-Netznutzung-Strom-2027.pdf",
 "https://www.swt.de/api/media/file/SWT_NetzentgelteStrom2027.pdf"]
def raw(u):
    r = a.fetch(c, u, attempts=1); return f"RAW {r.state} {r.detail} {r.url} {r.body[:60]!r}"
def dump(kv):
    k, u = kv; r = a.fetch(c, u, attempts=2); out = [f"@@ {k} {r.state} {u}"]
    try: doc = pymupdf.open(stream=r.body)
    except Exception as x: return "\n".join(out + [repr(x)])
    for n, p in enumerate(doc[:14] if not k.startswith("IMG") else doc[:6], 1):
        t = p.get_text(sort=True)
        if k.startswith("IMG") or len(t.strip()) < 100:
            b = base64.b64encode(p.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY).tobytes("jpeg", jpg_quality=45)).decode()
            out += [f"IMG {k} {n} {i:04d} {b[s:s+4000]}" for i, s in enumerate(range(0, len(b), 4000))]
        else: out += [f"-- S{n}", *(re.sub(r" {3,}", "  ", l) for l in t.splitlines() if l.strip())]
    return "\n".join(out)
PAGES = ["https://www.stadtwerke-deidesheim.de/", "https://www.stadtwerke-deidesheim.de/netz/strom/", "http://www.eg-oesterweg.de/", "https://www.swa-netze.de/strom/netzzugang-und-entgelte", "https://www.swt.de/",
 "https://www.basf.com/global/de/who-we-are/organization/locations/europe/german-sites/Schwarzheide", "https://www.stadtwerke-klingenberg.de/", "https://www.stadtwerke-konstanz.de/legal/veroeffentlichungspflichten/", "https://www.stadtwerke-plattling.de/downloads_strom.aspx?type=netzentgelte", "https://www.swwachenheim.de/netzentgelte.html", "https://ken-is.de/downloads/", "https://netze.stadtwerke-witten.de/mittelspannung/netznutzung", "https://www.vorarlbergnetz.at/entgelte-strom.htm"]
def page(u):
    with sync_playwright() as pw:
        b = pw.chromium.launch(); p = b.new_page(locale="de-DE"); out = [f"## {u}"]
        try:
            r = p.goto(u, wait_until="domcontentloaded", timeout=20000); p.wait_for_timeout(2500); out.append(f"S {r.status if r else ''} {p.url}")
            if "plattling" in u:
                p.get_by_text("Netznutzungsentgelte", exact=False).last.click(timeout=4000); p.wait_for_timeout(3000)
            for f in p.frames:
                for h, t in f.eval_on_selector_all("a", "e=>e.map(x=>[x.href,(x.innerText||x.title||'').trim()])"):
                    if re.search(r"netz|entgelt|2027|strom|veröff|pdf", unquote(h + t), re.I): out.append(f"  {' '.join(t.split())[:90]!r} {h[:240]}")
            t = p.inner_text("body"); i = t.find("2027"); out.append("TXT " + " ".join(t[max(0, i - 200):i + 500].split()) if i >= 0 else "TXT kein 2027")
        except Exception as x: out.append(f"F {str(x)[:140]}".replace("\n", " "))
        b.close(); return "\n".join(list(dict.fromkeys(out))[:60])
with ThreadPoolExecutor(8) as p:
    for g in (p.map(raw, RAW), p.map(page, PAGES), p.map(dump, json.load(open("urls.json")).items())):
        for o in g: print(o, flush=True)
