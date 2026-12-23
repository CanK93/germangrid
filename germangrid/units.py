"""Deutsche Zahlen und Einheiten deterministisch normieren (keine KI)."""
import re
from decimal import Decimal, InvalidOperation

MINUS = str.maketrans({"−": "-", "–": "-", "—": "-", "\u00a0": " ", "\u202f": " "})


def parse_number(text):
    s = re.sub(r"[^\d,.\-]", "", text.translate(MINUS))
    negative = s.startswith("-") or s.endswith("-")
    s = s.strip("-.,")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"keine Zahl: {text!r}") from None
    return float(-value if negative else value)


def standard_unit(unit, category, days):
    """-> (Normeinheit, Faktor, aus Tagespreis hochgerechnet?) oder None bei unbekannter Einheit."""
    u = re.sub(r"[\s().*·/\\]", "", unit.casefold().replace("euro", "€").replace("eur", "€")
               .replace("cent", "ct"))
    cent = 0.01 if "ct" in u else 1.0
    if not u or not ("€" in u or "ct" in u):
        return ("%", 1.0, False) if "%" in u else None
    if "kvarh" in u:
        return "ct/kvarh", 1.0 if "ct" in u else 100.0, False
    if "mwh" in u:
        return "ct/kWh", 0.1 * cent, False
    if "kwh" in u:
        return "ct/kWh", 1.0 if "ct" in u else 100.0, False
    rest = u.replace("€", "").replace("ct", "")
    capacity = "kw" in rest
    rest = rest.replace("kw", "")
    daily, monthly = "tag" in rest or rest == "d", "mon" in rest or rest in ("m", "um")
    yearly = "jahr" in rest or "anno" in rest or rest in ("a", "pa", "j")
    if capacity:
        if category == "rlm_monthly" and yearly:
            yearly, monthly = False, True  # manche Preisblätter drucken "€/kWa" auch über Monatspreise
        if daily and category == "rlm_monthly":
            return "EUR/kW/day", cent, False
        if daily:
            return "EUR/kW/year", cent * days, True
        if monthly or (category == "rlm_monthly" and not yearly):
            return "EUR/kW/month", cent, False
        return "EUR/kW/year", cent, False
    if daily:
        return "EUR/year", cent * days, True
    if monthly:
        return "EUR/month", cent, False
    if yearly:
        return "EUR/year", cent, False
    return "EUR", cent, False
