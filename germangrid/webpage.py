"""Betreiber, die Netzentgelte nur als Webseite oder Excel-Datei veröffentlichen: Text und Tabellen als PDF ablegen.

Gleicher Inhalt ergibt dasselbe PDF, damit unveränderte Seiten nicht täglich neu ausgewertet werden.
"""
import io
import re
from html.parser import HTMLParser

import openpyxl
import pymupdf

SKIP = {"script", "style", "nav", "header", "footer", "noscript", "template", "svg", "select", "button"}
BLOCK = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table", "tr", "main", "figure"}
WIDTH, HEIGHT, MARGIN, SIZE, LEADING = 842, 595, 36, 9, 13  # A4 quer


class Lines(HTMLParser):
    """Eine Zeile je Absatz und je Tabellenzeile, Zellen durch | getrennt."""

    def __init__(self):
        super().__init__()
        self.lines, self.current, self.skipping, self.cell = [], [], 0, 0

    def flush(self):
        line = " ".join("".join(self.current).replace("\xa0", " ").split())
        if line.strip(" |"):
            self.lines.append(line)
        self.current = []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skipping += 1
        elif tag in ("td", "th"):
            self.cell += 1
        elif tag == "tr" or (tag in BLOCK and not self.cell):
            self.flush()
        else:
            self.current.append(" ")

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in ("td", "th"):
            self.cell = max(0, self.cell - 1)
            self.current.append(" | ")
        elif tag == "tr" or (tag in BLOCK and not self.cell):
            self.flush()

    def handle_data(self, data):
        if not self.skipping:
            self.current.append(data)


def lines_of(html):
    parser = Lines()
    parser.feed(html)
    parser.flush()
    return parser.lines


def of_year(lines, year):
    """Stehen Preisblätter mehrerer Jahre untereinander, nur das gesuchte behalten."""
    heads = [(i, m[1]) for i, line in enumerate(lines) if len(line) < 120 and re.search(r"preisblatt|entgelt", line, re.I)
             and (m := re.search(r"g(?:ü|ue)ltig ab (?:dem )?0?1\. ?(?:0?1\.|januar) ?(20\d\d)", line, re.I))]
    for n, (start, y) in enumerate(heads):
        if y == str(year):
            return lines[start:next((i for i, other in heads[n:] if other != y), None)]
    return lines


def decode(body):
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", "replace")


def lines_of_excel(body):
    """Zahlen so, wie Excel sie anzeigt: deutsches Komma, zwei bis vier Nachkommastellen."""
    def text(cell):
        if isinstance(cell.value, float) or (isinstance(cell.value, int) and "0.0" in cell.number_format):
            shown = f"{cell.value:.4f}"
            return (shown[:-2] if shown.endswith("00") else shown).replace(".", ",")
        return "" if cell.value is None else " ".join(str(cell.value).split())

    book = openpyxl.load_workbook(io.BytesIO(body), data_only=True)
    out = []
    for sheet in book.worksheets:
        if sheet.sheet_state == "visible":
            out.append(sheet.title)
            for row in sheet.iter_rows():
                cells = [t for c in row if (t := text(c))]
                if cells:
                    out.append(" | ".join(cells))
    return out


def to_pdf(html, year):
    return write(of_year(lines_of(html), year))


def excel_to_pdf(body):
    return write(lines_of_excel(body))


def write(lines):
    font, out, y, writer = pymupdf.Font("helv"), pymupdf.open(), HEIGHT, None
    for line in lines:
        rows, row = [], ""
        for word in line.split(" "):
            if row and font.text_length(f"{row} {word}", SIZE) > WIDTH - 2 * MARGIN:
                rows.append(row)
                row = word
            else:
                row = f"{row} {word}".strip()
        for text in [*rows, row]:
            y += LEADING
            if y > HEIGHT - MARGIN:
                if writer:
                    writer.write_text(out[-1])
                page = out.new_page(width=WIDTH, height=HEIGHT)
                writer, y = pymupdf.TextWriter(page.rect), MARGIN + SIZE
            writer.append((MARGIN, y), text, font=font, fontsize=SIZE)
    if not writer:
        raise ValueError("ohne Text")
    writer.write_text(out[-1])
    out.set_metadata({})
    return out.tobytes(garbage=3, deflate=True, no_new_id=True)
