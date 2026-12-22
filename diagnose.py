"""Temporär: Sonderfälle im Browser, zwei Ebenen tief."""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, unquote
from germangrid import acquire as a
from playwright.sync_api import sync_playwright
c = a.client()
for u in ("https://www.stadtwerke-zirndorf.de/fileadmin/user_upload/dokumente/strom/netznutzung/2027_Netzentgelt_KLM_Strom.pdf",
          "https://stadtwerke-havelberg.de/index.php?option=com_dropfiles&task=frontfile.download&id=188&catid=16"):
    r = a.fetch(c, u, attempts=1); print("RAW", r.state, r.detail, r.url, r.body[:150].replace(b"\n", b" "), flush=True)
T = {"norderstedt": ["https://www.stadtwerke-norderstedt.de/netze", "https://www.stadtwerke-norderstedt.de/"], "roth": ["https://stadtwerke-roth.de/netze/", "https://stadtwerke-roth.de/"],
 "sulzbach": ["https://www.stadtwerke-sulzbach.de/de/Netze1/Stromnetz/Netzzugang-Entgelte.html"], "konstanz": ["https://www.stadtwerke-konstanz.de/netze/infocenter/", "https://www.stadtwerke-konstanz.de/netze/"],
 "glauchau": ["https://www.stadtwerke-glauchau.de/"], "fischer": ["https://www.fischerstrom.de/"], "klingenberg": ["https://www.stadtwerke-klingenberg.de/"], "vagen": ["https://ewg-vagen.de/"],
 "covestro": ["https://www.covestro.com/de/germany/sites/brunsbuettel/energy-gmbh"], "gig": ["https://gig24.com/"], "langenpreising": ["https://www.gemeindewerke-langenpreising.de/stromnetz/"],
 "evd": ["https://www.evd-regensburg.de/"], "heilsbronn": ["https://www.heilsbronn-stadtwerke.de/strom/"], "plattling": ["https://www.stadtwerke-plattling.de/downloads_strom.aspx?type=netzentgelte"], "egertal": ["https://g-ku.de/strom/"],
 "gangkofen": ["https://www.gangkofen.de/netznutzungsentgelte-ab-dem-01012026"], "rheinnetz": ["https://www.rheinnetz.de/netzkunden/energie-beziehen/netzentgelte-strom/"], "trier": ["https://www.sw-trier.de/", "https://www.swt.de/"], "swa": ["https://www.swa-netze.de/sparten/strom/netzzugang-strom/"],
 "nuedlingen": ["https://www.nuedlingen.de/"], "ottersberg": ["https://www.ewerk-ottersberg.de/"], "schwedt": ["https://www.stadtwerke-schwedt.de/"], "soest": ["https://www.stadtwerke-soest.de/ueber-uns/netze/strom/netzentgelte"],
 "saulgau": ["https://www.stadtwerk-badsaulgau.de/", "https://www.thuega-netze.de/marktpartner/"], "duerkheim": ["https://sw-duerkheim.de/de/Portfolio/Netze1/Stromnetz/"], "greding": ["https://stromversorgung-greding.de/netz/netzentgelte/"], "netzplus": ["https://www.netz.plus/strom"]}
def one(item):
    k, starts = item; out = [f"## {k}"]
    with sync_playwright() as pw:
        b = pw.chromium.launch(); ctx = b.new_context(locale="de-DE"); todo = [(0, u) for u in starts]; seen = set(); hits = {}
        while todo and len(seen) < 9:
            todo.sort(key=lambda x: x[0]); lvl, u = todo.pop(0)
            if u in seen: continue
            seen.add(u); p = ctx.new_page()
            try:
                r = p.goto(u, wait_until="domcontentloaded", timeout=15000); p.wait_for_timeout(1500)
                out.append(f"  S {r.status if r else ''} {p.url[:140]}")
                for h, t in p.eval_on_selector_all("a", "e=>e.map(x=>[x.href,(x.innerText||x.title||'').trim()])"):
                    t = " ".join(t.split())[:110]; s = unquote(h + " " + t)
                    if re.search(r"2027", s) and re.search(r"netz|strom|preis|entgelt|nne", s, re.I) or re.search(r"\.pdf", h, re.I) and re.search(r"netzentg|netznutz|preisbl|nne", s, re.I) and not re.search(r"20(1\d|2[0-5])", s): hits.setdefault(h, t)
                    elif h.startswith("http") and not re.search(r"\.(pdf|docx?|xlsx?|zip|jpg)|mailto|facebook|instagram", h, re.I) and re.search(r"stromnetz|netzentgelt|netznutz|netzzugang|netze?\b|veröffentlich|veroeffentlich|entgelte", s, re.I) and urlsplit(h).netloc.split(".")[-2] in u + "netz":
                        todo.append((lvl + 1 - 0.6 * bool(re.search(r"entgelt|preisbl", s, re.I)) - 0.3 * bool(re.search("strom", s, re.I)), h.split("#")[0]))
            except Exception as x: out.append(f"  F {u[:120]} {str(x)[:110]}".replace("\n", " "))
            p.close()
        out += [f"    {t!r} {h[:250]}" for h, t in list(hits.items())[:22]]; b.close()
    return "\n".join(out)
with ThreadPoolExecutor(7) as p:
    for o in p.map(one, T.items()): print(o, flush=True)
