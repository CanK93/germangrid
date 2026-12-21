"""Dokumente beschaffen. Kennt keine KI: Ergebnis ist ein PDF im Cache und ein Status je Quelle.

Status: ok | unchanged | blocked (Seite lässt automatische Abrufe nicht zu) | gone | not_pdf | unavailable
Sperren werden respektiert und nicht umgangen. Solche PDFs kommen über `import-pdf` ins System
oder über einen `acquire`-Lauf von einem Anschluss, den der Betreiber zulässt.
"""
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from .data import now
from .providers import ProviderError, QuotaExhausted
from .validation import same_operator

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


def client():
    return httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": AGENT, "Accept-Language": "de"})


def fetch(http, url, etag="", last_modified="", attempts=3):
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
    return Response("unavailable", status, detail=f"{detail} nach {attempts} Versuchen")


def acquire_one(data, http, source, known):
    """Eine Quelle abrufen -> Zeile für acquisition.csv."""
    base = {"operator_id": source["operator_id"], "year": int(source["year"]), "url": source["url"]}
    have = known.get("sha256") and data.document(known["sha256"]).exists()
    r = fetch(http, source["url"], known.get("etag", "") if have else "", known.get("last_modified", "") if have else "")
    row = base | {"state": r.state, "http_status": r.status, "detail": r.detail}
    if r.state == "ok":
        try:
            sha, pages = data.store_document(r.body)
        except ValueError as exc:
            return row | {"state": "not_pdf", "detail": str(exc)}
        fetched = known.get("fetched_at") if known.get("sha256") == sha else None
        row |= {"sha256": sha, "pages": pages, "etag": r.etag, "last_modified": r.last_modified,
                "fetched_at": fetched or now()}
    return row


def acquire(data, year, operator=None, http=None, report=print):
    """Alle Quellen eines Jahres abrufen; tote Links über die offizielle Seite des Betreibers ersetzen."""
    http = http or client()
    known = data.acquisition()
    # Solange nur vorläufige Entgelte vorliegen, auch nach dem endgültigen Preisblatt schauen.
    preliminary = {r["document"]["url"] for r in data.current(year) if r["info"]["publication_status"] == "preliminary"}
    by_host = defaultdict(list)
    for s in data.sources(year, operator):
        by_host[urlsplit(s["url"]).netloc].append(s)

    def run(sources):  # je Server nacheinander, mit Pause
        for i, source in enumerate(sources):
            if i:
                time.sleep(1)
            k = (source["operator_id"], int(source["year"]), source["url"])
            row = acquire_one(data, http, source, known.get(k, {}))
            data.record(**row)
            report(f"{row['state']:<12}{source['operator_id']}  {source['url'][:110]} {row['detail']}")
            if source["official_page"] and (row["state"] in ("gone", "not_pdf") or source["url"] in preliminary):
                for url in find_links(http, source["official_page"], year):
                    if data.add_source(source["operator_id"], year, url, source["official_page"], "official_page"):
                        found = acquire_one(data, http, {**source, "url": url}, {})
                        data.record(**found)
                        report(f"{found['state']:<12}{source['operator_id']}  neu gefunden: {url[:100]}")
                        if found["state"] == "ok":
                            break

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(run, by_host.values()))
    return [r for r in data.acquisition().values() if int(r["year"]) == year
            and (operator is None or r["operator_id"] == operator)]


# --- Preisblatt auf der Betreiberseite finden ---------------------------------
class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.href, self.text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href, self.text = dict(attrs).get("href"), [dict(attrs).get("title") or ""]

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
    return [(urljoin(base, h).split("#")[0], t) for h, t in parser.links]


def score(url, text, year):
    """Wie wahrscheinlich ist der Link das allgemeine Strom-Preisblatt des Jahres? 0 = nein."""
    s = re.sub(r"[\W_]+", " ", unquote(f"{urlsplit(url).path} {text}")).casefold()
    name = re.sub(r"[\W_]+", " ", unquote(f"{url.rsplit('/', 1)[-1]} {text}")).casefold()
    if str(year) not in s or re.search(r"fikti|ohne (bundes)?zuschuss|hochlast|hlf|hlzf|xlsx?\b|konzession|"
                                       r"messstellen|baukosten|vermieden|referenzpreis", name):
        return 0
    if re.search(r"\bgas|gasnetz|erdgas|wasser|fernw", name) and "strom" not in name:
        return 0
    points = 4 * bool(re.search(r"netz ?entgelt|netznutzung|\bnne\b|\bnenu\b", s)) + 3 * ("preisbl" in s) + 2 * ("strom" in s)
    if points < 4:
        return 0
    # Jahr der Veröffentlichung im Pfad (2026/12/...) zählt weniger als im Dateinamen.
    return points + 2 * (str(year) in name) - 2 * bool(re.search(r"vorl(ae|ä)ufig|\bvorl\b", name))


def find_links(http, page, year, max_pages=8):
    """Von der offiziellen Seite aus höchstens zwei Ebenen tief nach passenden PDF-Links suchen."""
    host = urlsplit(page).netloc.removeprefix("www.")
    queue, seen, found = [(page, 0)], {page}, {}
    for _ in range(max_pages):
        if not queue:
            break
        url, depth = queue.pop(0)
        r = fetch(http, url, attempts=2)
        if r.state != "ok" or b"%PDF-" in r.body[:1024]:
            continue
        deeper = []
        for link, text in parse_links(r.body.decode("utf-8", "replace"), r.url or url):
            if urlsplit(link).scheme != "https":
                continue
            points = score(link, text, year)
            if points and (".pdf" in link.casefold() or "pdf" in text.casefold()):
                found[link] = max(points, found.get(link, 0))
            elif depth < 2 and link not in seen and urlsplit(link).netloc.removeprefix("www.") == host:
                label = f"{urlsplit(link).path} {text}".casefold()
                if re.search(r"netz-?entgelt|netznutzung|netzzugang|preisbl|veröffentlichung|veroeffentlichung", label) \
                        and not re.search(r"\bgas|gasnetz", label):
                    seen.add(link)
                    deeper.append((not re.search(r"entgelt|preisbl", label), link))
        queue += [(link, depth + 1) for _, link in sorted(deeper)]
        time.sleep(0.5)
    return sorted(found, key=lambda u: -found[u])[:3]


def looks_like_price_sheet(text, year):
    t = text.casefold()
    return str(year) in t and bool(re.search(r"netzentgelt|netznutzung", t)) and "arbeitspreis" in t and "kwh" in t


def discover(data, year, search, limit, http=None, report=print):
    """Quellen für Betreiber ohne Dokument suchen. search: Provider mit Websuche. Nur geprüfte PDFs werden übernommen."""
    from . import pages as pg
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
        urls = [(u, page) for u in find_links(http, page, year)] if page else []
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
        state, blocked = "not_found", None
        for url, official in dict.fromkeys(urls):
            row = acquire_one(data, http, {"operator_id": oid, "year": year, "url": url}, {})
            if row["state"] == "blocked" and ".pdf" in url.casefold():
                blocked = blocked or (url, official, row)
            if row["state"] != "ok":
                continue
            text = "\n".join(p.text for p in pg.read_pages(data.document(row["sha256"]).read_bytes()))
            if looks_like_price_sheet(text, year) and same_operator(operator["name"], "", text):
                data.add_source(oid, year, url, official, "search")
                data.record(**row)
                state = "ok"
                break
        if state != "ok" and blocked:
            data.add_source(oid, year, blocked[0], blocked[1], "search")
            data.record(**blocked[2])
            state = "blocked"
        if state == "not_found":
            data.record(operator_id=oid, year=year, url="", state=state, detail="kein Preisblatt gefunden")
        report(f"{state:<12}{oid}  {operator['name']}")

    with ThreadPoolExecutor(6) as pool:
        for future in [pool.submit(find, o) for o in todo[:limit]]:
            try:
                future.result()
            except QuotaExhausted:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except Exception as exc:  # ein Betreiber darf die Suche nicht beenden
                report(f"failed      {type(exc).__name__}: {exc}")
