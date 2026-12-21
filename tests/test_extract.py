import unittest
from pathlib import Path

from germangrid.data import read_csv
from germangrid.extract import extract
from germangrid.pages import PRICE, key
from germangrid.providers import Unavailable
from germangrid.units import parse_number, standard_unit
from tests.fakes import ANNUAL, FakeModel, ewe_rows, make_pdf, row

NAME = "EWE NETZ GmbH"


def errors(result):
    return {i["code"] for i in result["issues"] if i["severity"] == "error"}


class ExtractTest(unittest.TestCase):
    def setUp(self):
        self.rows = ewe_rows()
        self.pdf = make_pdf(self.rows, 12)

    def run_with(self, model, escalation=None):
        return extract(self.pdf, NAME, 2027, model, escalation)

    def assertCore(self, result):
        core = {r["voltage"]: r for r in result["core"]}
        for voltage, printed in ANNUAL.items():
            got = [core[voltage][f] for f in ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500")]
            self.assertEqual(got, [parse_number(v) for v in printed])
        self.assertEqual((core["NS"]["slp_arbeitspreis"], core["NS"]["modul1_reduzierung"], core["NS"]["modul2_arbeitspreis"]),
                         (3.48, 93.33, 1.39))

    def test_complete_document(self):
        result = self.run_with(FakeModel(self.rows))
        self.assertEqual(result["status"], "auto_checked", result["issues"])
        self.assertEqual(len(result["prices"]), len(self.rows))
        self.assertCore(result)

    def test_pilot_failure_only_daily_price_page(self):
        """Der Pilotfehler bei EWE NETZ: nur die Tagespreise von Seite 11 kamen zurück."""
        result = self.run_with(FakeModel(self.rows, lambda rows, call: [r for r in rows if r.page == 11]))
        self.assertEqual(result["status"], "review_required")
        self.assertIn("missing_values", errors(result))
        # Selbst dann stimmen die Jahrespreise, weil Tagespreise umgerechnet werden.
        ms = next(r for r in result["core"] if r["voltage"] == "MS")
        self.assertAlmostEqual(ms["lp_ab_2500"], 69.87, places=3)

    def test_missing_values_are_requested_again(self):
        model = FakeModel(self.rows, lambda rows, call: rows[::2] if call == 1 else rows)
        result = self.run_with(model)
        self.assertIn("fehlten", model.prompts[1])
        self.assertEqual(result["status"], "auto_checked", result["issues"])
        self.assertCore(result)

    def test_swapped_columns_are_caught_and_escalated(self):
        def swap(rows, call):
            for r in rows:
                if r.page == 4 and r.voltage == "MS" and r.element == "energy_price":
                    r.band = "below_2500" if r.band == "from_2500" else "from_2500"
            return rows
        # Mit PRICAT-Seite fällt der Widerspruch zwischen beiden Tabellen auf, ohne sie die Rechenregel bei 2.500 h.
        self.assertIn("ambiguous", errors(self.run_with(FakeModel(self.rows, swap))))
        single = [r for r in self.rows if r.page != 11]
        self.assertIn("transition_2500", errors(extract(make_pdf(single, 10), NAME, 2027, FakeModel(single, swap))))
        strong = FakeModel(self.rows, model="strong")
        result = self.run_with(FakeModel(self.rows, swap), strong)
        self.assertEqual(result["status"], "auto_checked", result["issues"])
        self.assertEqual(result["models"], ["fake", "strong"])
        self.assertLess(len(strong.prompts), 3)  # nur auffällige Seiten
        self.assertCore(result)

    def test_invented_value_is_dropped(self):
        def invent(rows, call):
            return rows + [row(4, "99,99", "Ct/kWh", "erfunden")] if call == 1 else rows
        result = self.run_with(FakeModel(self.rows, invent))
        self.assertIn("ungrounded", errors(result))
        self.assertNotIn(99.99, [p["amount"] for p in result["prices"]])

    def test_wrong_page_is_corrected(self):
        def shift(rows, call):
            for r in rows:
                if r.value == "11,59":
                    r.page = 5
            return rows
        result = self.run_with(FakeModel(self.rows, shift))
        self.assertEqual([p["page"] for p in result["prices"] if p["value"] == "11,59"], [4])

    def test_long_answers_are_split(self):
        result = self.run_with(FakeModel(self.rows, max_rows=9))
        self.assertEqual(result["status"], "auto_checked", result["issues"])
        self.assertEqual(len(result["prices"]), len(self.rows))

    def test_wrong_year_operator_and_formula(self):
        self.assertIn("wrong_year", errors(self.run_with(FakeModel(self.rows, year=2026))))
        wrong = extract(self.pdf, "Stadtwerke Musterstadt GmbH", 2027, FakeModel(self.rows))
        self.assertIn("wrong_operator", errors(wrong))

        def module(rows, call):
            for r in rows:
                if r.value == "5,52":
                    r.module, r.tariff_level = "module2", "none"
                elif r.value == "1,39":
                    r.module, r.tariff_level = "module3", "high"
            return rows
        self.assertLessEqual({"module2", "module3_high"}, errors(self.run_with(FakeModel(self.rows, module))))

    def test_numbers_that_are_no_prices_need_a_reason(self):
        pdf = make_pdf(self.rows + [row(9, "0,90", "", "Leistungsfaktor cos phi")], 12)
        model = FakeModel(self.rows)
        self.assertIn("missing_values", errors(extract(pdf, NAME, 2027, model)))
        model.other = [{"page": 9, "value": "0,90", "reason": "Leistungsfaktor"}]
        result = extract(pdf, NAME, 2027, model)
        self.assertEqual(result["status"], "auto_checked", result["issues"])
        self.assertEqual(result["not_prices"][0]["value"], "0,90")

    def test_escalation_outage_keeps_first_result(self):
        class Down(FakeModel):
            def generate(self, *args):
                raise Unavailable("503")
        result = self.run_with(FakeModel(self.rows, lambda rows, call: [r for r in rows if r.page != 9 and r.value != "11,59"]),
                               Down(self.rows))
        self.assertEqual(result["status"], "review_required")
        self.assertIn("not_escalated", {i["code"] for i in result["issues"]})

    def test_short_prices_with_unit_are_counted(self):
        self.assertEqual([key(m.group()) for m in PRICE.finditer(
            "0,4 kV 1,1 ct/kvarh cos phi 0,9 16,52 €/kW 2,00 % 0,40 kV -0,25569863 1.051,37")],
            ["1,1", "16,52", "0,25569863", "1051,37"])

    def test_scan_needs_review(self):
        blank = make_pdf([], 2, heading="Netzentgelte 2027 EWE NETZ")
        truth = [r.model_copy(update={"page": 1}) for r in self.rows if r.page == 4]
        result = extract(blank, NAME, 2027, FakeModel(truth))
        self.assertIn("no_text", errors(result))

    def test_concession_lists_and_individual_prices_are_skipped(self):
        extra = [row(13, "1,32", "ct/kWh", f"Gemeinde {i}") for i in range(30)]
        extra += [row(14, f"{9000 + i},40", "€", f"ML 503097{i:05d}") for i in range(30)]
        result = extract(make_pdf(self.rows + extra, 14), NAME, 2027, FakeModel(self.rows + extra))
        self.assertEqual([s["page"] for s in result["skipped_pages"]], [13, 14])
        self.assertEqual(result["status"], "auto_checked", result["issues"])


class RuleTest(unittest.TestCase):
    def test_every_reference_row_satisfies_the_2500_hour_rule(self):
        rows = read_csv(Path(__file__).parents[1] / "data/reference/rlm_annual.csv")
        self.assertGreater(len(rows), 40)
        for r in rows:
            a, b, c, d = (float(r[f]) for f in ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500"))
            self.assertLess(abs(a + 25 * b - c - 25 * d), 0.35, r)

    def test_numbers(self):
        for text, value in {"16,52": 16.52, "1.051,37": 1051.37, "− 93,33": -93.33, "4.075": 4075, "18": 18,
                            "0,02816438": 0.02816438, "16.52": 16.52, "93,33-": -93.33}.items():
            self.assertEqual(parse_number(text), value, text)
        self.assertRaises(ValueError, parse_number, "--")

    def test_units(self):
        cases = {("Euro/kW", "rlm_annual"): "EUR/kW/year", ("€/kW", "rlm_monthly"): "EUR/kW/month",
                 ("€/kWa", "rlm_annual"): "EUR/kW/year", ("€/(kW·a)", "rlm_annual"): "EUR/kW/year",
                 ("EUR/kW/Jahr", "rlm_annual"): "EUR/kW/year", ("€/kW u.M.", "rlm_monthly"): "EUR/kW/month",
                 ("Euro/kW und Monat", "rlm_monthly"): "EUR/kW/month", ("€/kW*Tag", "rlm_monthly"): "EUR/kW/day",
                 ("Cent/kWh", "slp"): "ct/kWh", ("Ct/kvarh", "reactive_power"): "ct/kvarh", ("€/a", "slp"): "EUR/year",
                 ("€/Tag", "slp"): "EUR/year", ("€", "other"): "EUR", ("%", "other"): "%"}
        for (unit, category), expected in cases.items():
            self.assertEqual(standard_unit(unit, category, 365)[0], expected, unit)
        self.assertEqual(standard_unit("€/kWh", "slp", 365), ("ct/kWh", 100.0, False))
        self.assertIsNone(standard_unit("kWh", "slp", 365))


if __name__ == "__main__":
    unittest.main()
