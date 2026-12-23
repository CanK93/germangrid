"""Kerntarife: aus allen Preiszeilen eine einheitliche Tabelle je Betreiber und Spannungsebene."""
import re
from collections import defaultdict
from itertools import combinations

from .models import Issue

VOLTAGES = ("EHS", "EHS_HS", "HS", "HS_MS", "MS", "MS_NS", "NS")
FIELDS = ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500", "lp_monat", "ap_monat",
          "slp_grundpreis", "slp_arbeitspreis", "modul1_reduzierung", "modul2_arbeitspreis",
          "modul3_standard", "modul3_hoch", "modul3_niedrig")
UNITS = {"lp_unter_2500": "EUR/kW/year", "lp_ab_2500": "EUR/kW/year", "lp_monat": "EUR/kW/month",
         "slp_grundpreis": "EUR/year", "modul1_reduzierung": "EUR/year"}


MUNICIPAL = re.compile(r"§\s*3\s*(?:abs\S*\s*\d\s*)?KAV|(?<!ohne )(?:gemeinderabatt|kommunalrabatt|kommunaler?\s+rabatt)|abnahmestellen der gemeinde|\(kommunal\)|\bkommunal(?:tarif|kunden)|\bkommunaler verbrauch|stadtverwaltung", re.I)


# Eigene Preissysteme und Zuschläge neben der Haupttabelle, ohne Spannungsebene oder Benutzungsdauer.
ASIDE = re.compile(r"tagespreis|\b30\s*T\b|zuschlag|aufschlag|individuelle\w*\s+(?:netz)?entgelt|singul[äa]r|\bsing\. kunde|§\s*19\s*abs\S*\s*3", re.I)
# "Sonstiger Verbrauch / Modul 1 und/oder 3" (München, Berlin): ein gedruckter Preis gilt für beides.
SHARED = re.compile(r"sonstige[rn]?\s+verbrauch", re.I)


LEVEL = re.compile(r"netz(?:bereich|ebene)\s*[1-7]", re.I)


def municipal(p):
    # Lange Bedingungen erklären nur, dass es den Rabatt gibt; der Preis daneben ist trotzdem der normale.
    return bool(MUNICIPAL.search(p.label) or (len(p.conditions) < 40 and MUNICIPAL.search(p.conditions)))


def locate(p):
    """Zu welcher Zelle der Kerntabelle gehört dieser Preis? -> (Spannung, Feld) oder None."""
    if p.scenario != "applicable" or p.net_gross == "gross" or municipal(p) \
            or (p.category in ("rlm_annual", "rlm_monthly") and ASIDE.search(p.label)):
        return None
    kind = {"capacity_price": "lp", "energy_price": "ap"}.get(p.element)
    field, voltage = None, p.voltage
    if p.category == "rlm_annual" and kind and p.band != "none":
        field = f"{kind}_{'unter' if p.band == 'below_2500' else 'ab'}_2500"
    elif p.category == "rlm_monthly" and kind:
        field = f"{kind}_monat"
    elif p.category == "slp" and p.customer == "general" and p.voltage not in ("EHS", "EHS_HS", "HS", "HS_MS", "MS") and not re.search(r"erhöhung|mehrpreis", p.label, re.I):
        field = {"base_price": "slp_grundpreis", "energy_price": "slp_arbeitspreis"}.get(p.element)
        voltage = "NS"
    elif p.category == "section14a":
        voltage = "NS"
        if kind == "ap" and p.module in ("none", "module1") and p.customer in ("none", "general") \
                and SHARED.search(f"{p.label} {p.conditions}"):
            field = "slp_arbeitspreis"
        elif p.module == "module1" and p.element == "lump_sum":
            field = "modul1_reduzierung"
        elif p.module == "module2" and kind == "ap":
            field = "modul2_arbeitspreis"
        elif p.module == "module3" and kind == "ap" and p.tariff_level != "none":
            field = "modul3_" + {"standard": "standard", "high": "hoch", "low": "niedrig"}[p.tariff_level]
    # "€/Stk.", nur "€" oder "€/a bzw. €/kW": die Pauschale gilt immer je Jahr
    yearly = field == "modul1_reduzierung" and "ct" not in p.unit_std.casefold()
    if not field or voltage not in VOLTAGES or not yearly and p.unit_std != UNITS.get(field, "ct/kWh"):
        return None
    return voltage, field


def module1_bases(reduction, energy_price):
    """BNetzA-Formel für Modul 1: Basis brutto = Reduzierung ohne Stabilitätsprämie (3.750 kWh x 20 % x Arbeitspreis)."""
    return (reduction - 7.5 * energy_price) * 1.19


def module1_fits(reduction, energy_price):
    # 80 EUR bisherige, 100 EUR neue Preisobergrenzen für Messsystem und Steuerbox; beides wird veröffentlicht.
    return any(abs(module1_bases(reduction, energy_price) - base) < 0.2 for base in (80, 100))


def settle_module1(values, energy):
    """Neben der Reduzierung stehen oft ihre Bestandteile und die Untergrenze 0,00. Die Formel zeigt, welche Zahl es ist."""
    fits = {v: p for v, p in values.items() if any(module1_fits(v, e.amount_std) for e in energy)}
    if len(fits) == 1:
        return fits
    top = max(values)  # Blatt ohne Arbeitspreis: die Reduzierung ist die Summe ihrer Bestandteile
    parts = [v for v in values if 0 < v < top]
    if any(abs(sum(c) - top) < 0.021 for n in (2, 3) for c in combinations(parts, n)):
        return {top: values[top]}
    return {v: p for v, p in values.items() if v} or values


def build_core(prices):
    """-> (Zeilen je Gebiet und Spannung, Probleme). Widersprüche bleiben leer statt geraten."""
    # "Netzbereich 7" ist die Nummer der Spannungsebene, kein eigenes Gebiet
    prices = [p.model_copy(update={"area": ""}) if LEVEL.fullmatch(p.area.strip()) else p for p in prices]
    located = [(p, *cell) for p in prices if (cell := locate(p))]
    areas = {p.area.strip() for p, *_ in located} - {""}
    cells = defaultdict(list)
    for p, voltage, field in located:
        # Ein einzelnes Gebiet ist das ganze Netz; Preise ohne Gebiet gelten für alle Gebiete.
        for area in ([""] if len(areas) < 2 else [p.area.strip()] if p.area.strip() else sorted(areas)):
            cells[area, voltage, field].append(p)
    rows, issues = {}, []
    for p in prices:
        if p.category in ("rlm_annual", "rlm_monthly") and p.element in ("capacity_price", "energy_price") \
                and p.net_gross == "net" and p.scenario == "applicable" and not p.converted \
                and p.unit_std != "EUR/kW/day" and not locate(p) \
                and not ASIDE.search(f"{p.label} {p.conditions}") and not municipal(p):
            issues.append(Issue(severity="error", code="unplaced", page=p.page, message=
                f"{p.value} {p.unit} ({p.label[:60]}) keiner Spannungsebene oder Benutzungsdauer zuzuordnen"))
    for (area, voltage, field), found in cells.items():
        found = [p for p in found if not p.converted] or found
        values = {round(abs(p.amount_std) if field == "modul1_reduzierung" else p.amount_std, 4): p for p in found}
        if field == "lp_monat" and len(values) > 1:  # Tagespreise für Monate mit 28 bis 31 Tagen daneben (Bühl)
            high = max(values)
            values = {v: p for v, p in values.items() if v == high or not (v and 27.9 < high / v < 31.1)}
        if len(values) == 2:  # Tagespreise mit Jahreseinheit beschriftet (Monheim): 1/365 des Jahrespreises
            low, high = sorted(values)
            if low > 0 and abs(365 * low - high) <= 365 * 0.00051:
                values = {high: values[high]}
            elif high - low < 0.0051 and round(high, 2) == round(low, 2):  # gerundet und mit mehr Stellen für den Datenaustausch
                values = {round(high, 2): values[high]}
        if field == "modul1_reduzierung":  # einzelne Bestandteile wie 67,23 (Preisobergrenze Steuerbox) sind nicht die Reduzierung
            values = {v: p for v, p in values.items() if p.unit_std == "EUR/year" or v >= 70 or len(values) > 1}
            if not values:
                continue
        if field == "modul1_reduzierung" and len(values) > 1:
            values = settle_module1(values, cells.get((area, "NS", "slp_arbeitspreis"), []))
        if field == "modul2_arbeitspreis":  # der volle Arbeitspreis ist nie der auf 40 % gesenkte
            full = {round(e.amount_std, 4) for e in cells.get((area, "NS", "slp_arbeitspreis"), [])}
            values = {v: p for v, p in values.items() if v not in full}
            if not values:
                continue
        if field == "modul2_arbeitspreis" and len(values) > 1:  # daneben steht oft der volle Arbeitspreis als Bezug
            energy = cells.get((area, "NS", "slp_arbeitspreis"), [])
            values = {v: p for v, p in values.items() if any(abs(v - 0.4 * e.amount_std) < 0.011 for e in energy)} or values
        row = rows.setdefault((area, voltage), {"area": area, "voltage": voltage, **dict.fromkeys(FIELDS), "pages": []})
        row["pages"] = sorted(set(row["pages"]) | {p.page for p in values.values()})
        if len(values) == 1:
            row[field] = next(iter(values))
        else:
            for page in sorted({p.page for p in values.values()}):
                issues.append(Issue(severity="error", code="ambiguous", page=page, message=
                    f"{voltage} {field}: widersprüchliche Werte {', '.join(map(str, sorted(values)))}"))
    for row in rows.values():
        # Monatsleistungspreis als Jahreswert gedruckt ("€/kW*a", taggenau berechnet): das Doppelte des Jahrespreises, also 1/12.
        if row["lp_monat"] and row["lp_ab_2500"] and abs(row["lp_monat"] / row["lp_ab_2500"] - 2) < 0.005:
            row["lp_monat"] = round(row["lp_monat"] / 12, 2)
    return sorted(rows.values(), key=lambda r: (r["area"], VOLTAGES.index(r["voltage"]))), issues
