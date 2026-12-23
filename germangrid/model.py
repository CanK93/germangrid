"""Datenmodell füllen: aus den Dateien in data/ die Tabellen von schema.sql erzeugen.

betreiber > netzgebiet > fassung > entgelt und zeitfenster. Die Kerntabelle (core) bleibt daneben bestehen,
check() vergleicht beide Zelle für Zelle.
"""
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from .core import FIELDS, locate, municipal
from .models import Price
from .windows import minutes

ARTEN = [  # art, Name, System, Bestandteil, Einheit, Spalte der Kerntabelle
    ("JLP_LP_U2500", "Leistungspreis unter 2.500 h", "RLM Jahr", "leistung", "EUR/kW/year", "lp_unter_2500"),
    ("JLP_AP_U2500", "Arbeitspreis unter 2.500 h", "RLM Jahr", "arbeit", "ct/kWh", "ap_unter_2500"),
    ("JLP_LP_AB2500", "Leistungspreis ab 2.500 h", "RLM Jahr", "leistung", "EUR/kW/year", "lp_ab_2500"),
    ("JLP_AP_AB2500", "Arbeitspreis ab 2.500 h", "RLM Jahr", "arbeit", "ct/kWh", "ap_ab_2500"),
    ("MLP_LP", "Monatsleistungspreis", "RLM Monat", "leistung", "EUR/kW/month", "lp_monat"),
    ("MLP_AP", "Arbeitspreis im Monatssystem", "RLM Monat", "arbeit", "ct/kWh", "ap_monat"),
    ("SLP_GP", "Grundpreis ohne Leistungsmessung", "SLP", "grundpreis", "EUR/year", "slp_grundpreis"),
    ("SLP_AP", "Arbeitspreis ohne Leistungsmessung", "SLP", "arbeit", "ct/kWh", "slp_arbeitspreis"),
    ("M1_RABATT", "Modul 1, pauschaler Rabatt", "§ 14a", "rabatt", "EUR/year", "modul1_reduzierung"),
    ("M2_AP", "Modul 2, gesenkter Arbeitspreis", "§ 14a", "arbeit", "ct/kWh", "modul2_arbeitspreis"),
    ("M3_ST", "Modul 3, Standardtarif", "§ 14a", "arbeit", "ct/kWh", "modul3_standard"),
    ("M3_HT", "Modul 3, Hochtarif", "§ 14a", "arbeit", "ct/kWh", "modul3_hoch"),
    ("M3_NT", "Modul 3, Niedertarif", "§ 14a", "arbeit", "ct/kWh", "modul3_niedrig"),
    ("SP_LP", "Leistungspreis Stromspeicher (§ 19 Abs. 4 StromNEV)", "Speicher", "leistung", "EUR/kW/year", None),
]
SPALTE = {a[5]: a[0] for a in ARTEN if a[5]}
EINHEIT = {a[0]: a[4] for a in ARTEN}
EBENEN = [  # Ebene, Name, Rang, Erheblichkeitsschwelle nach BK4-13-739
    ("EHS", "Höchstspannung", 1, .05), ("EHS_HS", "Umspannung Höchst-/Hochspannung", 2, .10),
    ("HS", "Hochspannung", 3, .10), ("HS_MS", "Umspannung Hoch-/Mittelspannung", 4, .20),
    ("MS", "Mittelspannung", 5, .20), ("MS_NS", "Umspannung Mittel-/Niederspannung", 6, .30),
    ("NS", "Niederspannung", 7, .30)]
GRUPPEN = [("standard", "Normalpreis"), ("kommunal", "Gemeinde mit Kommunalrabatt"), ("waermepumpe_alt", "Wärmepumpe vor 2024"),
           ("nachtspeicher_alt", "Speicherheizung vor 2024"), ("wallbox_alt", "Wallbox vor 2024")]
BESTAND = {"heat_pump": "waermepumpe_alt", "storage_heating": "nachtspeicher_alt", "ev": "wallbox_alt"}
STAND = {"preliminary": "vorlaeufig", "final": "endgueltig", "unknown": "unklar"}
SAISON = {"fruehling": (3, 4, 5), "sommer": (6, 7, 8), "herbst": (9, 10, 11), "winter": (12, 1, 2)}
HLF = ["operator_id", "area", "year", "voltage", "season", "windows", "days", "sha256", "file", "note"]
ABGABEN = ["abgabe", "gruppe", "gueltig_ab", "gueltig_bis", "wert", "einheit", "quelle"]


def month_bits(months):
    return sum(1 << (m - 1) for m in months)


def spans(start, end):
    """Zeitraum in Minuten; über Mitternacht zwei Teile."""
    a, b = minutes(start), minutes(end) or 1440
    return [(a, b)] if a < b else [(a, 1440), (0, b)]


def price(raw):
    return Price(**{k: v for k, v in raw.items() if k in Price.model_fields})


def sources_of(record, prices):
    """Beleg je Wert der Kerntabelle: (Spannung, Feld, Wert) -> (sha256, Seite, Wortlaut). Das Hauptblatt geht vor."""
    cells = {(c["voltage"], f, round(c[f], 2)) for c in record["core"] for f in FIELDS if c[f] is not None}
    main, found = record["document"]["sha256"], {}
    for sha, p in prices:
        cell = (*(locate(p) or (None, None)), round(abs(p.amount_std), 2))
        if cell in cells and (cell not in found or found[cell][0] != main == sha):
            found[cell] = (sha, p.page, p.label)
    return found


def special(prices):
    """Preise für Gemeinden, Altanlagen und Speicher: (Ebene, Art, Gruppe) -> {Wert: Beleg}."""
    found = defaultdict(dict)
    for sha, p in prices:
        if p.net_gross == "gross" or p.scenario != "applicable" or p.converted or p.area or p.amount_std < 0:
            continue
        base = {"base_price": "SLP_GP", "energy_price": "SLP_AP"}.get(p.element)
        band = {"below_2500": "U2500", "from_2500": "AB2500"}.get(p.band)
        group, kind, level = "standard", None, p.voltage
        if p.category == "storage" and p.element == "capacity_price":
            kind = "SP_LP"
        elif municipal(p) and p.category == "slp":
            group, kind, level = "kommunal", base, "NS"
        elif municipal(p) and p.category == "rlm_annual" and band and p.element in ("capacity_price", "energy_price"):
            group, kind = "kommunal", f"JLP_{'LP' if p.element == 'capacity_price' else 'AP'}_{band}"
        elif p.module == "legacy" and p.customer in BESTAND and p.voltage in ("NS", "none"):
            group, kind, level = BESTAND[p.customer], base, "NS"
        if kind and level != "none" and p.unit_std == EINHEIT[kind]:
            found[level, kind, group].setdefault(round(p.amount_std, 2), (sha, p.page, p.label))
    return found


class Loader:
    def __init__(self, data, db):
        self.data, self.db, self.notes, self.areas = data, db, Counter(), {}

    def add(self, table, **row):
        return self.db.execute(f"INSERT INTO {table}({', '.join(row)}) VALUES({', '.join('?' * len(row))})", list(row.values())).lastrowid

    def try_add(self, table, note, **row):
        """Eine Zeile, die gegen eine Regel des Modells verstößt, wird gezählt statt den Lauf zu beenden."""
        try:
            return self.add(table, **row)
        except sqlite3.IntegrityError as exc:
            self.notes[f"{note}: {exc}"] += 1

    def area(self, operator_id, name=""):
        if (operator_id, name) not in self.areas:
            self.areas[operator_id, name] = self.add("netzgebiet", betreiber_id=operator_id, name=name)
        return self.areas[operator_id, name]

    def document(self, sha, operator_id, url, fetched_at, pages=None):
        self.db.execute("INSERT OR IGNORE INTO dokument VALUES(?, ?, ?, ?)", (sha, url, fetched_at, pages))
        self.db.execute("INSERT OR IGNORE INTO dokument_betreiber VALUES(?, ?)", (sha, operator_id))

    def catalogue(self):
        for art, name, system, part, unit, _ in ARTEN:
            self.add("entgeltart", art=art, name=name, system=system, bestandteil=part, einheit=unit)
        for level, name, rank, threshold in EBENEN:
            self.add("spannungsebene", ebene=level, name=name, rang=rank, hlf_schwelle=threshold)
        for group, name in GRUPPEN:
            self.add("kundengruppe", gruppe=group, name=name)
        for row in self.data.table("abgaben.csv"):
            self.add("abgabe", **{k: row[k] for k in ABGABEN})

    def operators(self, records):
        plain = lambda s: re.sub(r"[^a-zäöüß]", "", s.lower())
        names = self.data.operators()
        for o in names.values():
            self.add("betreiber", betreiber_id=o["operator_id"], name=o["name"])
            self.area(o["operator_id"])
        for r in records:
            d = r["document"]
            self.document(d["sha256"], r["operator_id"], d["url"], d["fetched_at"], d["pages"])
            printed = " ".join(r["info"]["operator_name"].split())
            if printed and plain(printed) != plain(names[r["operator_id"]]["name"]):
                self.db.execute("INSERT OR IGNORE INTO betreiber_name VALUES(?, ?, 'preisblatt')", (r["operator_id"], printed))

    def version(self, r, prices, proofs):
        """Eine Fassung je Netzgebiet mit Preisen, Belegen und Zeitfenstern."""
        extras = special(prices)
        for area in sorted({c["area"] for c in r["core"]}):
            fid = self.add("fassung", netzgebiet_id=self.area(r["operator_id"], area), thema="entgelte", gueltig_ab=f"{r['year']}-01-01",
                           gueltig_bis=f"{r['year'] + 1}-01-01", stand=STAND[r["info"]["publication_status"]],
                           erfasst_am=r["document"]["fetched_at"], geprueft=int(r["status"] == "auto_checked"))
            used = {r["document"]["sha256"]}
            for c in r["core"]:
                for field, kind in SPALTE.items():
                    if c["area"] == area and c[field] is not None:
                        sha, page, label = proofs.get((c["voltage"], field, round(c[field], 2)), (None, None, None))
                        used |= {sha} - {None}
                        self.try_add("entgelt", f"Preis abgelehnt, {r['operator']}", fassung_id=fid, ebene=c["voltage"], art=kind,
                                     gruppe="standard", wert=c[field], dokument_id=sha, seite=page, wortlaut=label)
            for (level, kind, group), values in extras.items():
                if len(values) > 1:
                    self.notes["Sonderpreise mehrdeutig, nicht übernommen"] += 1
                    continue
                (value, (sha, page, label)), = values.items()
                used.add(sha)
                self.try_add("entgelt", f"Sonderpreis abgelehnt, {r['operator']}", fassung_id=fid, ebene=level, art=kind, gruppe=group,
                             wert=value, dokument_id=sha, seite=page, wortlaut=label)
            for sha in used:
                self.add("fassung_dokument", fassung_id=fid, dokument_id=sha)
            rows = set()  # dasselbe Fenster steht oft auf zwei Seiten
            for w in r.get("windows", []):
                if w["level"] != "standard":  # Standard ist immer die Restzeit
                    months = month_bits(m for q in w["quarters"] for m in range(3 * q - 2, 3 * q + 1)) or None
                    rows |= {("modul3_hoch" if w["level"] == "high" else "modul3_niedrig", months, a, b) for a, b in spans(w["start"], w["end"])}
            for purpose, months, a, b in sorted(rows, key=str):
                self.try_add("zeitfenster", f"Zeitfenster abgelehnt, {r['operator']}", fassung_id=fid, ebene="NS", zweck=purpose,
                             monate=months, von_min=a, bis_min=b, tage="alle")

    def tariffs(self, records):
        """Der maßgebliche Stand und daneben vollständige Fassungen mit anderem Status, etwa die vorläufige zur endgültigen."""
        size, sheets = {}, {}
        for status in (None, *STAND):
            for r in self.data.current(records=[r for r in records if status in (None, r["info"]["publication_status"])]):
                key = r["operator_id"], r["year"]
                prices = [(p["sha256"], price(p)) for p in r["prices"]]
                proofs = sources_of(r, prices)
                cells = sum(c[f] is not None for c in r["core"] for f in FIELDS)
                if status is None:
                    size[key] = cells
                    sheets[key] = {r["document"]["sha256"]} | {p[0] for p in proofs.values()}
                elif r["document"]["sha256"] in sheets.get(key, ()) or cells < size.get(key, 0) / 2:
                    continue  # steckt schon im maßgeblichen Stand oder ist nur ein Nebenblatt
                self.version(r, prices, proofs)

    def peak_windows(self):
        """Hochlastzeitfenster aus data/hlf.csv."""
        versions, documents, names = {}, set(), self.data.operators()
        links = {(r["operator_id"], r["sha256"]): r["url"] for r in self.data.table("hlf_quellen.csv")}
        for row in self.data.table("hlf.csv"):
            key = row["operator_id"], int(row["year"]), row.get("area") or ""
            if row["operator_id"] not in names:
                self.notes[f"HLF ohne bekannten Betreiber: {row['operator_id']}"] += 1
                continue
            if key not in versions:
                versions[key] = self.add("fassung", netzgebiet_id=self.area(row["operator_id"], key[2]), thema="hlf", gueltig_ab=f"{key[1]}-01-01",
                                         gueltig_bis=f"{key[1] + 1}-01-01", stand="endgueltig", erfasst_am="", geprueft=1)
            fid, times = versions[key], row["windows"].split()
            if (fid, row["sha256"]) not in documents:
                documents.add((fid, row["sha256"]))
                self.document(row["sha256"], row["operator_id"], links.get((row["operator_id"], row["sha256"])), "")
                self.add("fassung_dokument", fassung_id=fid, dokument_id=row["sha256"])
            self.add("hlf_abdeckung", fassung_id=fid, ebene=row["voltage"], saison=row["season"], hat_fenster=int(bool(times)))
            for a, b in (part for t in times for part in spans(*t.split("-"))):
                self.add("zeitfenster", fassung_id=fid, ebene=row["voltage"], zweck="hlf", monate=month_bits(SAISON[row["season"]]),
                         von_min=a, bis_min=b, tage=row["days"], dokument_id=row["sha256"])

    def postcodes(self):
        """PLZ und Gemeinden je Netz aus data/plz.csv."""
        names = self.data.operators()
        for row in self.data.table("plz.csv"):
            if row["operator_id"] not in names:  # meist Industrienetze ohne eigenes Preisblatt
                self.notes[f"PLZ ohne bekannten Betreiber: {row['operator_id']} {row['operator']}"] += 1
                continue
            self.try_add("netzgebiet_ort", "PLZ abgelehnt", netzgebiet_id=self.area(row["operator_id"]), plz=row["plz"], gemeinde_ags=row["ags"],
                         gemeinde=row["gemeinde"], anlagen=int(row["anlagen"]), anteil=float(row["anteil"]), quelle=f"MaStR {row['stand']}")


def load(data, db):
    """Tabellen anlegen und füllen. -> Counter mit allem, was nicht übernommen wurde."""
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
    loader, records = Loader(data, db), list(data.tariffs())
    loader.catalogue()
    loader.operators(records)
    loader.tariffs(records)
    loader.peak_windows()
    loader.postcodes()
    return loader.notes


def check(data, db):
    """Kerntabelle und Modell Zelle für Zelle vergleichen. -> Liste der Abweichungen"""
    new = {tuple(r[:5]): r[5] for r in db.execute(
        """SELECT betreiber_id, CAST(substr(gueltig_ab, 1, 4) AS INTEGER), n.name, ebene, art, wert FROM v_aktuell
           JOIN netzgebiet n USING (netzgebiet_id) JOIN entgelt USING (fassung_id)
           WHERE thema = 'entgelte' AND gruppe = 'standard' AND art <> 'SP_LP'""")}
    old = {(r["operator_id"], r["year"], r["area"], r["voltage"], SPALTE[f]): r[f] for r in data.core_rows() for f in FIELDS if r[f] is not None}
    return [f"{' '.join(map(str, k))}: Kerntabelle {old.get(k)}, Modell {new.get(k)}" for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)]
