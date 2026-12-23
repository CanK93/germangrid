import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from germangrid.core import FIELDS
from germangrid.data import OPERATORS, Data, write_csv
from germangrid.model import HLF, check, load
from germangrid.postcodes import FIELDS as POSTCODES

REPO = Path(__file__).resolve().parents[1]


def printed(value, unit, element, **more):
    return {"page": 2, "value": str(value), "unit": unit, "label": "Preis", "category": "slp", "voltage": "NS", "element": element, "band": "none",
            "module": "none", "net_gross": "net", "customer": "general", "amount": value, "amount_std": value, "unit_std": unit, "converted": False, **more}


def tariff(operator, sha, status, energy, windows=(), prices=(), **cells):
    core = {"area": "", "voltage": "NS", **dict.fromkeys(FIELDS), "lp_ab_2500": 100.0, "ap_ab_2500": 2.0, "slp_grundpreis": 80.0,
            "slp_arbeitspreis": energy, "pages": [2], **cells}
    return {"operator_id": operator, "operator": "Netz A", "year": 2027, "status": "auto_checked", "issues": [], "models": [], "core": [core],
            "document": {"url": f"https://a.example/{sha}.pdf", "sha256": sha, "pages": 3, "fetched_at": "2026-12-01T00:00:00+00:00"},
            "info": {"operator_name": "Netz A alt", "publication_status": status, "valid_from": "2027-01-01"}, "windows": list(windows),
            "prices": [printed(energy, "ct/kWh", "energy_price"), *prices]}


class ModelTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Data(folder.name)
        write_csv(self.data.root / "operators.csv", OPERATORS, [{"operator_id": "1", "name": "Netz A"}, {"operator_id": "2", "name": "Netz B"}])
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def load(self, *records):
        for r in records:
            self.data.save_tariff(r)
        notes = load(self.data, self.db)
        self.assertEqual(check(self.data, self.db), [])
        return notes

    def rows(self, sql):
        return self.db.execute(sql).fetchall()

    def test_final_wins_and_preliminary_stays(self):
        self.load(tariff("1", "a" * 64, "preliminary", 10.9), tariff("1", "b" * 64, "final", 10.34))
        self.assertEqual(self.rows("SELECT stand, wert FROM fassung JOIN entgelt USING (fassung_id) WHERE art = 'SLP_AP' ORDER BY stand"),
                         [("endgueltig", 10.34), ("vorlaeufig", 10.9)])
        self.assertEqual(self.rows("SELECT stand, arbeitspreis FROM v_haushalt"), [("endgueltig", 10.34)])

    def test_price_has_proof(self):
        self.load(tariff("1", "a" * 64, "final", 7.5))
        self.assertEqual(self.rows("SELECT dokument_id, seite, wortlaut FROM entgelt WHERE art = 'SLP_AP'"), [("a" * 64, 2, "Preis")])

    def test_municipal_price_is_its_own_group(self):
        cheap = printed(6.75, "ct/kWh", "energy_price", label="Arbeitspreis mit Kommunalrabatt")
        self.load(tariff("1", "a" * 64, "final", 7.5, prices=[cheap]))
        self.assertEqual(self.rows("SELECT gruppe, wert FROM entgelt WHERE art = 'SLP_AP' ORDER BY 1"), [("kommunal", 6.75), ("standard", 7.5)])

    def test_windows_split_at_midnight_without_duplicates(self):
        night = {"page": 1, "level": "low", "quarters": [1, 4], "start": "23:00", "end": "06:00"}
        unknown = {"page": 1, "level": "high", "quarters": [], "start": "17:00", "end": "20:00"}
        self.load(tariff("1", "a" * 64, "final", 7.5, windows=[night, night | {"page": 2}, unknown]))
        self.assertEqual(self.rows("SELECT zweck, monate, von_min, bis_min FROM zeitfenster ORDER BY zweck, von_min"),
                         [("modul3_hoch", None, 1020, 1200), ("modul3_niedrig", 0b111000000111, 0, 360), ("modul3_niedrig", 0b111000000111, 1380, 1440)])

    def test_bad_row_is_reported_not_fatal(self):
        odd = {"page": 1, "level": "high", "quarters": [1], "start": "17:07", "end": "20:00"}
        notes = self.load(tariff("1", "a" * 64, "final", 7.5, windows=[odd]))
        self.assertEqual(sum(n for k, n in notes.items() if k.startswith("Zeitfenster abgelehnt")), 1)

    def test_no_peak_window_differs_from_unknown(self):
        base = {"operator_id": "2", "year": 2027, "voltage": "MS", "days": "werktage", "sha256": "c" * 64, "file": "hlf.pdf"}
        write_csv(self.data.root / "hlf.csv", HLF, [base | {"season": "winter", "windows": "09:30-12:30 16:15-19:15"}, base | {"season": "sommer", "windows": ""}])
        self.load()
        self.assertEqual(self.rows("SELECT saison, hat_fenster FROM hlf_abdeckung ORDER BY 1"), [("sommer", 0), ("winter", 1)])
        self.assertEqual(self.rows("SELECT monate, von_min, bis_min, tage FROM zeitfenster ORDER BY von_min"),
                         [(0b100000000011, 570, 750, "werktage"), (0b100000000011, 975, 1155, "werktage")])

    def test_peak_windows_per_area_and_document(self):
        base = {"operator_id": "2", "year": 2027, "season": "winter", "days": "werktage", "file": "hlf.pdf"}
        write_csv(self.data.root / "hlf.csv", HLF, [base | {"area": a, "voltage": v, "windows": w, "sha256": s * 64} for a, v, w, s in
                                                   (("Nord", "MS", "08:00-09:00", "c"), ("Nord", "NS", "17:00-24:00", "d"), ("Süd", "MS", "10:00-11:00", "c"))])
        write_csv(self.data.root / "hlf_quellen.csv", ["operator_id", "year", "url", "sha256"], [{"operator_id": "2", "year": 2027, "url": "https://x/hlf.pdf", "sha256": "c" * 64}])
        self.load()
        self.assertEqual(self.rows("SELECT g.name, z.ebene, z.von_min, z.bis_min, d.url FROM zeitfenster z JOIN fassung f USING (fassung_id) JOIN netzgebiet g USING (netzgebiet_id) "
                                   "JOIN dokument d USING (dokument_id) ORDER BY 1, 2"),
                         [("Nord", "MS", 480, 540, "https://x/hlf.pdf"), ("Nord", "NS", 1020, 1440, None), ("Süd", "MS", 600, 660, "https://x/hlf.pdf")])

    def test_postcode_with_two_networks_and_unknown_operator(self):
        row = {"plz": "12345", "ags": "05315000", "gemeinde": "Köln", "anlagen": 9, "anteil": 0.5, "stand": "2026-12-23"}
        write_csv(self.data.root / "plz.csv", POSTCODES, [row | {"operator_id": o, "operator": f"Netz {o}"} for o in ("1", "2", "9")])
        notes = self.load()
        self.assertEqual(self.rows("SELECT betreiber_id, plz, gemeinde, quelle FROM netzgebiet_ort JOIN netzgebiet USING (netzgebiet_id) ORDER BY 1"),
                         [("1", "12345", "Köln", "MaStR 2026-12-23"), ("2", "12345", "Köln", "MaStR 2026-12-23")])
        self.assertEqual(notes["PLZ ohne bekannten Betreiber: 9 Netz 9"], 1)


class RepositoryTest(unittest.TestCase):
    def test_model_matches_core_table(self):
        """Mit den echten Daten: Jeder Wert der Kerntabelle steht genauso im Modell, nichts wird abgelehnt."""
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            data = Data(REPO, cache=folder)
            db = sqlite3.connect(":memory:")
            notes = load(data, db)
            self.assertEqual(check(data, db), [])
            self.assertEqual([k for k in notes if "abgelehnt" in k or "HLF" in k], [])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            db.close()


if __name__ == "__main__":
    unittest.main()
