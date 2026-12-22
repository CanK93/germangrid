"""Temporär: dritte Runde, Rohtext rund um die Netzentgelte."""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote
from germangrid import acquire as a, pages as pg
T = ["https://www.sachsen-netze.de/netzzugang/strom/netzentgelte", "https://www.infra-fuerth.de/kundenservice/netz/pflichtveroeffentlichungen",
 "https://www.infra-fuerth.de/kundenservice/netz/infra-netzbetreiber", "https://www.stadtwerke-soest.de/ueber-uns/netze/strom/netzentgelte", "https://www.bhag.de/stromnetz/",
 "https://stadtwerke-havelberg.de/unser-netz/strom/netznutzungsentgelte.html", "https://www.heilsbronn-stadtwerke.de/strom/veroeffentlichungen/", "https://www.sw-trl.de/stromnetz/",
 "https://www.n-ergie-netz.de/de/Unser-Netz/Strom/Netzentgelte", "https://www.n-ergie-netz.de/de/Unser-Netz/Strom/%C3%9Cbersicht", "https://www.n-ergie-netz.de/de/Startseite", "https://www.n-ergie-netz.de/de/Unser-Netz/Weitere-Ver%C3%B6ffentlichungen-Aktuelles",
 "https://www.stadtwerke-konstanz.de/netze/infocenter/", "https://ewg-vagen.de/strom", "https://www.gemeindewerke-langenpreising.de/stromnetz/netznutzung/", "https://g-ku.de/strom/veroeffentlichungen/",
 "https://www.gangkofen.de/netznutzungsentgelte-ab-dem-01012026", "https://www.stadtwerke-plattling.de/downloads_strom.aspx?type=netzentgelte", "https://www.vw-kraftwerk.de/transparenz",
 "https://www.basf.com/global/de/who-we-are/organization/locations/europe/german-sites/Schwarzheide", "https://www.stadtwerke-buchen.de/netze/strom", "https://buchholz-stadtwerke.de/strom.html",
 "https://ev-boebing.de/htmls/netznutzung-preise-2027.htm", "https://www.stadtwerke-schlitz.de/strom/stromnetz/netzung-ab-01-01-2027/", "https://ew-westenthanner.de/netzzugang/", "https://www.energiequelle.de/wp-feldheim"]
def one(u):
    r = a.fetch(a.client(), u, attempts=1); out = [f"## {r.state} {r.detail} {len(r.body)}B {u}"]
    if r.state != "ok": return "\n".join(out)
    if b"%PDF-" in r.body[:1024]: return "\n".join(out + [pg.read_pages(r.body)[0].text[:600]])
    h = r.body.decode("utf-8", "replace"); last = -999; n = 0
    for m in re.finditer(r"netz(nutzungs|zugangs)?-?entgelte?|preisbl[aä]tt|01\.01\.2027|_2027|-2027", h, re.I):
        if m.start() - last < 500: continue
        last = m.start(); s = re.sub(r"\s+", " ", h[max(0, m.start()-200):m.start()+300])
        if not re.search(r"href|url|file|download|kWh", s): continue
        out.append("   >> " + s); n += 1
        if n >= 14: break
    links = [l for l, x in a.parse_links(h, u) if re.search(r"n-ergie|vagen|langenpreising", u) and re.search(r"strom|netz", unquote(l), re.I)]
    out += ["   L " + l[:180] for l in dict.fromkeys(links)][:30]
    return "\n".join(out)
with ThreadPoolExecutor(12) as p:
    for o in p.map(one, T): print(o, flush=True)
