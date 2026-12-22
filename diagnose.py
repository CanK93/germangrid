"""Temporär: Zertifikatsketten prüfen."""
import re, httpx, pymupdf
from concurrent.futures import ThreadPoolExecutor
from aia_chaser import AiaChaser
from playwright.sync_api import sync_playwright
U = ["https://ken-is.de/wp/wp-content/uploads/KEN-IS-Strom-Preisblatt-Netznutzung-2027-01-01-vorlaeufig.pdf",
 "https://www.stadtwerke-soest.de/file/6333/download?token=-LSPg_h0", "https://www.stadtwerke-soest.de/file/6336/download?token=nzSGujJn", "https://www.stadtwerke-soest.de/file/6206/download?token=YarwNsrJ",
 "https://netze.stadtwerke-glauchau.de/featureGips/sw-glauchau/EnWGTool/Stromnetz/Netzzugang__Entgelte/Aenderung_der_Netzentgelte/vorlaeufiges-Preisblatt-Netznutzung-Strom-2027.pdf",
 "http://netze.stadtwerke-glauchau.de/featureGips/sw-glauchau/EnWGTool/Stromnetz/Netzzugang__Entgelte/Aenderung_der_Netzentgelte/vorlaeufiges-Preisblatt-Netznutzung-Strom-2027.pdf",
 "https://www.gipsprojekt.de/featureGips/sw-glauchau/EnWGTool/Stromnetz/Netzzugang__Entgelte/Aenderung_der_Netzentgelte/vorlaeufiges-Preisblatt-Netznutzung-Strom-2027.pdf"]
def one(u):
    out = [f"@@ {u}"]
    for name, mk in (("normal", lambda: True), ("aia", lambda: AiaChaser().make_ssl_context_for_url(u))):
        try:
            r = httpx.get(u, verify=mk(), timeout=20, follow_redirects=True); out.append(f"{name} {r.status_code} {r.url} {len(r.content)}")
            if r.content[:4] == b"%PDF":
                out.append("\n".join(l for p in pymupdf.open(stream=r.content) for l in p.get_text(sort=True).splitlines() if l.strip())[:2500]); break
        except Exception as x: out.append(f"{name} {type(x).__name__} {str(x)[:200]}")
        if u.startswith("http:"): break
    return "\n".join(out)
with ThreadPoolExecutor(7) as p:
    for o in p.map(one, U): print(o, flush=True)
with sync_playwright() as pw:
    p = pw.chromium.launch().new_page()
    for u in ("https://www.stadtwerke-deidesheim.de/swd-netz-strom-ab-01.01.2027.php", "http://www.eg-oesterweg.de/"):
        p.goto(u, wait_until="domcontentloaded", timeout=20000); t = " ".join(p.inner_text("body").split())
        print("TXT", u, [t[max(0, m.start() - 250):m.start() + 350] for m in re.finditer(r"2027|netzplus", t)][:6], flush=True)
