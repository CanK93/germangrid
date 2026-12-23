"""Hochlastzeitfenster (§ 19 Abs. 2 Satz 1 StromNEV) finden: in vorhandenen Preisblättern und auf den Seiten der Betreiber.

Kennt keine KI und keine Suchmaschine. Ergebnis sind Zeilen "HLF {json}" im Protokoll: je Fundstelle die Wörter mit
ihrer Lage auf der Seite. Daraus entsteht data/hlf.csv.
"""
import base64
import json
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urljoin, urlsplit

import pymupdf

from . import acquire as acq
from .webpage import decode, lines_of, lines_of_excel

TOPIC = re.compile(r"hoch-?\s?last(?!-?\s?(tarif|stufe))|\bhlzf|\bhlf\b|hochlz|hochzeitlast", re.I)
NEAR = re.compile(r"atypisch|sondernetz|sonderform|individuelle\w* ?(netz)?entgelt|(§|paragra(ph|f)) ?19\b|\b19 ?(abs|stromnev)", re.I)
CLOCK = re.compile(r"\b\d{1,2}:\d\d\b|\b\d{1,2}\.\d\d\s*(?:uhr|-|–|bis)|\b\d{1,2}\s*(?:-|–|bis)\s*\d{1,2}\s*uhr", re.I)
FILE = re.compile(r"\.(pdf|xlsx?|csv|zip|docx?)\b", re.I)


def words_of(page):
    return [[round(w[0]), round(w[1]), round(w[2]), round(w[3]), w[4]] for w in page.get_text("words", sort=True)]


def rules_of(page):
    """Waagrechte und senkrechte Linien: Sie zeigen, zu welcher Tabellenzelle eine Uhrzeit gehört."""
    found = set()
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l":
                a, b = item[1], item[2]
                boxes = [(min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y))]
            elif item[0] == "re":
                x0, y0, x1, y1 = item[1]
                boxes = [(x0, y0, x1, y1)] if min(x1 - x0, y1 - y0) < 3 else \
                    [(x0, y0, x1, y0), (x0, y1, x1, y1), (x0, y0, x0, y1), (x1, y0, x1, y1)]
            else:
                continue
            for x0, y0, x1, y1 in boxes:
                if max(x1 - x0, y1 - y0) >= 5 and min(x1 - x0, y1 - y0) < 3:
                    found.add((round(x0), round(y0), round(x1), round(y1)))
    return sorted(found)[:3000]


def emit(kind, operator, url, page, content, sha="", note=""):
    packed = base64.b64encode(zlib.compress(json.dumps(content, ensure_ascii=False).encode(), 9)).decode()
    parts = [packed[i:i + 8000] for i in range(0, len(packed), 8000)]
    head = {"kind": kind, "id": operator, "url": url, "page": page, "sha": sha, "note": note, "of": len(parts)}
    print("".join(f"HLF {json.dumps(head | {'part': n, 'data': p}, ensure_ascii=False)}\n" for n, p in enumerate(parts)), end="", flush=True)


def pages_with_windows(pdf):
    """Seiten, die Hochlastzeitfenster nennen und Uhrzeiten enthalten, samt Folgeseite einer Tabelle."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        texts = [p.get_text() for p in doc]
        hits = [n for n, t in enumerate(texts) if TOPIC.search(t) and len(CLOCK.findall(t)) >= 2]
        return [(n + 1, words_of(doc[n])) for n in hits], len(texts), sum(map(len, texts))


def scan(data, year):
    """Alle schon abgelegten Preisblätter durchsuchen."""
    seen = set()
    for row in data.acquisition().values():
        sha = row["sha256"]
        if int(row["year"]) != year or not sha or (row["operator_id"], sha) in seen or not data.document(sha).exists():
            continue
        seen.add((row["operator_id"], sha))
        for number, words in pages_with_windows(data.document(sha).read_bytes())[0]:
            emit("blatt", row["operator_id"], row["url"], number, words, sha)
    print("durchsucht:", len(seen))


def show_sources(data, year, only=(), images=False):
    """Die in data/hlf_quellen.csv eingetragenen Dokumente mit Wörtern und Tabellenlinien ausgeben."""
    def one(row):
        path = data.document(row["sha256"])
        if path.exists():
            body = path.read_bytes()
        else:
            with acq.client() as http:
                body = acq.fetch(http, row["url"]).body
        if b"%PDF-" not in body[:1024]:
            return emit("fehler", row["operator_id"], row["url"], 0, [], note="nicht abrufbar")
        sha, count = data.store_document(body)
        wanted = {n for n, _ in pages_with_windows(body)[0]}
        with pymupdf.open(stream=body, filetype="pdf") as doc:
            for n, page in enumerate(doc, 1):
                if n in wanted or (count <= 8 or n - 1 in wanted) and CLOCK.search(page.get_text()):
                    if images:
                        shot = page.get_pixmap(dpi=110).tobytes("jpeg", jpg_quality=45)
                        emit("bild", row["operator_id"], row["url"], n, base64.b64encode(shot).decode(), sha)
                        continue
                    page.remove_rotation()
                    emit("tabelle", row["operator_id"], row["url"], n, {"words": words_of(page), "rules": rules_of(page)}, sha)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, [r for r in data.table("hlf_quellen.csv") if int(r["year"]) == year and r["sha256"] and (not only or r["operator_id"] in only)]))


def rank_link(link, text, year):
    """0 = uninteressant; Dokumente zu Hochlastzeitfenstern des Jahres zuerst."""
    label = re.sub(r"[_+%-]+", " ", unquote(f"{urlsplit(link).path} {urlsplit(link).query} {text}"))
    name = re.sub(r"[_+%-]+", " ", unquote(f"{re.sub(r'/(?=[?]|$)', '', link).rsplit('/', 1)[-1]} {text}"))  # auch ".../fenster-2027/?id=5"
    points = 10 if TOPIC.search(label) else 4 if NEAR.search(label) else 0
    if not points or re.search(r"\bgas\b", name, re.I) and not re.search("strom", name, re.I):
        return 0
    years = set(re.findall(r"20[1-4]\d", name))
    return points + (6 if str(year) in years else -3 if years else 0)


def find(http, pages, year, max_pages=16):
    """Von den bekannten Netzseiten aus suchen -> ([(Link, Text, Rang)], [(Seite, Zeilen)], Zustände der Abrufe, [(Seite, HTML-Stücke)])."""
    queue, seen, files, inline, states, raw = [(p, 0, 9) for p in pages], set(pages), {}, [], [], []
    hosts = {urlsplit(p).netloc.removeprefix("www.") for p in pages}
    for _ in range(max_pages):
        if not queue:
            break
        queue.sort(key=lambda q: -q[2])
        url, depth, _ = queue.pop(0)
        r = acq.fetch(http, url, attempts=2)
        states.append(r.state)
        if r.state != "ok" or b"%PDF-" in r.body[:1024]:
            continue
        html = decode(r.body)
        lines = lines_of(html)
        if any(TOPIC.search(x) for x in lines) and sum(len(CLOCK.findall(x)) for x in lines) >= 2:
            inline.append((url, lines))
        if pieces := unlinked(html, year):
            raw.append((url, pieces))
        near = beside(html, r.url or url, year)
        for link in embedded(html, r.url or url):
            if (rank := rank_link(link, "", year)) >= 16:
                files.setdefault(link, ("", rank))
        for link, text in acq.parse_links(html, r.url or url):
            if urlsplit(link).scheme != "https" or link in seen:
                continue
            rank, menu = rank_link(link, text, year), acq.relevance(link, text)
            if rank > 0 and (rank >= 16 or FILE.search(link) or re.search(r"download|file|media|dokument", link, re.I)):
                files[link] = max((text, rank), files.get(link, ("", 0)), key=lambda x: x[1])
            elif link in near:
                files[link] = (near[link], 16)
            elif depth < 3 and (rank > 0 or menu) and urlsplit(link).netloc.removeprefix("www.") in hosts and not FILE.search(link):
                seen.add(link)
                queue.append((link, depth + 1, menu + max(rank, 0)))
        if any(rank >= 16 for _, rank in files.values()):
            break
        time.sleep(0.4)
    return sorted(((u, *v) for u, v in files.items()), key=lambda x: -x[2])[:8], inline, states, raw


def next_year(url, year):
    """Gleicher Pfad mit dem neuen Jahr, falls nur das Blatt des Vorjahres verlinkt ist."""
    old = str(year - 1)
    folder, name = url.rsplit("/", 1)
    if old not in name:
        return []
    name = name.replace(old, str(year))
    moved = re.sub(rf"/{year - 2}(/\d\d)?$", lambda m: f"/{old}{m[1] or ''}", folder)
    return list(dict.fromkeys([f"{moved}/{name}", f"{folder}/{name}"]))


def behind(http, url, text, year):
    """Datei hinter einer Downloadseite: dort steht der eigentliche Link."""
    r = acq.fetch(http, url, attempts=2)
    if r.state != "ok" or b"%PDF-" in r.body[:1024] or b"<html" not in r.body[:3000].lower():
        return []
    found = {link: rank_link(link, f"{t} {text}", year) for link, t in acq.parse_links(decode(r.body), r.url or url)
             if link != url and (FILE.search(link) or re.search(r"download|wpdmdl", link))}
    return [(link, text, rank) for link, rank in sorted(found.items(), key=lambda x: (-x[1], str(year) not in x[0]))[:3] if rank >= 10]


def beside(html, base, year):
    """Dateien, deren Link selbst nichts verrät ("Herunterladen"), die aber direkt hinter der passenden Überschrift stehen."""
    out = {}
    for m in re.finditer(r"<a\b[^>]*?href\s*=\s*[\"']?([^\"'\s>]+)", html, re.I):
        text = " ".join(re.sub(r"<[^>]*>|&nbsp;", " ", html[max(0, m.start() - 900):m.start()]).split())[-160:]
        last = [t for t in TOPIC.finditer(text)]
        if last and str(year) in text[last[-1].start():]:
            for link, _ in acq.parse_links(f'<a href="{m[1]}">x</a>', base)[:1]:
                if link.startswith("https://") and re.search(r"\.(pdf|xlsx?|csv)\b|download|file|media|dokument|asset", link, re.I):
                    out.setdefault(link, text[last[-1].start():])
    return out


def embedded(html, base):
    """Dateiadressen aus Skripten und Datenblöcken der Seite, die nie als <a href> im HTML stehen."""
    html = html.replace("\\/", "/").replace('\\"', '"')
    found = re.findall(r"""["']((?:https://|/)[^"'<>\\]+?\.(?:pdf|xlsx?|csv))["'?]""", html, re.I)
    return list(dict.fromkeys(urljoin(base, x) for x in found))


def unlinked(html, year):
    """HTML rund um "Hochlastzeitfenster <Jahr>": zeigt, warum dort kein Link erkannt wurde."""
    return [html[max(0, m.start() - 400):m.end() + 600] for m in re.finditer(rf"(?:hoch-?last|hlzf|hlf|hochzeitlast).{{0,200}}?{year}", html, re.I | re.S)][:3]


def snapshot(operator, url, body, sha, text, pages=3):
    with pymupdf.open(stream=body, filetype="pdf") as doc:
        for n in range(min(pages, len(doc))):
            shot = doc[n].get_pixmap(dpi=100, colorspace=pymupdf.csGRAY).tobytes("jpeg", jpg_quality=40)
            emit("bild", operator, url, n + 1, base64.b64encode(shot).decode(), sha, text)


def visit(data, http, operator, pages, year, max_pages=16):
    direct = [p for p in pages if FILE.search(p)]  # von Hand angegebene Dateien
    files, inline, states, raw = find(http, [p for p in pages if p not in direct], year, max_pages)
    files = [(u, "", 16) for u in direct] + files
    if not any(rank >= 16 for *_, rank in files):
        for url, pieces in raw[:2]:
            emit("html", operator, url, 0, pieces)
        files = [(u, t, 16) for url, t, rank in files if rank == 7 for u in next_year(url, year)][:4] + files
    files = [x for f in files for x in [*(behind(http, *f[:2], year) if f[2] >= 10 and not FILE.search(f[0]) else []), f]]
    for url, lines in inline:
        emit("seite", operator, url, 0, lines)
    good = 0
    for url, text, rank in files:
        if good and rank < 16:
            break
        r = acq.fetch(http, url, attempts=2)
        if r.state != "ok":
            emit("fehler", operator, url, 0, [text], note=r.detail)
            continue
        try:
            if b"%PDF-" in r.body[:1024]:
                sha, _ = data.store_document(r.body)
                found = pages_with_windows(r.body)[0]
                good += rank >= 16
                if not found and rank >= 10:  # eingescannt oder Tabelle als Bild
                    snapshot(operator, url, r.body, sha, text)
                    with pymupdf.open(stream=r.body, filetype="pdf") as doc:
                        found = [(1, words_of(doc[0]))]
                for number, words in found:
                    emit("pdf", operator, url, number, words, sha, text)
                good += bool(found)
            elif r.body.startswith(b"PK") and re.search(r"\.xlsx", url, re.I):
                emit("excel", operator, url, 0, lines_of_excel(r.body)[:400], note=text)
                good += 1
            elif r.body.startswith(b"\xd0\xcf\x11\xe0") and len(r.body) < 400_000:  # altes Excel: unverändert mitgeben
                emit("xls", operator, url, 0, base64.b64encode(r.body).decode(), note=text)
                good += 1
            elif re.search(r"\.csv", url, re.I):
                emit("csv", operator, url, 0, decode(r.body).splitlines()[:400], note=text)
                good += 1
            else:
                lines = lines_of(decode(r.body)) if b"<html" in r.body[:3000].lower() else []
                hit = any(TOPIC.search(x) for x in lines) and any(CLOCK.search(x) for x in lines)
                emit("seite" if hit else "anders", operator, url, 0, lines if hit else [text], note=text)
        except Exception as exc:  # eine kaputte Datei darf die Suche nicht beenden
            emit("fehler", operator, url, 0, [text], note=f"{type(exc).__name__}: {exc}"[:200])
    print(f"BETREIBER {operator} Seiten={len(states)} gesperrt={states.count('blocked')} ok={states.count('ok')} "
          f"Dateien={len(files)} inline={len(inline)} beste={files[0][2] if files else 0}", flush=True)


def crawl(data, year, only=()):
    """Betreiberseiten abklappern, je Server nacheinander. only: Betriebsnummern, dahinter jeweils zusätzliche Adressen."""
    by_host, pages, current = {}, {}, None
    for word in only:
        if not word.startswith("https://"):
            current = word
        elif current:
            pages.setdefault(current, []).append(word)
    for s in data.sources(year):
        page = s["official_page"]
        if page.startswith("https://") and not FILE.search(urlsplit(page).path) and (not only or s["operator_id"] in only):
            have = pages.setdefault(s["operator_id"], [])
            if page not in have:
                have.append(page)
    for operator, starts in pages.items():
        by_host.setdefault(urlsplit(starts[0]).netloc, []).append((operator, starts[:6]))

    def run(jobs):
        with acq.client() as http:
            for operator, starts in jobs:
                try:
                    if only:  # gezielte Nachsuche: auch von der Startseite aus und länger
                        starts = list(dict.fromkeys([*starts, "https://" + urlsplit(starts[0]).netloc + "/"]))
                    visit(data, http, operator, starts, year, 35 if only else 16)
                except Exception as exc:  # ein Betreiber darf die Suche nicht beenden
                    print(f"BETREIBER {operator} FEHLER {type(exc).__name__}: {exc}", flush=True)

    with ThreadPoolExecutor(24) as pool:
        list(pool.map(run, by_host.values()))
