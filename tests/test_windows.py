import unittest

import pymupdf

from germangrid.models import ChunkResult, TimeWindow, WindowResult
from germangrid.providers import all_required
from germangrid.windows import add_windows, as_text, read_windows, times
from tests.fakes import FakeModel

PRICES = [{"module": "module3", "tariff_level": level} for level in ("high", "standard", "low")]


def sheet(*lines):
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((50, 60 + 16 * i), line)
    return doc.tobytes()


def model(*windows):
    fake = FakeModel([])
    fake.windows = [TimeWindow(page=1, level=l, quarters=q, start=s, end=e) for l, q, s, e in windows]
    return fake


class WindowsTest(unittest.TestCase):
    def test_printed_times(self):
        for text, found in (("17:00 - 21:00", {"17:00", "21:00"}), ("von 17.00 bis 20.00", {"17:00", "20:00"}),
                            ("11.30 – 13:30, 17:00 – 19:00", {"11:30", "13:30", "17:00", "19:00"}),
                            ("täglich 15 bis 20 Uhr", {"15:00", "20:00"}), ("22 bis 0 Uhr", {"22:00", "00:00"}),
                            ("00:00-24:00", {"00:00"}), ("8.30-12.30 Uhr", {"08:30", "12:30"}),
                            # Preise und Datumsangaben sind keine Uhrzeiten.
                            ("gültig 01.01.2027, 10,28 ct/kWh, 1.250,00 Euro, vom 01.01. bis 31.03.", set())):
            self.assertEqual(times(text), found, text)

    PDF = sheet("Modul 3 zeitvariables Netzentgelt", "Hochlasttarif 17:00 - 22:00 Quartal 1 und 4", "Niedriglasttarif 00:00 - 06:00")

    def test_windows_are_checked_against_the_page(self):
        windows, issues = read_windows(self.PDF, PRICES, "X", 2027, model(
            ("high", [1, 4], "17:00", "22:00"), ("low", [4, 1], "0:00", "06:00"), ("low", [1, 4], "01:00", "05:00")))
        self.assertEqual([i.code for i in issues], ["windows_ungrounded"])
        self.assertEqual(as_text(windows, "high"), "Q1+Q4 17:00-22:00")
        self.assertEqual(as_text(windows, "low"), "Q1+Q4 00:00-06:00")

    def test_night_window_split_at_midnight(self):
        """EWE NETZ 2027: gedruckt ist 23:00 bis 05:00 Uhr, das Modell lieferte 00:00-05:00 und 23:00-24:00."""
        pdf = sheet("Modul 3 Hochlasttarifstufe 16:30 Uhr bis 20:30 Uhr", "Niedriglasttarifstufe 23:00 Uhr bis 05:00 Uhr")
        for low in ([("low", [], "00:00", "05:00"), ("low", [], "23:00", "24:00")], [("low", [], "23:00", "05:00")]):
            windows, issues = read_windows(pdf, PRICES, "X", 2027, model(("high", [], "16:30", "20:30"), *low))
            self.assertEqual((as_text(windows, "low"), [i.code for i in issues]), ("23:00-05:00", ["windows_quarters"]))

    def test_missing_and_overlapping_windows_need_review(self):
        record = {"operator": "X", "year": 2027, "prices": PRICES, "status": "auto_checked", "issues": []}
        missing = add_windows(record, self.PDF, model(("high", [1], "17:00", "22:00")))
        self.assertEqual((missing["status"], [i["code"] for i in missing["issues"]]), ("review_required", ["windows_missing"]))
        fixed = add_windows(missing, self.PDF, model(("high", [1], "17:00", "22:00"), ("low", [1], "00:00", "06:00")))
        self.assertEqual((fixed["status"], fixed["issues"]), ("auto_checked", []))
        clash = add_windows(record, self.PDF, model(("high", [1], "17:00", "06:00"), ("low", [1], "00:00", "06:00")))
        self.assertIn("windows_overlap", [i["code"] for i in clash["issues"]])

    def test_no_request_without_printed_times(self):
        windows, issues = read_windows(sheet("Modul 3 Hochlasttarif 5,52 ct/kWh"), PRICES, "X", 2027, None)
        self.assertEqual((windows, [i.code for i in issues]), ([], ["windows_not_printed"]))

    def test_openai_schema_has_no_optional_fields(self):
        row = all_required(ChunkResult.model_json_schema())["$defs"]["Row"]
        self.assertEqual(set(row["required"]), set(row["properties"]))
        self.assertFalse(any("default" in p for p in row["properties"].values()))
        self.assertNotIn("conditions", ChunkResult.model_json_schema()["$defs"]["Row"]["required"])


if __name__ == "__main__":
    unittest.main()
