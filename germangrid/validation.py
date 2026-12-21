import re
import math
import unicodedata
import pymupdf

def normalize(s):
    return "".join(c for c in unicodedata.normalize("NFKC",s).casefold() if c.isalnum())

def validate(result, pdf, name, year):
    issues=[]
    if normalize(result.operator_name)!=normalize(name): issues.append("Betreibername weicht vom Register ab")
    if result.year!=year: issues.append("Dokumentjahr weicht ab")
    if result.document_kind!="price_sheet": issues.append("Kein allgemeines Preisblatt; Spezialdokument separat prüfen")
    if result.publication_status=="unknown": issues.append("Veröffentlichungsstatus unklar")
    if not result.tariffs: issues.append("Keine Tarife")
    with pymupdf.open(stream=pdf,filetype="pdf") as doc:
        pages=[p.get_text() for p in doc]
    pairs={}
    seen=set()
    for i, t in enumerate(result.tariffs):
        if t.scenario=="unknown" or t.net_gross=="unknown": issues.append(f"Tarif {i}: Szenario oder netto/brutto unklar")
        if not t.components: issues.append(f"Tarif {i}: keine Komponenten")
        for c in t.components:
            key=(t.category,t.area,t.voltage,t.conditions,t.hours_min_inclusive,t.hours_max_exclusive,t.scenario,t.net_gross,c.kind,c.unit)
            if key in seen: issues.append(f"Tarif {i}: doppelte Komponente {c.kind}")
            seen.add(key)
            if not math.isfinite(c.value): issues.append(f"Tarif {i}: nicht endliche Zahl")
            if c.page<1 or c.page>len(pages): issues.append(f"Tarif {i}: ungültige PDF-Seite"); continue
            if not c.original_value.strip(): issues.append(f"Tarif {i}: Originalwert fehlt")
            elif re.sub(r"\s","",c.original_value) not in re.sub(r"\s","",pages[c.page-1]):
                issues.append(f"Tarif {i}: Originalwert {c.original_value!r} auf Seite {c.page} nicht im Text gefunden (Scan/Layout prüfen)")
        if t.category=="rlm_annual":
            comp={(c.kind,c.unit):c.value for c in t.components}
            lp=comp.get(("capacity_price","EUR/kW/year"))
            ap=comp.get(("energy_price","ct/kWh"))
            if lp is None or ap is None: issues.append(f"Tarif {i}: Jahres-LP/AP fehlt oder Einheit falsch"); continue
            if t.hours_max_exclusive==2500: side="low"
            elif t.hours_min_inclusive==2500: side="high"
            else: continue
            k=(t.area,t.voltage,t.scenario,t.net_gross)
            pairs.setdefault(k,{})[side]=lp+25*ap
    for k,p in pairs.items():
        if set(p)!={"low","high"}: issues.append(f"{k}: Tarifbereich an 2500 h fehlt")
        elif abs(p["low"]-p["high"])>max(1.0,0.01*max(abs(v) for v in p.values())):
            issues.append(f"{k}: auffälliger Übergang bei 2500 h (fachlich prüfen)")
    return issues
