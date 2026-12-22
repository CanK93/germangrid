"""Fachliche Prüfungen, die ohne Referenzwerte für jeden Netzbetreiber funktionieren."""
import re
import unicodedata
from urllib.parse import urlsplit

from .core import module1_fits
from .models import Issue

GENERIC = {"gmbh", "co", "kg", "ag", "mbh", "eg", "ek", "kommanditgesellschaft", "und", "der", "die", "das", "fuer",
           "für", "netz", "netze", "strom", "stromnetz", "energie", "energienetze", "stadtwerke", "stadtwerk",
           "gemeindewerke", "gemeidewerke", "versorgung", "gesellschaft", "beschränkter", "haftung", "mit", "aktiengesellschaft",
           "genossenschaft", "eingetragene", "elektrizitätswerk", "elektrizitätswerke", "elektrizitäts", "elektrizitätsgenossenschaft",
           "elektrizitätsversorgung", "elektrizitätsversorgungsunternehmen", "elektrizitätsvereinigung", "stromversorgung",
           "energieversorgung", "wasserversorgung", "wasserwerke", "versorgungsbetriebe", "versorgungsbetrieb", "umgebung",
           "lutherstadt", "bäderbetrieb", "überlandzentrale", "überlandwerk", "kraftwerk", "raiffeisenbank",
           "versorgungs", "wasserversorgungs", "energieversorgungs", "kommunalunternehmen", "städtische", "werke", "service",
           "energieversrogung", "statdtwerk",  # Tippfehler im Register
           "netzgesellschaft", "verteilnetz", "infrastruktur", "vereinigte"}


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[^\W\d_]+", text)


def same_operator(name, found, text, url=""):
    """Rechtsform und Schreibweise dürfen abweichen, der eigentliche Name nicht. Der Name im Link des Betreibers zählt auch."""
    distinctive = [w for w in words(name) if w not in GENERIC and len(w) > 1]
    if not distinctive:
        return "".join(words(name)) == "".join(words(found))
    wanted = max(distinctive, key=len)
    if len(wanted) > 7 and wanted.endswith("er"):  # "Bocholter Energie- und Wasserversorgung"
        wanted = wanted[:-2]
    ascii_name = wanted.translate({ord("ä"): "ae", ord("ö"): "oe", ord("ü"): "ue"})
    host = urlsplit(url).netloc.casefold()
    # "EVB Netze GmbH Eisenach": Das Blatt nennt den Ort nicht, aber Kürzel im Blatt und in der Adresse stimmen überein.
    if any(a.casefold() in words(found) and a.casefold() in words(host) for a in re.findall(r"\b[A-ZÄÖÜ]{3,5}\b", name)):
        return True
    return wanted in "".join(words(found)) or wanted in "".join(words(text)) or (len(wanted) > 4 and ascii_name in host)


# Befunde aus dem Dokument selbst; alle anderen lassen sich aus den gespeicherten Preisen neu berechnen.
FROM_DOCUMENT = {"missing_values", "repeated_values", "not_a_price", "ungrounded", "no_text", "not_escalated", "wrong_operator",
                 "wrong_year", "wrong_kind", "status_unknown", "windows_not_printed", "windows_ungrounded", "windows_missing",
                 "windows_overlap", "windows_quarters", "outdated"}


def validate(info, core, pages, name, year):
    issues = []

    def add(severity, code, message, page=None):
        issues.append(Issue(severity=severity, code=code, message=message, page=page))

    text = "\n".join(p.text for p in pages)
    if not same_operator(name, info["operator_name"], text):
        add("error", "wrong_operator", f"Dokument nennt {info['operator_name']!r} statt {name!r}")
    if info["year"] != year:
        add("error", "wrong_year", f"Dokument gilt für {info['year']}, erwartet {year}")
    if info["document_kind"] != "price_sheet":
        add("error", "wrong_kind", "Kein allgemeines Preisblatt")
    if info["publication_status"] == "unknown":
        add("hint", "status_unknown", "Weder vorläufig noch endgültig angegeben")

    return issues + check_core(core)


# Weiter Rahmen um alle bisher geprüften Betreiber: fängt Stromtarife, Bruttopreise und falsche Einheiten ab.
PLAUSIBLE = {"lp_unter_2500": (0, 150), "ap_unter_2500": (0, 20), "lp_ab_2500": (0, 450), "ap_ab_2500": (0, 12), "lp_monat": (0, 90),
             "ap_monat": (0, 12), "slp_grundpreis": (0, 250), "slp_arbeitspreis": (1.5, 18), "modul1_reduzierung": (70, 230)}


def check_core(core):
    """Vollständigkeit und Rechenproben der Kerntabelle. Braucht kein PDF und keine KI."""
    issues = []

    def add(severity, code, message, page=None):
        issues.append(Issue(severity=severity, code=code, message=message, page=page))

    annual = [r for r in core if any(r[f] is not None for f in
              ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500"))]
    if not annual:
        add("error", "no_rlm", "Keine Jahresleistungspreise erkannt")
    for r in core:
        for field, (low, high) in PLAUSIBLE.items():
            if r[field] is not None and not low <= r[field] <= high:
                add("error", "implausible", f"{r['voltage']} {field}: {r[field]} liegt außerhalb des üblichen Bereichs {low} bis {high}",
                    (r["pages"] or [None])[0])
    ratios = {}
    for r in core:
        where, page = f"{r['area']} {r['voltage']}".strip(), (r["pages"] or [None])[0]
        four = [r[f] for f in ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500")]
        if r in annual and None in four:
            add("error", "rlm_incomplete", f"{where}: Leistungs- oder Arbeitspreis fehlt", page)
        elif r in annual:
            # Bei 2.500 h müssen beide Preisreihen dasselbe Entgelt je kW ergeben (2.500 h x ct/kWh = 25 EUR/kW).
            low, high = four[0] + 25 * four[1], four[2] + 25 * four[3]
            if abs(low - high) > 1.0:  # echte Rundungsreste bis 0,40; vertauschte Spalten liegen weit darüber
                add("error", "transition_2500", f"{where}: bei 2.500 h {low:.2f} statt {high:.2f} EUR/kW", page)
        if r["ap_monat"] is not None and four[3] is not None and abs(r["ap_monat"] - four[3]) > 0.005:
            add("hint", "monthly_energy", f"{where}: Monats-Arbeitspreis weicht vom Preis ab 2.500 h ab", page)
        if r["lp_monat"] and four[2]:
            ratios[where] = four[2] / r["lp_monat"]
            if not 4 < ratios[where] < 13:
                add("error", "monthly_capacity", f"{where}: Monatsleistungspreis passt nicht zum Jahrespreis", page)
        if r["lp_monat"] and r not in annual:
            add("error", "level_mismatch", f"{where}: Monatspreise, aber keine Jahrespreise für diese Ebene", page)
        if r["voltage"] == "NS":
            check_low_voltage(r, where, page, add)
    levels = {r["voltage"] for r in annual}
    if {"EHS_HS", "MS"} <= levels and "HS_MS" not in levels:
        add("error", "level_mismatch", "Umspannung HöS/HS ohne Umspannung HS/MS: Ebene vermutlich verwechselt",
            next(r["pages"][0] for r in annual if r["voltage"] == "EHS_HS"))
    if ratios and max(ratios.values()) > 1.05 * min(ratios.values()):
        add("hint", "monthly_capacity", "Verhältnis Jahres- zu Monatsleistungspreis schwankt je Spannungsebene")
    if annual and not any(r["voltage"] == "NS" for r in core):
        add("hint", "no_low_voltage", "Keine Niederspannung erkannt")
    return issues


def check_low_voltage(r, where, page, add):
    ap = r["slp_arbeitspreis"]
    if ap is None or r["slp_grundpreis"] is None:
        add("error" if ap is None else "hint", "slp_incomplete", f"{where}: Grund- oder Arbeitspreis ohne Leistungsmessung fehlt", page)
    if ap is None:
        return
    # BNetzA-Festlegung zu § 14a EnWG: Modul 1 = Basis + 3.750 kWh x 20 % x Arbeitspreis; Modul 2 = 40 %.
    m1, m2 = r["modul1_reduzierung"], r["modul2_arbeitspreis"]
    if m1 is not None and not module1_fits(m1, ap):
        add("error", "module1", f"{where}: Modul 1 {m1} passt nicht zum Arbeitspreis {ap}", page)
    if m2 is not None and abs(m2 - 0.4 * ap) > 0.011:
        add("error", "module2", f"{where}: Modul 2 {m2} ist nicht 40 % von {ap}", page)
    if m1 is None or m2 is None:
        add("hint", "module_missing", f"{where}: Modul 1 oder 2 nach § 14a nicht erkannt", page)
    if r["modul3_standard"] is not None and abs(r["modul3_standard"] - ap) > 0.005:
        add("hint", "module3_standard", f"{where}: Standardtarif Modul 3 weicht vom Arbeitspreis ab", page)
    if r["modul3_hoch"] is not None and not ap - 0.005 <= r["modul3_hoch"] <= 2 * ap + 0.01:
        add("error", "module3_high", f"{where}: Hochtarif Modul 3 außerhalb von 100 bis 200 %", page)
    if r["modul3_niedrig"] is not None and not 0.1 * ap - 0.011 <= r["modul3_niedrig"] <= 0.4 * ap + 0.011:
        add("error", "module3_low", f"{where}: Niedertarif Modul 3 außerhalb von 10 bis 40 %", page)
