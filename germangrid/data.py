"""Datenbestand als Textdateien im Repository. SQLite und CSV-Exporte werden daraus erzeugt.

data/operators.csv      Betreiberregister (BNetzA)
data/sources.csv        bekannte Preisblatt-Quellen
data/acquisition.csv    letzter Beschaffungsstand je Quelle
data/reviewed.csv       von Hand mit dem Original verglichene Blätter, bei Bedarf mit berichtigtem Wert je Zelle
data/hlf.csv            Hochlastzeitfenster je Betreiber, Ebene und Jahreszeit (leer = kein Fenster)
data/abgaben.csv        bundesweite Umlagen
data/tariffs/JAHR/ID-SHA.json   geprüfte Extraktion eines Dokuments mit allen Preisen
data/netzentgelte-JAHR.csv      Kerntarife, eine Zeile je Betreiber, Gebiet und Spannungsebene
cache/documents/SHA.pdf         Original-PDFs, nicht im Repository
"""
import csv
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock, get_ident

import openpyxl
import pymupdf

from .core import FIELDS, VOLTAGES
from .model import check, load
from .validation import FROM_DOCUMENT, check_core
from .windows import as_text

REGISTER_URL = "https://www.netzentgelttransparenz.de/990270"
# Übertragungsnetzbetreiber stehen im Register, gehören aber nicht in eine Datenbank der Verteilnetze.
TRANSMISSION = {"10000260", "10000450", "10000502", "10000772"}  # TenneT, 50Hertz, TransnetBW, Amprion
OPERATORS = ["operator_id", "name", "network_no", "registry_year"]
SOURCES = ["operator_id", "year", "url", "official_page", "origin"]
ACQUISITION = ["operator_id", "year", "url", "state", "http_status", "sha256", "pages", "etag",
               "last_modified", "fetched_at", "checked_at", "detail"]
REVIEWED = ["operator_id", "sha256", "cell", "value", "note"]
CONFIRMED = " (mit dem Original verglichen)"
GROUPS = (("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500"), ("lp_monat", "ap_monat"), ("slp_grundpreis", "slp_arbeitspreis"),
          ("modul1_reduzierung",), ("modul2_arbeitspreis",), ("modul3_standard", "modul3_hoch", "modul3_niedrig"))
CORE = ["operator_id", "operator", "year", "area", "voltage", *FIELDS, "modul3_zeit_hoch", "modul3_zeit_niedrig", "publication_status", "valid_from",
        "quality", "source_url", "sha256", "fetched_at"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_atomic(path, write):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as f:
        write(f)
    os.replace(temp, path)


def write_csv(path, fields, rows):
    def write(f):
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    write_atomic(path, write)


def check_pdf(data):
    """-> Seitenzahl; ValueError, wenn es kein brauchbares PDF ist."""
    if b"%PDF-" not in data[:1024]:
        raise ValueError("Antwort ist kein PDF")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass or not len(doc):
                raise ValueError("PDF leer oder verschlüsselt")
            return len(doc)
    except pymupdf.FileDataError:
        raise ValueError("PDF beschädigt") from None


def annual(record):
    return {(c["area"], c["voltage"]): (c["lp_ab_2500"], c["ap_ab_2500"]) for c in record["core"] if c["lp_ab_2500"] is not None}


def merge(records, access=()):
    """Preise mit und ohne Leistungsmessung stehen manchmal in getrennten PDFs. Das zweite füllt nur leere Felder."""
    main = {**records[0], "prices": [p | {"sha256": records[0]["document"]["sha256"]} for p in records[0]["prices"]]}
    rivals = [r for r in records[1:] if r["info"]["publication_status"] == main["info"]["publication_status"]
              and annual(r) and annual(main) and any(annual(main).get(k, v) != v for k, v in annual(r).items())
              and access and access.get((r["operator_id"], r["year"], r["document"]["url"]), {}).get("state") in ("ok", "unchanged")]
    if rivals:  # zwei gültige Preisblätter mit verschiedenen Preisen: anderes Netzgebiet oder überholte Fassung
        main |= {"status": "review_required", "issues": main["issues"] + [{"severity": "error", "code": "rival_sheets", "page": None,
                 "message": f"Weiteres Preisblatt mit anderen Preisen: {rivals[0]['document']['url']}"}]}
        records = [r for r in records if r not in rivals]
    for other in records[1:]:
        core, filled, module3 = [dict(row) for row in main["core"]], False, False
        for row in other["core"]:
            own = next((c for c in core if (c["area"], c["voltage"]) == (row["area"], row["voltage"])), None)
            if own is None:
                own = {k: None if k in FIELDS else v for k, v in row.items()} | {"pages": []}
                core.append(own)
            # Zusammengehörige Werte nie mischen: eine Gruppe wird nur übernommen, wenn sie ganz fehlt.
            for group in GROUPS:
                if all(own[f] is None for f in group) and any(row[f] is not None for f in group):
                    own |= {f: row[f] for f in group}
                    filled = True
                    module3 |= "modul3_hoch" in group
        consistency = lambda rows: {(i.code, i.message.split(":")[0]) for i in check_core(rows) if i.severity == "error"
                                    and i.code in ("module1", "module2", "module3_high", "module3_low", "monthly_capacity")}
        if not filled or consistency(core) - consistency(main["core"]):
            continue  # passt rechnerisch nicht zusammen, z. B. ein anderes Netzgebiet
        confirmed = {i["message"].removesuffix(CONFIRMED) for r in (main, other) for i in r["issues"] if i["message"].endswith(CONFIRMED)}
        issues = [i for r in (main, other) for i in r["issues"] if i["code"] in FROM_DOCUMENT | {"rival_sheets"}
                  and not (r is other and i["code"] == "wrong_kind")] \
            + [i.model_dump() | ({"severity": "hint", "message": i.message + CONFIRMED} if i.message in confirmed else {}) for i in check_core(core)]
        order = {v: n for n, v in enumerate(VOLTAGES)}
        if other["info"]["publication_status"] == "preliminary":  # ein vorläufiger Teil macht das Ganze vorläufig
            main["info"] = main["info"] | {"publication_status": "preliminary"}
        main |= {"core": sorted(core, key=lambda r: (r["area"], order[r["voltage"]])), "issues": issues,
                 # Zeitfenster gehören zu den Preisen von Modul 3. Im anderen Blatt meint "HT/NT" oft Zweitarifzähler (Jena).
                 "windows": module3 and other.get("windows") or main.get("windows") or other.get("windows", []),
                 "prices": main["prices"] + [p | {"sha256": other["document"]["sha256"]} for p in other["prices"]],
                 "status": "review_required" if any(i["severity"] == "error" for i in issues) else "auto_checked"}
    return main


class Data:
    def __init__(self, root=".", cache=None):
        self.root = Path(root) / "data"
        self.cache = Path(cache or os.getenv("GERMANGRID_CACHE") or Path(root) / "cache")
        self.lock = RLock()

    def table(self, name):
        return read_csv(self.root / name)

    # --- Register und Quellen -------------------------------------------------
    def operators(self):
        return {r["operator_id"]: r for r in read_csv(self.root / "operators.csv")}

    def import_register(self, path):
        sheet = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = list(sheet.values)
        if len(rows) < 5 or rows[2][:3] != ("Unternehmen", "Betriebs-Nr.", "Netznr."):
            raise ValueError("Unbekanntes Registerformat")
        found = {str(r[1]): {"operator_id": str(r[1]), "name": " ".join(str(r[0]).split()),
                             "network_no": r[2], "registry_year": r[6]}
                 for r in rows[4:] if isinstance(r[1], int) and isinstance(r[6], int) and str(r[1]) not in TRANSMISSION}
        if not found:
            raise ValueError("Register enthält keine Betreiber")
        merged = self.operators() | found
        write_csv(self.root / "operators.csv", OPERATORS, sorted(merged.values(), key=lambda r: r["operator_id"]))
        return len(found)

    def sources(self, year=None, operator=None):
        return [r for r in read_csv(self.root / "sources.csv")
                if (year is None or int(r["year"]) == year) and (operator is None or r["operator_id"] == operator)]

    def add_source(self, operator_id, year, url, official_page="", origin="manual"):
        if operator_id not in self.operators():
            raise ValueError(f"Unbekannte Betriebsnummer {operator_id}")
        with self.lock:
            rows = self.sources()
            if any((r["operator_id"], int(r["year"]), r["url"]) == (operator_id, year, url) for r in rows):
                return False
            rows.append(dict(operator_id=operator_id, year=year, url=url, official_page=official_page, origin=origin))
            write_csv(self.root / "sources.csv", SOURCES, sorted(rows, key=lambda r: (r["operator_id"], str(r["year"]))))
            return True

    def drop_source(self, operator_id, year, url):
        """Falsch zugeordnete Quelle samt Ergebnis entfernen."""
        with self.lock:
            k = (operator_id, year, url)
            table = self.acquisition()
            row = table.pop(k, {})
            write_csv(self.root / "sources.csv", SOURCES,
                      [r for r in self.sources() if (r["operator_id"], int(r["year"]), r["url"]) != k])
            write_csv(self.root / "acquisition.csv", ACQUISITION, list(table.values()))
            if row.get("sha256"):
                self.tariff_path(operator_id, year, row["sha256"]).unlink(missing_ok=True)

    # --- Beschaffungsstand und Dokumente --------------------------------------
    def acquisition(self):
        return {(r["operator_id"], int(r["year"]), r["url"]): r for r in read_csv(self.root / "acquisition.csv")}

    def record(self, **row):
        with self.lock:
            table = self.acquisition()
            k = (row["operator_id"], int(row["year"]), row["url"])
            table[k] = table.get(k, {}) | {"checked_at": now()} | row
            if row["url"] and row.get("state") in ("ok", "unchanged"):
                table.pop((*k[:2], ""), None)  # früherer Fehlschlag ist erledigt
            write_csv(self.root / "acquisition.csv", ACQUISITION,
                      sorted(table.values(), key=lambda r: (r["operator_id"], str(r["year"]), r["url"])))

    def document(self, sha):
        return self.cache / "documents" / f"{sha}.pdf"

    def store_document(self, data):
        pages = check_pdf(data)
        sha = hashlib.sha256(data).hexdigest()
        path = self.document(sha)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            temp = path.with_suffix(f".{get_ident()}.tmp")
            temp.write_bytes(data)
            os.replace(temp, path)
        return sha, pages

    # --- Ergebnisse -----------------------------------------------------------
    def tariff_path(self, operator_id, year, sha):
        return self.root / "tariffs" / str(year) / f"{operator_id}-{sha[:12]}.json"

    def review(self, record):
        """Ergebnis des Vergleichs mit dem Original anwenden: Werte berichtigen, übrige Rechenproben nur noch als Hinweis.

        cell "NS.slp_grundpreis" setzt einen Wert (leer = steht nicht im Blatt), "windows.high" ein Zeitfenster
        wie "1,2,3,4 17:00-22:00", "windows.quartale" die Quartale der Zeitfenster ohne Angabe ("1,4"), eine leere Zelle bestätigt das Blatt, wie es ist.
        "operator" bestätigt zusätzlich, dass das Blatt trotz anderem Namen für den Betreiber gilt (note nennt den Grund).
        """
        rows = [r for r in read_csv(self.root / "reviewed.csv") if r["operator_id"] == record["operator_id"]
                and record["document"]["sha256"].startswith(r["sha256"])]
        if not rows:
            return record
        core, windows = [dict(r) for r in record["core"]], list(record.get("windows", []))
        page = next((r["pages"][0] for r in core if r["pages"]), 1)
        for r in rows:
            where, _, field = r["cell"].partition(".")
            if where == "windows" and field == "quartale":  # stehen getrennt von den Uhrzeiten und gelten für alle
                windows = [w | {"quarters": w["quarters"] or [int(q) for q in r["value"].split(",")]} for w in windows]
            elif where == "windows":
                quarters, times = r["value"].split()
                start, end = times.split("-")
                w = {"page": page, "level": field, "quarters": [int(q) for q in quarters.split(",")], "start": start, "end": end}
                windows += [w] if w not in windows else []
            elif where and where != "operator":
                row = next((c for c in core if c["voltage"] == where), None)
                if row is None:
                    row = {"area": "", "voltage": where, **dict.fromkeys(FIELDS), "pages": [page]}
                    core.append(row)
                row[field] = float(r["value"]) if r["value"] else None
        blocking = {"wrong_operator", "wrong_year", "wrong_kind"} - {"wrong_operator" for r in rows if r["cell"] == "operator"}
        core = [c for c in core if any(c[f] is not None for f in FIELDS)]
        core.sort(key=lambda c: (c["area"], VOLTAGES.index(c["voltage"])))
        issues = [i for i in record["issues"] if i["code"] in FROM_DOCUMENT] + [i.model_dump() for i in check_core(core)]
        issues = [i | {"severity": "hint", "message": i["message"].removesuffix(CONFIRMED) + CONFIRMED}
                  if i["severity"] == "error" and i["code"] not in blocking else i for i in issues]
        return record | {"core": core, "windows": windows, "issues": issues,
                         "status": "review_required" if any(i["severity"] == "error" for i in issues) else "auto_checked"}

    def save_tariff(self, record):
        record = self.review(record)
        path = self.tariff_path(record["operator_id"], record["year"], record["document"]["sha256"])
        write_atomic(path, lambda f: f.write(json.dumps(record, ensure_ascii=False, indent=1) + "\n"))
        return path

    def tariffs(self, year=None):
        folder = self.root / "tariffs" / (str(year) if year else "*")
        for path in sorted(folder.parent.glob(f"{folder.name}/*.json")):
            yield json.loads(path.read_text(encoding="utf-8"))

    def current(self, year=None, records=None):
        """Je Betreiber und Jahr das maßgebliche Dokument. Reihenfolge: Hauptpreisblatt vor
        Nebenblatt (nur § 14a, Messung), endgültig vor vorläufig, noch veröffentlicht
        vor entfernt, neuer vor älter, geprüft vor offen. Je Quelle zählt nur die jüngste Fassung."""
        newest = {}
        for r in self.tariffs(year) if records is None else records:
            k = (r["operator_id"], r["year"], r["document"]["url"])
            if k not in newest or r["document"]["fetched_at"] > newest[k]["document"]["fetched_at"]:
                newest[k] = r
        access, found = self.acquisition(), {}
        for k, r in newest.items():
            wrong = {i["code"] for i in r["issues"] if i["severity"] == "error"} & {"wrong_operator", "wrong_year", "wrong_kind"}
            # Ein eigenes Blatt nur für § 14a ist kein allgemeines Preisblatt, darf ein solches aber ergänzen.
            extra = wrong == {"wrong_kind"} and any(row["modul1_reduzierung"] or row["modul2_arbeitspreis"] for row in r["core"])
            if not r["core"] or wrong and not extra:
                continue
            rank = (not extra, any(row["lp_ab_2500"] is not None for row in r["core"]),
                    r["info"]["publication_status"] != "preliminary", access.get(k, {}).get("state") != "gone",
                    r["document"]["fetched_at"][:10], r["status"] == "auto_checked", r["document"]["url"])
            found.setdefault(k[:2], []).append((rank, r))
        return [merge([r for _, r in sorted(rows, key=lambda x: x[0], reverse=True)], access)
                for rows in found.values() if any(rank[0] for rank, _ in rows)]

    def core_rows(self, year=None):
        for r in self.current(year):
            hours = {f"modul3_zeit_{k}": as_text(r.get("windows", []), level) for k, level in (("hoch", "high"), ("niedrig", "low"))}
            for row in r["core"]:
                yield {**row, **(hours if row["voltage"] == "NS" else {}), "operator_id": r["operator_id"], "operator": r["operator"], "year": r["year"],
                       "publication_status": r["info"]["publication_status"], "valid_from": r["info"]["valid_from"],
                       "quality": r["status"], "source_url": r["document"]["url"],
                       "sha256": r["document"]["sha256"], "fetched_at": r["document"]["fetched_at"]}

    def missing(self, year):
        """Netzbetreiber ohne Preise für das Jahr, mit Grund und bekannter Seite."""
        have = {r["operator_id"] for r in self.current(year)}
        tried, pages = {}, {}
        for (oid, y, _), row in self.acquisition().items():
            if y == year:
                tried[oid] = "PDF vorhanden, aber nicht verwertbar" if row["state"] in ("ok", "unchanged") else row.get("detail") or row["state"]
        for s in self.sources(year):
            pages[s["operator_id"]] = s["official_page"] or s["url"]
        rows = [{"operator_id": oid, "operator": o["name"], "reason": tried.get(oid, "noch nicht gesucht"), "page": pages.get(oid, "")}
                for oid, o in self.operators().items() if oid not in have]
        return sorted(rows, key=lambda r: (r["reason"] == "noch nicht gesucht", r["reason"], r["operator"]))

    def build(self, database=None):
        """CSV-Exporte und SQLite vollständig aus den Dateien neu erzeugen."""
        core = list(self.core_rows())
        for year in sorted({r["year"] for r in core}):
            write_csv(self.root / f"netzentgelte-{year}.csv", CORE, [r for r in core if r["year"] == year])
            write_csv(self.root / f"fehlend-{year}.csv", ["operator_id", "operator", "reason", "page"], self.missing(year))
        path = Path(database or self.cache / "germangrid.sqlite")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.unlink(missing_ok=True)
        db = sqlite3.connect(temp)

        def table(name, fields, rows):
            db.execute(f"CREATE TABLE {name}({', '.join(f'[{f}]' for f in fields)})")
            db.executemany(f"INSERT INTO {name} VALUES({','.join('?' * len(fields))})",
                           [[r.get(f) for f in fields] for r in rows])
        years = {"year": int}
        table("operators", OPERATORS, self.operators().values())
        table("acquisition", ACQUISITION, [r | {k: f(r[k]) for k, f in years.items()} for r in self.acquisition().values()])
        table("core", CORE, core)
        price_fields = ["operator_id", "operator", "year", "sha256", "page", "category", "voltage", "element", "band",
                        "module", "tariff_level", "customer", "area", "net_gross", "scenario", "amount_std", "unit_std",
                        "converted", "value", "unit", "label", "conditions"]
        chosen = self.current()
        table("prices", price_fields, [p | {"operator_id": r["operator_id"], "operator": r["operator"],
              "year": r["year"]} for r in chosen for p in r["prices"]])
        table("windows", ["operator_id", "year", "sha256", "page", "level", "quarters", "start", "end"],
              [w | {"operator_id": r["operator_id"], "year": r["year"], "sha256": r["document"]["sha256"],
                    "quarters": ",".join(map(str, w["quarters"]))} for r in chosen for w in r.get("windows", [])])
        table("documents", ["operator_id", "year", "url", "sha256", "pages", "fetched_at", "status", "issues", "models"],
              [{**r["document"], "operator_id": r["operator_id"], "year": r["year"], "status": r["status"],
                "issues": json.dumps(r["issues"], ensure_ascii=False), "models": ", ".join(r["models"])} for r in self.tariffs()])
        db.executescript("CREATE INDEX core_i ON core(year, operator_id); CREATE INDEX prices_i ON prices(operator_id, year);")
        for note, n in sorted(load(self, db).items()):
            print(f"Datenmodell: {note} ({n})")
        for line in check(self, db)[:20]:
            print(f"Datenmodell weicht ab: {line}")
        db.commit()
        db.close()
        os.replace(temp, path)
        return path
