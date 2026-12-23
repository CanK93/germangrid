"""Dokumente beschaffen. Kennt keine KI: Ergebnis ist ein PDF im Cache und ein Status je Quelle.

Status: ok | unchanged | blocked (Seite lässt automatische Abrufe nicht zu) | gone | not_pdf | unavailable
Sperren werden respektiert und nicht umgangen. Solche PDFs kommen über `import-pdf` ins System
oder über einen `acquire`-Lauf von einem Anschluss, den der Betreiber zulässt.
"""
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from aia_chaser import AiaChaser
from aia_chaser.exceptions import AiaChaserError

from .data import now
from .providers import ProviderError, QuotaExhausted
from .validation import same_operator
from .webpage import decode, excel_to_pdf, to_pdf

AGENT = "GermanGrid/2.0 (+https://github.com/CanK93/germangrid)"
LIMIT = 40 * 1024 * 1024
GOOD = ("ok", "unchanged")


@dataclass
class Response:
    state: str
    status: int | str = ""
    body: bytes = b""
    detail: str = ""
    etag: str = ""
    last_modified: str = ""
    url: str = ""


def client(verify=True):
    return httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": AGENT, "Accept-Language": "de"}, verify=verify)


def complete_chain(url):
    """Manche Server liefern ihr Zwischenzertifikat nicht mit. Wie ein Browser nachladen und dann voll prüfen."""
    return client(AiaChaser().make_ssl_context_for_url(url))


def fetch(http, url, etag="", last_modified="", attempts=3, chain=True):
    if urlsplit(url).scheme != "https":
        return Response("unavailable", detail="nur HTTPS")
    headers = {k: v for k, v in {"If-None-Match": etag, "If-Modified-Since": last_modified}.items() if v}
    detail, status = "", ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(3 * 3 ** (attempt - 1))
        try:
            with http.stream("GET", url, headers=headers) as r:
                status, detail = r.status_code, f"HTTP {r.status_code}"
                if status == 304:
                    return Response("unchanged", status)
                if status in (401, 403) or r.headers.get("cf-mitigated"):
                    return Response("blocked", status, detail="Automatischer Abruf wird abgelehnt")
                if status in (404, 410):
                    return Response("gone", status, detail="Link existiert nicht mehr")
                if status == 429 or status >= 500:
                    continue
                if not r.is_success:
                    return Response("unavailable", status, detail=detail)
                if r.url.scheme != "https":
                    return Response("unavailable", status, detail="unsichere Weiterleitung")
                body = bytearray()
                for part in r.iter_bytes():
                    body += part
                    if len(body) > LIMIT:
                        return Response("unavailable", status, detail="größer als 40 MB")
                return Response("ok", status, bytes(body), etag=r.headers.get("etag", ""),
                                last_modified=r.headers.get("last-modified", ""), url=str(r.url))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            detail = type(exc).__name__
            if "unable to get local issuer" in str(exc) and chain:
                try:
                    with complete_chain(url) as chained:
                        return fetch(chained, url, etag, last_modified, attempts, chain=False)
                except (AiaChaserError, OSError, ValueError):
                    return Response("unavailable", detail="Zertifikat des Servers nicht prüfbar")
    return Response("unavailable", status, detail=f"{detail} nach {attempts} Versuchen")


def acquire_one(data, http, source, known):
    """Eine Quelle abrufen -> Zeile für acquisition.csv."""
    base = {"operator_id": source["operator_id"], "year": int(source["year"]), "url": source["url"]}
    have = known.get("sha256") and data.document(known["sha256"]).exists()
    r = fetch(http, source["url"], known.get("etag", "") if have else "", known.get("last_modified", "") if have else "")
    row = base | {"state": r.state, "http_status": r.status, "detail": r.detail}
    if r.state == "ok":
        try:
            body = r.body
            if source.get("origin") == "webpage":
                body = to_pdf(decode(body), base["year"])
            elif source.get("origin") == "manual" and ".xlsx" in source["url"].casefold() and body.startswith(b"PK"):
                body = excel_to_pdf(body)
            sha, pages = data.store_document(body)
        except ValueError as exc:
            return row | {"state": "not_pdf", "detail": str(exc)}
        fetched = known.get("fetched_at") if known.get("sha256") == sha else None
        row |= {"sha256": sha, "pages": pages, "etag": r.etag, "last_modified": r.last_modified,
                "fetched_at": fetched or now()}
    return row


def acquire(data, year, operator=None, http=None, report=print, missing=False):
    """Alle Quellen eines Jahres abrufen; tote Links über die offizielle Seite des Betreibers ersetzen.

    missing: nur Betreiber, für die noch keine Preise vorliegen, und neu eingetragene Quellen.
    """
    http = http or client()
    by_hand = {(s["operator_id"], s["url"]) for s in data.sources(year) if s["origin"] == "manual"}  # von Hand geprüft
    for (oid, y, url), row in data.acquisition().items():
        if y == year and operator in (None, oid) and (oid, url) not in by_hand and row.get("sha256") and data.document(row["sha256"]).exists() \
                and fictive(read_text(data, row["sha256"]), url):
            page = next((s["official_page"] for s in data.sources(year, oid) if s["url"] == url), "")
            data.drop_source(oid, year, url)
            if page:
                data.add_source(oid, year, page, page, "official_page")
            report(f"{'verworfen':<12}{oid}  fiktive Netzentgelte ohne Bundeszuschuss: {url[:110]}")
    known = data.acquisition()
    # Solange nur vorläufige Entgelte vorliegen, auch nach dem endgültigen Preisblatt schauen.
    # Dasselbe, wenn ein Teil fehlt, z. B. nur das Blatt ohne Leistungsmessung vorliegt.
    preliminary = {r["document"]["url"] for r in data.current(year) if r["info"]["publication_status"] == "preliminary"
                   or not any(row["lp_ab_2500"] is not None for row in r["core"])}
    by_host = defaultdict(list)
    wanted = {r["operator_id"] for r in data.missing(year)} if missing else None
    for s in data.sources(year, operator):
        if wanted is not None and s["operator_id"] not in wanted and (s["url"] == s["official_page"] or (s["operator_id"], year, s["url"]) in known):
            continue
        by_host[urlsplit(s["url"]).netloc].append(s)

    def from_page(source):
        oid, page = source["operator_id"], source["official_page"]
        have = {s["url"] for s in data.sources(year, oid)} - {page}
        links = find_links(http, page, year)
        covered = set()
        known_parts = [parts_of(read_text(data, r["sha256"])) for k, r in data.acquisition().items()
                       if k[:2] == (oid, year) and k[2] in have and r.get("sha256") and data.document(r["sha256"]).exists()]
        for url in links:
            if url in have:
                continue
            found = acquire_one(data, http, {**source, "url": url}, {})
            text = read_text(data, found["sha256"]) if found["state"] == "ok" else ""
            reason = found["detail"] if found["state"] != "ok" else rejection(text, year, url)
            parts = parts_of(text)
            if not reason and covered and parts <= covered:
                reason = "Teil schon vorhanden"
            if not reason and known_parts and "rlm" not in parts and parts not in known_parts and parts <= set().union(*known_parts):
                reason = "ergänzt nichts"
            if reason and found["state"] != "blocked":
                report(f"{'verworfen':<12}{oid}  {reason}: {url[:110]}")
                continue
            if found["state"] == "ok" or (found["state"] == "blocked" and not have and not covered):
                data.add_source(oid, year, url, page, "official_page")
                data.record(**found)
                report(f"{found['state']:<12}{oid}  neu gefunden: {url[:100]}")
                covered |= parts_of(text) or {"rlm", "slp"}
                if {"rlm", "slp"} <= covered:
                    return
        if source["url"] == page and not have and not covered:
            data.record(operator_id=oid, year=year, url="", state="not_found",
                        detail="Seite erreichbar, aber kein passendes PDF erkannt" if (r := fetch(http, page, attempts=2)).state == "ok"
                        else f"Seite nicht erreichbar: {r.detail}")
            report(f"{'not_found':<12}{oid}  {page[:90]} {r.state} {r.detail}")

    def run(sources):  # je Server nacheinander, mit Pause
        for i, source in enumerate(sources):
            if i:
                time.sleep(1)
            if source["url"] == source["official_page"] and source["origin"] != "webpage":  # Netzseite statt PDF eingetragen
                if len(data.sources(year, source["operator_id"])) == 1:  # gefundene PDFs führen die Seite selbst mit
                    from_page(source)
                continue
            k = (source["operator_id"], int(source["year"]), source["url"])
            row = acquire_one(data, http, source, known.get(k, {}))
            data.record(**row)
            report(f"{row['state']:<12}{source['operator_id']}  {source['url'][:110]} {row['detail']}")
            if source["official_page"] and source["origin"] != "webpage" and (row["state"] in ("gone", "not_pdf") or source["url"] in preliminary):
                from_page(source)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(run, by_host.values()))
    return [r for r in data.acquisition().values() if int(r["year"]) == year
            and (operator is None or r["operator_id"] == operator)]


# --- Preisblatt auf der Betreiberseite finden ---------------------------------
class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.href, self.text, self.base = [], None, [], ""

    def handle_starttag(self, tag, attrs):
        if tag == "base" and not self.base:
            self.base = dict(attrs).get("href") or ""
        if tag == "a":
            a = dict(attrs)  # data-downloadurl: Knopf des WordPress Download Managers
            click = re.search(r"location(?:\.href)?\s*=\s*['\"]([^'\"]+)", a.get("onclick") or "")
            self.href, self.text = a.get("data-downloadurl") or (click[1] if click else a.get("href")), [a.get("title") or ""]

    def handle_data(self, data):
        if self.href:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(" ".join(self.text).split())))
            self.href = None


def parse_links(html, base):
    parser = Links()
    parser.feed(html)
    base = urljoin(base, parser.base)  # <base href="/">: relative Links beziehen sich nicht auf die Seite selbst
    out = []
    for href, text in parser.links:
        try:
            link = urljoin(base, href.strip(" \t\r\n\"'")).split("#")[0]
        except ValueError:
            continue
        link = re.sub(r"[?&](cb|_|ts|tmstv|refresh)=\w+$", "", link)  # Zeitstempel gegen Zwischenspeicher: sonst täglich eine "neue" Quelle
        if viewer := re.search(r"viewer\.html\?file=([^&]+)", link):  # eingebetteter PDF-Betrachter
            link = urljoin(link, unquote(viewer[1]))
        out.append((re.sub(r"^http://", "https://", link), text))
    return out


def score(url, text, year, page=""):
    """Wie wahrscheinlich ist der Link das allgemeine Strom-Preisblatt des Jahres? 0 = nein."""
    parts = urlsplit(url)
    s = re.sub(r"[\W_]+", " ", unquote(f"{parts.path} {parts.query} {text}")).casefold()
    name = re.sub(r"[\W_]+", " ", unquote(f"{url.rsplit('/', 1)[-1]} {text}")).casefold()
    if str(year) not in s or re.search(r"fikti|ohne (bundes)?zuschuss|hochlast|hlf|hlzf|konzession|"
                                       r"messstellen|schattenpreis|zuschuss zu den|transparenzpreis|abnahmef|stra(ß|ss)enbeleucht|zuhause|grundversorg|ersatzversorg|baukosten|vermieden|referenzpreis", name):
        return 0
    if re.search(r"\.(xlsx?|zip)$", parts.path.casefold()):
        return 0
    s = re.sub(r"\bpb\b", "preisblatt", s)
    if re.search(r"\bgas|gas\b|gasnetz|erdgas|wasser|fernw", name) and "strom" not in name:
        return 0
    points = 4 * bool(re.search(r"netz ?(zugangs)?entgelt|netznutzung|\bv?nne\b|\bnenu\b", s)) + 3 * ("preisbl" in s) + 2 * ("strom" in s)
    if "preisbl" in s and re.search(r"strom.{0,2}netz|netz(betreiber)?.{0,2}strom|netz.?(entgel[dt]|nutzung|zugang)", unquote(page).casefold()):
        points += 2  # "Preisblatt 2027" auf der Seite Stromnetz genügt
    if points < 4:
        return 0
    # Jahr der Veröffentlichung im Pfad (2026/12/...) zählt weniger als im Dateinamen.
    return points + 2 * (str(year) in name) - 2 * bool(re.search(r"vorl(ae|ä)ufig|\bvorl\b", name))


def relevance(link, text):
    """Führt der Menüpunkt zu den Stromnetzentgelten? 0 = nein, sonst je höher desto eher."""
    label = f"{unquote(urlsplit(link).path)} {text}".casefold()
    if re.search(r"\.(pdf|zip|xlsx?|docx?|jpe?g|png)$|/(news|aktuelles|karriere|stellen)", urlsplit(link).path.casefold()):
        return 0
    if re.search(r"\bgas|gasnetz|erdgas|wärmenetz|waermenetz|wasser", label) and not re.search("strom|stadtwerke", label):
        return 0
    for points, pattern in ((4, r"netz-?entgelt|netznutzung|preisbl"), (3, r"netzzugang|ver(ö|oe)ffentlichung|marktpartner"),
                            (2, r"strom-?(netz|versorgung)|netz(e|betrieb|gebiet)?[/_-]+strom"), (1, r"\bnetze?\b|stadtwerke\b(?!.*\.de)|/strom/?\s")):
        if re.search(pattern, label):
            return points
    return 0


def find_links(http, page, year, max_pages=12):
    """Von der offiziellen Seite aus höchstens drei Ebenen tief suchen, vielversprechende Menüpunkte zuerst."""
    host = urlsplit(page).netloc.removeprefix("www.")
    queue, seen, found = [(page, 0, 9)], {page}, {}
    for _ in range(max_pages):
        if not queue:
            break
        queue.sort(key=lambda q: -q[2])
        url, depth, _ = queue.pop(0)
        r = fetch(http, url, attempts=2)
        if r.state != "ok" or b"%PDF-" in r.body[:1024]:
            continue
        own = max(score(url, "", year), found.get(url, 0))
        for link, text in parse_links(r.body.decode("utf-8", "replace"), r.url or url):
            if urlsplit(link).scheme != "https":
                continue
            points = score(link, text, year, url)
            if "wpdmdl=" in link and urlsplit(link).path == urlsplit(url).path:  # Knopf auf der Seite des Preisblatts selbst
                points = max(points, own and own + 1)
            pdf = points and re.search(r"pdf|download", f"{link} {text}".casefold())
            if pdf:
                found[link] = max(points, found.get(link, 0))
            if (not pdf or "/download/" in link and ".pdf" not in link) and depth < 3 and link not in seen and urlsplit(link).netloc.removeprefix("www.") == host:
                if rank := relevance(link, text):
                    seen.add(link)
                    queue.append((link, depth + 1, rank + bool(points)))
        if found and max(found.values()) >= 6 and not any(q[2] >= 4 for q in queue):
            break
        time.sleep(0.5)
    return sorted(found, key=lambda u: -found[u])[:6]


def read_text(data, sha):
    from . import pages as pg
    return "\n".join(p.text for p in pg.read_pages(data.document(sha).read_bytes()))


def fictive(text, url):
    """Pflichtveröffentlichung mit Entgelten, wie sie ohne Bundeszuschuss wären. Sie gelten nicht."""
    name = re.sub(r"[\W_]+", " ", unquote(url.rstrip("/").rsplit("/", 1)[-1])).casefold()
    title = " ".join(text.casefold().split())[:250]
    return bool(re.search(r"fikti|hypothet|schatten|ohne (bundes|ünb|uenb)? ?zuschuss", name)
                or re.search(r"(fiktive|hypothetische|schatten)\w* ?(netz|preis|entgelt)", title))


def rejection(text, year, url=""):
    """Warum ist das PDF nicht das Netzentgelt-Preisblatt des Jahres? Leer = passt."""
    t = " ".join(text.casefold().split())
    if fictive(text, url):
        return "fiktive Netzentgelte ohne Bundeszuschuss"
    name = unquote(url.rsplit("/", 1)[-1]).casefold()
    if not t:  # Scan: nur der Link sagt etwas aus
        return "" if re.search(r"netz|nne", name) else "Scan ohne Netzbezug im Namen"
    if re.search(r"vertriebskosten|beschaffungskosten|beschaffung (und|,) vertrieb|vertragslaufzeit|stromgvv", t) and "jahresleistung" not in t:
        return "Stromtarif für Endkunden"
    if re.search(r"ausspeise|sockelbetrag|brennwert|erdgas|gasnetz", t) and "spannung" not in t:
        return "Preisblatt für Gas"
    if str(year) not in t and str(year) not in url.rsplit("/", 1)[-1]:
        return f"Jahr {year} fehlt im Text"
    # Schreibweisen schwanken ("Wirkarbeit", "Netz-Entgelt"); zwei von drei Merkmalen genügen, den Rest prüft die Auswertung.
    letters = re.sub(r"[^a-zäöüß]", "", t)
    signs = [re.search(p, letters) for p in (r"netz(ent|nutz|zug)", r"arbeit", r"(leistung|grund)s?preis")]
    if "kwh" in letters and sum(map(bool, signs)) >= 2:
        return ""
    # Tabellen als Bild oder mit unlesbarer Schrift: Es bleibt kaum Text, dann entscheidet der Link.
    if len(t) < 800 and str(year) in name and re.search(r"netz.?entgelt|nne|preisblatt.{0,3}strom", name) \
            and not re.search(r"umlage|messpreis|sonstige|individuell|information|bilanz|strukturdaten", f"{name} {t}"):
        return ""
    return "keine Netzentgelte im Text"


def parts_of(text):
    """Was deckt das Blatt ab? Manche Betreiber verteilen Kunden mit und ohne Leistungsmessung auf zwei PDFs."""
    t = " ".join(text.casefold().split())
    return {name for name, pattern in (("rlm", r"leistungspreis"), ("slp", r"grundpreis")) if re.search(pattern, t)}


def discover(data, year, search, limit, http=None, report=print):
    """Quellen für Betreiber ohne Dokument suchen. search: Provider mit Websuche. Nur geprüfte PDFs werden übernommen."""
    http = http or client()
    recent = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    have = {k[0] for k, r in data.acquisition().items() if k[1] == year
            and (r["state"] in (*GOOD, "blocked") or r.get("sha256") or r["checked_at"] > recent)}
    pages_by_operator = {s["operator_id"]: s["official_page"] for s in data.sources() if s["official_page"]}
    todo = [o for o in data.operators().values() if o["operator_id"] not in have]
    # Wer schon eine bekannte Seite hat, braucht meist keine KI-Suche.
    todo.sort(key=lambda o: o["operator_id"] not in pages_by_operator)

    def find(operator):
        oid, page = operator["operator_id"], pages_by_operator.get(operator["operator_id"], "")
        urls, hits = [(u, page) for u in find_links(http, page, year)] if page else [], []
        if not urls and search:
            try:
                hits = search.search(operator["name"], year).documents[:4]
            except QuotaExhausted:
                raise
            except ProviderError as exc:
                report(f"{'failed':<12}{oid}  {operator['name']}: {exc}")
                return
            for c in hits:
                urls.append((c.url, c.official_page))
                urls += [(u, c.official_page) for u in find_links(http, c.official_page, year)]
        state, blocked, covered = "not_found", None, set()
        for url, official in dict.fromkeys(urls):
            row = acquire_one(data, http, {"operator_id": oid, "year": year, "url": url}, {})
            if row["state"] == "blocked" and ".pdf" in url.casefold():
                blocked = blocked or (url, official, row)
            if row["state"] != "ok":
                continue
            text = read_text(data, row["sha256"])
            if reason := rejection(text, year, url):
                report(f"{'verworfen':<12}{oid}  {reason}: {url[:110]}")
            elif same_operator(operator["name"], "", text, url) \
                    and not (covered and parts_of(text) <= covered):
                data.add_source(oid, year, url, official, "search")
                data.record(**row)
                state = "ok"
                covered |= parts_of(text)
                if {"rlm", "slp"} <= covered:
                    break
        if state != "ok" and blocked:
            data.add_source(oid, year, blocked[0], blocked[1], "search")
            data.record(**blocked[2])
            state = "blocked"
        if state == "not_found":
            seen = next((c.official_page for c in hits if c.official_page.startswith("https://") and ".pdf" not in c.official_page.casefold()), "")
            if seen and not page:  # Seite merken: acquire schaut dort künftig ohne KI nach
                data.add_source(oid, year, seen, seen, "search")
            data.record(operator_id=oid, year=year, url="", state=state, detail="kein Preisblatt gefunden")
        report(f"{state:<12}{oid}  {operator['name']}")

    with ThreadPoolExecutor(6) as pool:
        for n, future in enumerate(as_completed([pool.submit(find, o) for o in todo[:limit]]), 1):
            report(f"--- Suche {n} von {len(todo[:limit])}")
            try:
                future.result()
            except QuotaExhausted:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except Exception as exc:  # ein Betreiber darf die Suche nicht beenden
                report(f"failed      {type(exc).__name__}: {exc}")
