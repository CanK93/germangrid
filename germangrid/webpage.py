"""Betreiber, die Netzentgelte nur als Webseite veröffentlichen: Text und Tabellen als PDF ablegen.

Gleicher Inhalt ergibt dasselbe PDF, damit unveränderte Seiten nicht täglich neu ausgewertet werden.
"""
from html.parser import HTMLParser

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


def to_pdf(html):
    font, out, y, writer = pymupdf.Font("helv"), pymupdf.open(), HEIGHT, None
    for line in lines_of(html):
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
        raise ValueError("Webseite ohne Text")
    writer.write_text(out[-1])
    out.set_metadata({})
    return out.tobytes(garbage=3, deflate=True, no_new_id=True)
