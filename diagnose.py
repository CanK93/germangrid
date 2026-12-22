"""Temporär: Scans als Bild ins Log, drei Seiten im Browser."""
import base64, re
from concurrent.futures import ThreadPoolExecutor
import pymupdf
from germangrid import acquire as a
P = {"teterow": "https://sw-teterow.de/uploads/dateien/Netzentgelte-Strom-2027.pdf",
 "zerbst": "https://www.stadtwerke-zerbst.de/svz/wp-content/uploads/2026/10/vorlaeufiges-Preisblatt-2027-Netzentgelte-SVZ-.pdf",
 "celle": "https://www.svo-netz.de/downloads/cun/_pdf/finale-pb-svo-netz-nne-strom-zum-01.01.2027-stand-11.12.2026.pdf",
 "bernau": "https://www.stadtwerke-bernau.de/_Resources/Persistent/d/2/c/9/d2c9cdb213abe414c683abeeb4525bb56c777e10/Preisblatt%20vorl%C3%A4ufige%20Netzentgelte%20Strom%202027%20Bernau.pdf",
 "neuendettelsau": "https://www.gw-neuendettelsau.de/download.php?file=GWNStromPreisblattvorlNNE01012027.pdf",
 "goldbach": "https://www.enwg-veroeffentlichungen.de/goldbach/Netze/Stromnetz/Netzzugang-Entgelte/Netzentgelte-Strom-2027-vorlaeufig.pdf",
 "zirndorf1": "https://www.stadtwerke-zirndorf.de/fileadmin/user_upload/dokumente/strom/netznutzung/2027_Netzentgelt_KLM_Strom.pdf",
 "zirndorf2": "https://www.stadtwerke-zirndorf.de/fileadmin/user_upload/dokumente/strom/netznutzung/2027_Netzentgelt_KoLM_Strom.pdf",
 "waldkirchen": "https://stadtwerke-waldkirchen.de/preisblatt-netznutzungsentgelte-ab-01-01-2027-vorlaeufig/"}
def img(t):
    k, u = t; r = a.fetch(a.client(), u, attempts=2)
    if r.state != "ok" or b"%PDF" not in r.body[:1024]: return [f"## {k} {r.state} {r.detail}"]
    out = []
    with pymupdf.open(stream=r.body, filetype="pdf") as d:
        for n, p in enumerate(list(d)[:4], 1):
            b = base64.b64encode(p.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY).tobytes("jpeg", jpg_quality=45)).decode()
            out += [f"IMG {k} {n} {i:03d} {b[x:x+8000]}" for i, x in enumerate(range(0, len(b), 8000))]
    return out
with ThreadPoolExecutor(9) as p:
    for o in p.map(img, P.items()): print("\n".join(o), flush=True)
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    b = pw.chromium.launch()
    for name, u in (("soest", "https://www.stadtwerke-soest.de/ueber-uns/netze/strom/netzentgelte"), ("havelberg", "https://stadtwerke-havelberg.de/unser-netz/strom/netznutzungsentgelte.html"),
                    ("nergie", "https://www.n-ergie-netz.de/de/Startseite"), ("nergie2", "https://www.n-ergie-netz.de/de/Unser-Netz/Strom/Netzentgelte")):
        pg = b.new_page(locale="de-DE", accept_downloads=True); seen = []
        pg.on("response", lambda r: seen.append(r.url)); pg.on("download", lambda d: print("DOWNLOAD", name, d.url, flush=True))
        b.contexts[-1].on("page", lambda q: print("POPUP", name, q.url, flush=True))
        try:
            pg.goto(u, wait_until="load", timeout=25000); pg.wait_for_timeout(4000)
            print("##", name, pg.url, len(pg.content()))
            for e in pg.query_selector_all("a,button"):
                t = " ".join((e.inner_text() or "").split())[:110]; h = e.get_attribute("href") or ""
                if re.search(r"netzentgelt|preisbl|2027|strom", t + h, re.I): print("  L", name, repr(t), h[:230])
            loc = pg.get_by_text(re.compile(r"2027")); n = loc.count()
            for i in range(min(n, 6)):
                before = len(seen)
                try: loc.nth(i).click(timeout=2500); pg.wait_for_timeout(2500)
                except Exception as x: print("  klick", str(x)[:80].replace("\n", " "))
                print("  K", name, i, [s[:230] for s in seen[before:] if re.search(r"pdf|download|file|drop", s, re.I)][:6])
        except Exception as x: print("##", name, "FEHLER", str(x)[:150])
        pg.close()
