"""Temporär: zweite Runde für die schwierigen Seiten."""
import asyncio, re
from urllib.parse import urlsplit, unquote
from playwright.async_api import async_playwright
from germangrid import acquire as a, pages as pg
T = {"SachsenNetze": "https://www.sachsen-netze.de/netzzugang/strom/netzentgelte", "N-ERGIE": "https://www.n-ergie-netz.de/de/Startseite",
 "Fuerth": "https://www.infra-fuerth.de/kundenservice/netz/pflichtveroeffentlichungen", "Soest": "https://www.stadtwerke-soest.de/ueber-uns/netze/strom/netzentgelte",
 "Honnef": "https://www.bhag.de/stromnetz/", "Traunstein": "https://www.sw-traunstein.de/", "Roethenbach": "https://www.stadtwerke-roethenbach.de/",
 "Niesky": "https://www.stadtwerke-niesky.de/", "NeustadtDonau": "https://stadtwerke-neustadt-donau.de/", "Bigge": "https://www.enwg-veroeffentlichungen.de/bigge/Netze/Stromnetz/Netzzugang-Entgelte.html",
 "Glauchau": "https://www.gipsprojekt.de/featureGips/Gips?Anwendung=EnWGKnotenAnzeigen&Mandantkuerzel=sw_glauchau", "Glauchau2": "https://www.stadtwerke-glauchau.de/",
 "Egertal": "https://g-ku.de/strom/veroeffentlichungen/", "Havelberg": "https://stadtwerke-havelberg.de/unser-netz/strom/netznutzungsentgelte.html",
 "Heilsbronn": "https://www.heilsbronn-stadtwerke.de/strom/veroeffentlichungen/", "Plattling": "https://www.stadtwerke-plattling.de/downloads_strom.aspx?type=netzzugang",
 "Treuchtlingen": "https://www.sw-trl.de/stromnetz/", "VWKraftwerk": "https://www.vw-kraftwerk.de/transparenz", "Waldbuettelbrunn": "https://www.vwg-energie.de/portfolio/netz-strom/",
 "Erding": "https://www.stadtwerke-erding.de/de/Kopfnavigation/Netze/Netz-Stromnetz-Erdinger-Freisinger-Land/Entgelte-Netzzugang.html", "Wadgassen": "https://gemeindewerke-wadgassen.de/strom/",
 "GIG": "https://gig24.com/", "BASF": "https://www.basf.com/global/de/who-we-are/organization/locations/europe/german-sites/Schwarzheide", "Feldheim": "https://www.energiequelle.de/wp-feldheim",
 "Gangkofen": "https://www.gangkofen.de/", "WittenMS": "https://netze.stadtwerke-witten.de/mittelspannung/netznutzung", "ENRO": "https://www.enro-netz-ludwigsfelde.de/de/Stromnetz/Netzzugang-Entgelte.html",
 "Buchholz": "https://buchholz-stadtwerke.de/netzbetrieb.html", "Rohmund": "https://www.ew-rohmund.de/", "Norderstedt": "https://www.stadtwerke-norderstedt.de/", "Roth": "https://www.stadtwerke-roth.de/", "Sulzbach": "https://www.stadtwerke-sulzbach.de/",
 "Ottersberg": "https://www.ewerk-ottersberg.de/strom", "EVD": "https://www.evd-regensburg.de/docs/EVD_Preisblatt.pdf", "Vagen": "https://ewg-vagen.de/strom"}
NAV = re.compile(r"netz|strom|ver(ö|oe)ffentl|entgelt|preis|download|transparenz", re.I)
PDFS = {"AmSee": "https://www.stadtwerk-am-see.de/de/Netz1/Stromnetz/Netzzugang-Entgelte/202-SWSee-Preisblatt-Netznutzung-Stromnetz-fuer-das-Jahr-2027-fiktiv.pdf",
        "EVD": T.pop("EVD"), "FASTR": "https://www.fastr.energy/hubfs/01-fastr-website/Preisbl%C3%A4tter/20261221%20FASTR_PB%20_NN.pdf",
        "Freital": "https://www.ftl-stadtwerke.de/wp-content/uploads/2026/10/Netznutzungsentgelte-fuer-Abnahmestellen-mit-registrierender-Leistungsmessung-1.pdf"}

async def one(b, sem, name, start):
    async with sem:
        ctx = await b.new_context(locale="de-DE"); out = [f"## {name} {start}"]; host = urlsplit(start).netloc.removeprefix("www.")
        q, seen, shown = [(9, start)], {start}, set()
        for n in range(9):
            if not q: break
            q.sort(reverse=True); _, url = q.pop(0)
            page = await ctx.new_page(); links = []; text = ""
            try:
                r = await page.goto(url, timeout=25000, wait_until="domcontentloaded"); st = r.status if r else 0
                await page.wait_for_timeout(2500)
                for f in page.frames:
                    try: links += await f.evaluate("[...document.querySelectorAll('a[href]')].map(e=>[e.href,(e.innerText||e.title||e.getAttribute('aria-label')||'').trim().slice(0,90)])")
                    except Exception: pass
                text = " ".join((await page.evaluate("document.body.innerText")).split())
            except Exception as e: st = str(e).split("\n")[0][:80]
            await page.close()
            out.append(f"  SEITE {st} {len(links)}L {len(text)}Z {url[:150]}")
            if n == 0:
                for m in list(re.finditer(r"2027", text))[:3]: out.append(f"    TEXT ...{text[max(0,m.start()-120):m.start()+160]}")
            for l, x in links:
                l = l.split("#")[0]; s = unquote(l) + " " + x
                if not l.startswith("http") or l in shown: continue
                shown.add(l)
                if re.search(r"2027", s) or (re.search(r"entgelt|preisbl|nne", s, re.I) and re.search(r"\.pdf|download|wpdmdl|media", l, re.I)):
                    out.append(f"    LINK {' '.join(x.split())[:70]!r} {unquote(l)[:210]}")
                elif host in l and l not in seen and NAV.search(urlsplit(l).path + " " + x) and not re.search(r"\.(pdf|jpg|png|zip|docx?)", l, re.I):
                    seen.add(l); q.append((3 * bool(re.search(r"entgelt|netznutz|preisbl", s, re.I)) + 2 * bool(re.search(r"netzzugang|ver(ö|oe)ffentl", s, re.I)) + bool(re.search("netz", s, re.I)), l))
        await ctx.close(); return "\n".join(out[:48])

async def main():
    http = a.client()
    for n, u in PDFS.items():
        r = a.fetch(http, u, attempts=1); print(f"## PDF {n} {r.state} {r.detail}")
        if b"%PDF-" in r.body[:1024]: print("\n".join(l.rstrip() for p in pg.read_pages(r.body) for l in p.text.splitlines() if l.strip())[:4500 if n == "AmSee" else 1500])
    async with async_playwright() as p:
        b = await p.chromium.launch(); sem = asyncio.Semaphore(12)
        async def safe(n, u):
            try: return await asyncio.wait_for(one(b, sem, n, u), 400)
            except Exception as e: return f"## {n} FEHLER {e!r}"
        for o in await asyncio.gather(*(safe(n, u) for n, u in T.items())): print(o, flush=True)
asyncio.run(main())
