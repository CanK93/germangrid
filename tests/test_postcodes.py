import tempfile
import unittest
import zipfile
from pathlib import Path

from germangrid.data import OPERATORS, Data, read_csv, write_csv
from germangrid.cli import main
from germangrid.postcodes import assign, read_export

OPERATOR_NAMES = {"SNB1": ("100", "Stadtnetz"), "SNB2": ("200", "Landnetz"), "SNB3": ("10999999", "Hafen"), "SNB4": ("", "Ohne Nummer")}


def xml(root, element, rows):
    body = "".join(f"<{element}>" + "".join(f"<{k}>{v}</{k}>" for k, v in r.items()) + f"</{element}>" for r in rows)
    return f"<?xml version='1.0' encoding='UTF-16'?><{root}>{body}</{root}>".encode("utf-16")


def unit(n, postcode="12345", status="35"):
    return {"LokationMaStRNummer": f"SEL{n}", "EinheitBetriebsstatus": status, "Postleitzahl": postcode, "Gemeinde": "Köln", "Gemeindeschluessel": "05315000"}


def connection(n, snb, changed="2024-01-01", voltage="354"):
    return {"LokationMaStRNummer": f"SEL{n}", "LetzteAenderung": changed, "Spannungsebene": voltage, "NetzbetreiberMaStRNummer": snb}


class ExportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "Gesamtdatenexport_20261223_26.2.zip"
        units = [unit(1), unit(2), unit(3), unit(4, status="38"), unit(5, postcode="1234"), unit(6), unit(7)]
        connections = [connection(1, "SNB1"), connection(2, "SNB1"), connection(3, "SNB2"), connection(3, "SNB1", "2025-01-01"),
                       connection(4, "SNB1"), connection(5, "SNB1"), connection(6, "SNB2", voltage="352")]
        actors = [{"MastrNummer": "SNB1", "Firmenname": "Stadt &amp; Land", "BundesnetzagenturBetriebsnummer": "100"},
                  {"MastrNummer": "ABR1", "Firmenname": "Privat"}]
        with zipfile.ZipFile(self.file, "w") as z:
            z.writestr("EinheitenSolar_1.xml", xml("EinheitenSolar", "EinheitSolar", units))
            z.writestr("Netzanschlusspunkte_1.xml", xml("Netzanschlusspunkte", "Netzanschlusspunkt", connections))
            z.writestr("Marktakteure_1.xml", xml("Marktakteure", "Marktakteur", actors))

    def test_counts_active_low_voltage_units_at_latest_connection(self):
        counts, operators = read_export(self.file, workers=1)
        self.assertEqual(counts, {("12345", "05315000", "Köln", "SNB1"): 3})
        self.assertEqual(operators, {"SNB1": ("100", "Stadt & Land")})

    def test_command_writes_file_with_date(self):
        data = Data(self.root)
        write_csv(data.root / "operators.csv", OPERATORS, [{"operator_id": "100", "name": "Stadtnetz"}])
        main(["--root", str(self.root), "postcodes", str(self.file)])
        self.assertEqual(read_csv(data.root / "plz.csv"), [{"plz": "12345", "ags": "05315000", "gemeinde": "Köln", "operator_id": "100",
                         "operator": "Stadtnetz", "anlagen": "3", "anteil": "1.0", "stand": "2026-12-23"}])


class AssignTest(unittest.TestCase):
    def rows(self, counts):
        return [(r["plz"], r["ags"], r["operator_id"], r["anlagen"]) for r in assign(counts, OPERATOR_NAMES, {})]

    def test_keeps_several_operators_but_no_outliers(self):
        self.assertEqual(self.rows({("12345", "a", "A", "SNB1"): 200, ("12345", "a", "A", "SNB2"): 40, ("12345", "a", "A", "SNB3"): 2,
                                    ("12345", "b", "B", "SNB2"): 1}), [("12345", "a", "100", 200), ("12345", "a", "200", 40)])

    def test_few_units_are_better_than_none(self):
        self.assertEqual(self.rows({("20095", "a", "A", "SNB1"): 1}), [("20095", "a", "100", 1)])

    def test_operator_without_own_number_keeps_register_number(self):
        self.assertEqual(self.rows({("1", "a", "A", "SNB3"): 5, ("1", "a", "A", "SNB4"): 4}), [("1", "a", "SNB3", 5), ("1", "a", "SNB4", 4)])


if __name__ == "__main__":
    unittest.main()
