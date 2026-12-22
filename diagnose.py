"""Temporär: vierte Runde."""
import re
from concurrent.futures import ThreadPoolExecutor
from germangrid import acquire as a, pages as pg, webpage as w
B="https://www.infra-fuerth.de/files/documents/pflichtveroeffentlichungen/strom/entgelte/"
T = [("html","https://ev-boebing.de/htmls/netznutzung-preise-2027.htm"),("html","https://www.stadtwerke-schlitz.de/strom/stromnetz/netzung-ab-01-01-2027/"),("html","https://ew-westenthanner.de/netzzugang/"),
 ("html","https://www.basf.com/global/de/who-we-are/organization/locations/europe/german-sites/Schwarzheide"),("html","https://www.energiequelle.de/wp-feldheim"),
 ("pdf",B+"Preisblatt_fuer_Entnahmestellen_ohne_Leistungsmessung__SLP.pdf"),("pdf",B+"Preisblatt_fuer_Entnahmestellen_mit_Leistungsmessung__RLM.pdf"),
 ("pdf","https://www.sw-trl.de/index.php?wpdmdl=2025"),("pdf","https://media.prod.generous-sitatunga-c45f5e.vwapps.run/NNE_VWK_ab_2027_16_12_2026_59b7c1e904.pdf"),
 ("pdf","https://www.bhag.de/wp-content/uploads/2026/11/Preisblatt-Stromnetzentgelte-ab-01.01.2027-zum-15.10.2026-vorlaeufig-3.pdf"),
 ("pdf","https://stadtwerke-havelberg.de/index.php?option=com_dropfiles&task=frontfile.download&id=188"),
 ("raw","https://stadtwerke-havelberg.de/index.php?option=com_dropfiles&view=frontfile&format=json&id=188"),
 ("raw","https://www.n-ergie-netz.de/de/Unser-Netz/Strom/Netzentgelte"),
 ("grep","https://www.sachsen-netze.de/netzzugang/strom/preisblaetter-sn"),("grep","https://www.infra-fuerth.de/kundenservice/netz/pflichtveroeffentlichungen"),("grep","https://www.heilsbronn-stadtwerke.de/strom/veroeffentlichungen/"),
 ("grep","https://www.stadtwerke-konstanz.de/netze/infocenter/"),("grep","https://g-ku.de/strom/veroeffentlichungen/"),("grep","https://www.stadtwerke-plattling.de/downloads_strom.aspx?type=netzentgelte"),("grep","https://www.stadtwerke-buchen.de/netze/strom"),
 ("browser","https://www.stadtwerke-soest.de/ueber-uns/netze/strom/netzentgelte")]
def one(t):
    kind,u=t; r=a.fetch(a.client(),u,attempts=2); o=[f"## {kind} {r.state} {r.detail} {len(r.body)} {u}"]
    if r.state!="ok": return "\n".join(o)
    pdf=b"%PDF-" in r.body[:1024]; h=r.body.decode("utf-8","replace")
    if kind=="html" or (kind=="pdf" and pdf):
        ps=pg.read_pages(r.body if pdf else w.to_pdf(h))
        ls=[" ".join(l.split()) for p in ps for l in p.text.splitlines() if l.strip()]
        o+=["   "+l[:170] for l in ls[:90 if kind=="html" else 40]]
    elif kind=="grep":
        for m in re.finditer(r"""[^"'\\\s<>=(]+\.(?:pdf|PDF)[^"'\\\s<>)]*""",h):
            if re.search(r"entgelt|preis|nne|netz",m[0],re.I) and "umlage" not in m[0].lower(): o.append("   "+m[0][:220])
        o=list(dict.fromkeys(o))[:45]
    else: o.append("   "+re.sub(r"\s+"," ",h[:3500]))
    return "\n".join(o)
with ThreadPoolExecutor(12) as p:
    for o in p.map(one,T): print(o,flush=True)
