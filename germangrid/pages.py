"""PDF-Text und Zahleninventar: Grundlage der Vollständigkeitsprüfung."""
import re
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

from .units import MINUS

# Preise stehen mit Dezimalkomma und mindestens zwei Nachkommastellen im Text.
NUMBER = r"(?<![\d.,])(?:\d{1,3}(?:\.\d{3})+|\d+)"
PRICE = re.compile(NUMBER + r",\d{2,12}(?![\d,]|\s*(?:kV|%))"
                   # Kürzere Zahlen nur mit Geldeinheit direkt dahinter ("1,1 ct/kvarh").
                   + "|" + NUMBER + r",\d(?=\s*(?:ct|cent|€|eur))", re.IGNORECASE)
# Höchstsätze der Konzessionsabgabenverordnung, netto und brutto.
CONCESSION = {"0,11", "0,61", "1,32", "1,59", "1,99", "2,39", "0,13", "0,131", "0,73", "0,726",
              "1,57", "1,571", "1,89", "1,892", "2,37", "2,368", "2,84", "2,844", "0,00"}


def key(text):
    """Vergleichsschlüssel einer gedruckten Zahl ohne Vorzeichen, Tausenderpunkt und Leerzeichen."""
    return re.sub(r"[^\d,]", "", text.translate(MINUS))


@dataclass
class Page:
    number: int
    text: str
    values: list = field(default_factory=list)
    skipped: str = ""

    @property
    def counter(self):
        return Counter(self.values)


def read_pages(pdf):
    pages = []
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for number, page in enumerate(doc, 1):
            text = page.get_text("text", sort=True)
            values = [key(m.group()) for m in PRICE.finditer(text)]
            pages.append(Page(number, text, values, skip_reason(text, values)))
    return pages


def skip_reason(text, values):
    """Lange Listen, die keine Netzentgelte des Preisblatts sind, gar nicht erst an die KI geben."""
    if len(values) > 12 and set(values) <= CONCESSION:
        return "Konzessionsabgaben je Gemeinde"
    # Elfstellige Nummern allein genügen nicht: auch Artikelnummern neben echten Preisen sehen so aus.
    if len(values) > 12 and len(re.findall(r"(?<!\d)\d{11}(?!\d)", text)) >= 0.8 * len(values) \
            and not re.search(r"kwh|\bkw|/\s*kw|zähler|ablesung|leistungspreis|arbeitspreis", text.casefold()):
        return "Individuelle Entgelte je Marktlokation"
    return ""


def readable(pages):
    return any(p.values for p in pages)


def plan(pages, max_values=45, max_pages=3):
    """Benachbarte Preisseiten zu überschaubaren Aufrufen bündeln."""
    chunks, current, count = [], [], 0
    for page in (p for p in pages if p.values and not p.skipped):
        adjacent = current and page.number == current[-1].number + 1
        if current and (not adjacent or count + len(page.values) > max_values or len(current) >= max_pages):
            chunks.append(current)
            current, count = [], 0
        current.append(page)
        count += len(page.values)
    return chunks + ([current] if current else [])


def subset(pdf, numbers):
    """PDF nur mit den genannten physischen Seiten."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        doc.select([n - 1 for n in numbers])
        return doc.tobytes(garbage=3, deflate=True)


def hidden(pdf, number, value):
    """Steht die Zahl nur unsichtbar im PDF (alte Textebene, weiße Schrift)? Geprüft am gerenderten Bild."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[number - 1]
        spots = page.search_for(value.strip())
        return bool(spots) and all(page.get_pixmap(clip=r, dpi=100).is_unicolor for r in spots)
