import argparse
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import acquire as acq
from . import peak
from .data import REGISTER_URL, Data, now, read_csv, write_csv
from .extract import VERSION, extract, recheck
from .pages import read_pages
from .postcodes import FIELDS, assign, read_export
from .providers import OpenAI, ProviderError, QuotaExhausted, make_models
from .windows import add_windows


def pending(data, year, operator=None, force=False):
    """Beschaffte Dokumente ohne Extraktion mit dieser Version. known: Preise liegen vor, nur die Zeitfenster fehlen."""
    old = {} if force else {(r["operator_id"], r["document"]["sha256"]): r for r in data.tariffs(year) if r["extractor"] == VERSION}
    done = {k for k, r in old.items() if "windows" in r}
    jobs = {}
    for r in data.acquisition().values():
        k = (r["operator_id"], r.get("sha256"))
        if int(r["year"]) == year and r.get("sha256") and k not in done and (operator in (None, r["operator_id"])) \
                and data.document(r["sha256"]).exists():
            jobs[k] = r | {"known": old.get(k)}
    return sorted(jobs.values(), key=lambda j: j["known"] is None)


def run_extract(data, year, provider, escalation=None, operator=None, limit=None, minutes=None, force=False, workers=6):
    names = data.operators()
    jobs = pending(data, year, operator, force)[:limit]
    deadline = time.monotonic() + minutes * 60 if minutes else float("inf")
    stop, outcome = [], Counter()

    def work(job):
        if stop or time.monotonic() > deadline:
            return job, None
        name = names[job["operator_id"]]["name"]
        pdf = data.document(job["sha256"]).read_bytes()
        answers = data.cache / "answers" / job["sha256"]
        first, second = (m and m.for_document(answers) for m in (provider, escalation))
        if job["known"]:
            return job, add_windows(job["known"], pdf, first)
        record = {"operator_id": job["operator_id"], "operator": name, "year": year, "extractor": VERSION,
                     "extracted_at": now(), "document": {k: job[k] for k in ("url", "sha256", "pages", "fetched_at")},
                     **extract(pdf, name, year, first, second)}
        record = add_windows(record, pdf, first)
        usage = {}
        for models in (first, second):
            for model, spent in getattr(models, "usage", {}).items():
                usage[model] = dict(Counter(usage.get(model, {})) + spent)
        return job, record | {"usage": usage}

    with ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(work, job): job for job in jobs}
        for n, future in enumerate(as_completed(futures), 1):
            print(f"--- Auswertung {n} von {len(jobs)}", flush=True)
            name = names[futures[future]["operator_id"]]["name"]
            try:
                _, record = future.result()
            except QuotaExhausted as exc:
                stop.append(str(exc))
                outcome["quota"] += 1
                continue
            except Exception as exc:  # ein Dokument darf den Lauf nicht beenden
                outcome["failed"] += 1
                kind = "" if isinstance(exc, ProviderError) else f"{type(exc).__name__}: "
                print(f"failed          {name}: {kind}{exc}", flush=True)
                continue
            if record is None:
                outcome["postponed"] += 1
                continue
            record = recheck(record)  # der Name im Link des Betreibers zählt hier mit
            data.save_tariff(record)
            shutil.rmtree(data.cache / "answers" / record["document"]["sha256"], ignore_errors=True)
            outcome[record["status"]] += 1
            spent = "" if futures[future]["known"] else "".join(
                f" | {m}: {u.get('requests', 0)} Anfragen, Tokens {u.get('input', 0)} ein, {u.get('output', 0)} aus, {u.get('thinking', 0)} Denken"
                for m, u in record.get("usage", {}).items())
            print(f"{record['status']:<16}{name}: {len(record['prices'])} Preise, {record['values_on_pages']} Zahlen im PDF, "
                  f"{len(record['windows'])} Zeitfenster{spent}", flush=True)
            for i in record["issues"]:
                if i["severity"] == "error":
                    print(f"    S. {i['page'] or '-'}: {i['message']}", flush=True)
    if stop:
        print(f"Abbruch, Rest folgt im nächsten Lauf: {stop[0]}", flush=True)
    return outcome


def check_reference(data, year=None):
    """Ergebnisse mit den am Original abgelesenen Referenzpreisen vergleichen."""
    by_sha = {r["document"]["sha256"]: r for r in data.tariffs(year)}
    checked, wrong = 0, []
    for ref in read_csv(data.root / "reference" / "rlm_annual.csv"):
        # Nur mit genau dem Dokument vergleichen, aus dem der Referenzwert stammt.
        if ref["sha256"] not in by_sha:
            continue
        row = next((r for r in by_sha[ref["sha256"]]["core"] if r["voltage"] == ref["voltage"]), {})
        for field in ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500"):
            checked += 1
            if row.get(field) != float(ref[field]):
                wrong.append(f"{ref['name']} {ref['voltage']} {field}: {row.get(field)} statt {ref[field]}")
    return checked, wrong


def summary(data, year):
    operators, access = data.operators(), {}
    for r in data.acquisition().values():
        if int(r["year"]) == year:
            access.setdefault(r["operator_id"], set()).add("ok" if r.get("sha256") else r["state"])
    current = data.current(year)
    state = Counter(r["status"] for r in current)
    checked, wrong = check_reference(data, year)
    lines = [f"## GermanGrid {year}", "", "| Stand | Netzbetreiber |", "|---|---:|",
             f"| im Register | {len(operators)} |", f"| Preisblatt beschafft | {sum(bool(s & set(acq.GOOD)) for s in access.values())} |",
             f"| automatisch geprüft | {state['auto_checked']} |", f"| offene Auffälligkeiten | {state['review_required']} |",
             f"| Abruf gesperrt | {sum(s == {'blocked'} for s in access.values())} |",
             f"| Einzelpreise gesamt | {sum(len(r['prices']) for r in current)} |", ""]
    if checked:
        lines += [f"Referenzwerte: {checked - len(wrong)} von {checked} richtig.", *[f"- {w}" for w in wrong], ""]
    review = [r for r in current if r["status"] != "auto_checked"]
    if review:
        lines += ["### Zu prüfen", *[f"- {r['operator']}: " + "; ".join(i["message"] for i in r["issues"]
                  if i["severity"] == "error")[:300] for r in review[:60]], ""]
    blocked = [k for k, s in access.items() if s == {"blocked"}]
    if blocked:
        lines += ["### Gesperrt, PDF per import-pdf nachreichen",
                  *[f"- {k} {operators.get(k, {}).get('name', '')}" for k in blocked[:60]]]
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(prog="germangrid")
    p.add_argument("--root", default=".")
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name, text, *names):
        c = sub.add_parser(name, help=text)
        if "year" in names:
            c.add_argument("--year", type=int, required=True)
        if "operator" in names:
            c.add_argument("--operator")
        return c
    c = command("register", "Betreiberregister der BNetzA laden")
    c.add_argument("--xlsx")
    c = command("acquire", "bekannte Quellen abrufen (ohne KI)", "year", "operator")
    c.add_argument("--missing", action="store_true", help="nur Betreiber ohne Preise")
    c = command("discover", "fehlende Quellen suchen", "year")
    c.add_argument("--limit", type=int, default=25)
    c = command("extract", "beschaffte PDFs auswerten (ohne Downloads)", "year", "operator")
    c.add_argument("--provider", choices=["gemini", "openai"], default=os.getenv("GERMANGRID_PROVIDER", "gemini"))
    c.add_argument("--escalation", default=os.getenv("GERMANGRID_ESCALATION_MODEL", "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite"),
                   help="stärkere Modelle für auffällige Seiten, leer = aus")
    c.add_argument("--limit", type=int)
    c.add_argument("--max-minutes", type=float)
    c.add_argument("--force", action="store_true", help="auch bereits ausgewertete Dokumente")
    c = sub.add_parser("import-pdf", help="von Hand geladenes PDF übernehmen")
    c.add_argument("operator_id")
    c.add_argument("year", type=int)
    c.add_argument("file")
    c.add_argument("--url", required=True, help="offizielle Herkunft des PDF")
    c = sub.add_parser("add-source", help="Quelle eintragen")
    c.add_argument("operator_id")
    c.add_argument("year", type=int)
    c.add_argument("url", help="PDF-Link; oder die Seite des Betreibers, dann sucht acquire dort selbst")
    c.add_argument("--official-page", default="", help="Seite, auf der der Link steht")
    c.add_argument("--webpage", action="store_true", help="Die Preise stehen direkt auf der Seite, es gibt kein PDF")
    command("show", "Text des maßgeblichen Original-PDF zeigen, für Stichproben", "year", "operator")
    c = command("peak", "Hochlastzeitfenster (§ 19 StromNEV) in den Preisblättern suchen, ohne KI", "year")
    c.add_argument("--pages", nargs="+", help="stattdessen auf den Betreiberseiten suchen: Betriebsnummern oder alle")
    c.add_argument("--sources", action="store_true", help="die Dokumente aus data/hlf_quellen.csv ausgeben")
    c.add_argument("--images", nargs="+", default=[], help="Seiten dieser Betriebsnummern aus data/hlf_quellen.csv als Bild ausgeben")
    command("recheck", "gespeicherte Preise nach den aktuellen Regeln neu prüfen, ohne KI", "year")
    c = sub.add_parser("postcodes", help="PLZ den Netzbetreibern zuordnen, aus dem Gesamtdatenexport des Marktstammdatenregisters")
    c.add_argument("file", help="ZIP von https://www.marktstammdatenregister.de/MaStR/Datendownload")
    command("build", "CSV und SQLite aus den Daten erzeugen")
    c = command("status", "Stand als Markdown", "year")
    c.add_argument("--strict", action="store_true", help="Fehlercode bei falschen Referenzwerten")
    c = command("serve", "Lese-API starten")
    c.add_argument("--port", type=int, default=8000)
    a = p.parse_args(argv)
    data = Data(a.root)

    if a.cmd == "register":
        if a.xlsx:
            print(data.import_register(a.xlsx), "Betreiber")
        else:
            r = acq.fetch(acq.client(), REGISTER_URL)
            if r.state != "ok":
                sys.exit(f"Register nicht abrufbar: {r.detail}")
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "register.xlsx"
                path.write_bytes(r.body)
                print(data.import_register(path), "Betreiber")
    elif a.cmd == "acquire":
        rows = acq.acquire(data, a.year, a.operator, missing=a.missing)
        print(dict(Counter(r["state"] for r in rows)))
    elif a.cmd == "discover":
        search = OpenAI() if os.getenv("OPENAI_API_KEY") else None
        try:
            acq.discover(data, a.year, search, a.limit)
        except ProviderError as exc:
            print(f"Suche beendet: {exc}")
    elif a.cmd == "extract":
        names = os.getenv("GERMANGRID_GEMINI_MODEL") or "gemini-3.5-flash-lite,gemini-3.6-flash"
        provider = make_models(a.provider, names if a.provider == "gemini" else "")
        escalation = make_models("gemini", a.escalation) if a.escalation and a.provider == "gemini" else None
        outcome = run_extract(data, a.year, provider, escalation, a.operator, a.limit, a.max_minutes, a.force)
        print(dict(outcome))
        if outcome and not outcome["auto_checked"] + outcome["review_required"]:
            sys.exit("Kein Dokument konnte ausgewertet werden")
    elif a.cmd == "import-pdf":
        sha, pages = data.store_document(Path(a.file).read_bytes())
        data.add_source(a.operator_id, a.year, a.url)
        data.record(operator_id=a.operator_id, year=a.year, url=a.url, state="ok", http_status="", sha256=sha,
                    pages=pages, etag="", last_modified="", fetched_at=now(), detail="von Hand importiert")
        print("importiert", sha[:12])
    elif a.cmd == "add-source":
        print("eingetragen" if data.add_source(a.operator_id, a.year, a.url, a.official_page or ("" if ".pdf" in a.url.casefold() else a.url),
                                              "webpage" if a.webpage else "manual") else "schon vorhanden")
    elif a.cmd == "show":
        for r in data.current(a.year):
            if r["operator_id"] == a.operator:
                print(f"\n#### {a.operator} {r['operator']} {r['document']['url']}")
                for page in read_pages(data.document(r["document"]["sha256"]).read_bytes()):
                    for line in page.text.splitlines():
                        if line.strip():
                            print(f"ORIGINAL {a.operator} {page.number}| {' '.join(line.split())}")
    elif a.cmd == "peak":
        if a.sources or a.images:
            peak.show_sources(data, a.year, a.images, bool(a.images))
        elif a.pages:
            peak.crawl(data, a.year, a.pages if a.pages != ["alle"] else ())
        else:
            peak.scan(data, a.year)
    elif a.cmd == "recheck":
        changed = Counter()
        for old in list(data.tariffs(a.year)):
            new = recheck(old)
            new = data.review(new)
            if new != old:
                data.save_tariff(new)
                changed[f"{old['status']} -> {new['status']}"] += 1
        print(dict(changed))
    elif a.cmd == "postcodes":
        date = re.search(r"_(\d{4})(\d\d)(\d\d)_", Path(a.file).name)
        if not date:
            sys.exit("Der Dateiname muss das Datum des Exports enthalten, wie beim Original")
        rows = assign(*read_export(a.file), data.operators(), "-".join(date.groups()))
        write_csv(data.root / "plz.csv", FIELDS, rows)
        print(f"{len({r['plz'] for r in rows})} PLZ, {len({r['operator_id'] for r in rows})} Netzbetreiber")
    elif a.cmd == "build":
        print(data.build())
    elif a.cmd == "status":
        print(summary(data, a.year))
        if a.strict and check_reference(data, a.year)[1]:
            sys.exit(1)
    elif a.cmd == "serve":
        import uvicorn

        from .api import create_app
        uvicorn.run(create_app(data.build()), host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
