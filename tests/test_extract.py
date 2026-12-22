import unittest
from pathlib import Path

import pymupdf

from germangrid.data import read_csv
from germangrid.core import build_core, locate, module1_fits
from germangrid.extract import extract, to_price, voltage_from_label
from germangrid.pages import PRICE, key, skip_reason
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
        self.assertIn("ungrounded", {i["code"] for i in result["issues"]})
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
                    r.module, r.tariff_level, r.label = "module2", "none", "Arbeitspreis"  # mit "Modul 3" im Text korrigiert es der Code
                elif r.value == "1,39":
                    r.module, r.tariff_level, r.label = "module3", "high", "Arbeitspreis"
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

    def test_misread_voltage_level_is_corrected_from_label(self):
        """Netze BW, SW Gronau, SW Wolfenbüttel: Umspannung der falschen Ebene zugeordnet."""
        def confuse(rows, call):
            for r in rows:
                if r.voltage == "HS_MS" and r.category.startswith("rlm"):
                    r.voltage, r.label = "EHS_HS", "Umspannung Hoch-/Mittelspannung"
            return rows
        self.assertCore(self.run_with(FakeModel(self.rows, confuse)))
        for label, level in {"Umspannung Mittel- / Niederspannung": "MS_NS", "Umspannung HSP/MSP": "HS_MS", "110/20 kV": "HS_MS",
                             "Höchst-/Hochspannung": "EHS_HS", "Umspannung HöS/HS": "EHS_HS", "Umspannung Hoch- / Mittelspannung": "HS_MS",
                             "Mittelspannungsnetz": "none", "Umspannung": "none", "20/0,4 kV": "MS_NS"}.items():
            self.assertEqual(voltage_from_label(label, "none"), level, label)

        def unlabeled(rows, call):
            for r in confuse(rows, call):
                r.label = "Umspannung"
            return rows
        self.assertIn("level_mismatch", errors(self.run_with(FakeModel(self.rows, unlabeled))))

    def test_value_on_two_pages_goes_where_it_is_missing(self):
        def one_page(rows, call):  # 69,87 steht auf Seite 4 und 5, das Modell nennt beide Male Seite 4
            for r in rows:
                if r.page == 5:
                    r.page = 4
            return rows
        result = self.run_with(FakeModel(self.rows, one_page))
        self.assertEqual({p["page"] for p in result["prices"] if p["value"] == "69,87"}, {4, 5})

    def test_module1_parts_and_new_base(self):
        parts = [row(8, v, "Euro/a", "Modul 1 Bestandteil", "section14a", "NS", "lump_sum", module="module1") for v in ("42,02", "26,10", "0,00")]
        rows = self.rows + parts
        self.assertCore(extract(make_pdf(rows, 12), NAME, 2027, FakeModel(rows)))
        self.assertTrue(module1_fits(141.71, 7.69) and module1_fits(136.31, 6.97))  # Schorndorf, Fellbach: Basis 100 EUR
        self.assertFalse(module1_fits(127.76, 7.69))

    def test_municipal_discount_and_reference_price(self):
        """EG Röthenbach: Gemeinderabatt nach § 3 KAV und der volle Arbeitspreis neben Modul 2."""
        rows = self.rows + [row(8, "3,13", "Ct/kWh", "Abnahmestellen der Gemeinde gem. §3 KAV", "slp", "NS", "energy_price", customer="general"),
                            row(8, "3,48", "Ct/kWh", "Modul 2 Referenz", "section14a", "NS", "energy_price", module="module2")]
        self.assertCore(extract(make_pdf(rows, 12), NAME, 2027, FakeModel(rows)))

    def test_excuse_text_fragment_only_if_invisible(self):
        truth = [r for r in self.rows if r.value != "5,52"]
        model = FakeModel(truth)
        model.other = [{"page": 8, "value": "5,52", "reason": "Zufälliges Textfragment im OCR"}]
        self.assertIn("missing_values", errors(self.run_with(model)))
        with pymupdf.open(stream=make_pdf(truth, 12), filetype="pdf") as doc:
            doc[7].insert_text((330, 600), "5,52", color=(1, 1, 1))
            pdf = doc.tobytes()
        self.assertEqual(errors(extract(pdf, NAME, 2027, model)), set())

    def test_article_numbers_do_not_hide_a_price_page(self):
        """SWM und Bliestal: elfstellige Nummern neben echten Preisen."""
        prices = "\n".join(f"99900010{i:03d} Leistungspreis 20,{i:02d} EUR/kW/Monat" for i in range(10, 30))
        self.assertEqual(skip_reason(prices, ["20,54"] * 20), "")
        self.assertTrue(skip_reason(prices.replace("Leistungspreis", "").replace("/kW/Monat", ""), ["20,54"] * 20))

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
            self.assertLess(abs(a + 25 * b - c - 25 * d), 0.5, r)

    def test_code_sets_unambiguous_attributes(self):
        for r, want in (
                (row(1, "1,87", "ct/kWh", "Arbeitspreis Elektro-Speicherheizung", "section14a"), {"customer": "storage_heating", "voltage": "NS"}),
                (row(1, "2,87", "ct/kWh", "Wärmepumpe", "slp", "NS", "energy_price", customer="general"), {"customer": "general"}),
                (row(1, "11,63", "€/kW", "Jahresleistungspreis", "rlm_annual", "MS", level="standard", customer="general"), {"tariff_level": "none", "customer": "none"}),
                (row(1, "0,00", "€/a", "Grundpreis (Modul 2: separater Zähler)", "section14a", "MS_NS", module="module3"), {"module": "module2", "voltage": "MS_NS"}),
                (row(1, "96,00", "€/a", "Modul 1 + 3 Grundpreis", "section14a", "NS", module="module3"), {"module": "module3"}),
                (row(1, "0,00", "€/a", "Grundpreis (Bestandsanlagen bis 31.12.2023)", "section14a", "NS", module="module1"), {"module": "legacy"}),
                (row(1, "-0,25569863", "€/Tag", "Pauschale Reduzierung nach Modul 1", "rlm_annual", "NS", "lump_sum", module="module1"), {"category": "section14a"}),
                (row(1, "500,00", "€/a", "MS-Lastprofil", "metering"), {"element": "base_price"})):
            price = to_price(r, 1, 2027).model_dump()
            self.assertEqual({k: price[k] for k in want}, want, r.label)

    def test_price_shared_with_module1_is_the_general_energy_price(self):
        r = row(4, "6,33", "ct/kWh", "Arbeitspreis sonstiger Verbrauch / Modul 1 und/oder 3", "section14a", "NS", "energy_price")
        self.assertEqual(locate(to_price(r, 4, 2027)), ("NS", "slp_arbeitspreis"))
        r = row(4, "1,68", "ct/kWh", "Arbeitspreis steuerbare Speicherheizung", "section14a", "NS", "energy_price")
        self.assertIsNone(locate(to_price(r, 4, 2027)))

    def test_patterns_from_the_first_hundred(self):
        """Echte Fälle vom 22.12.2026."""
        ns = lambda v, unit, element, band, label="Niederspannung", **kw: row(1, v, unit, label, "rlm_annual", "NS", element, band, **kw)
        cap, en, lo, hi = "capacity_price", "energy_price", "below_2500", "from_2500"
        base = [ns("20,27", "€/kW", cap, lo), ns("8,05", "ct/kWh", en, lo), ns("192,60", "€/kW", cap, hi), ns("1,16", "ct/kWh", en, hi)]
        want = [20.27, 8.05, 192.6, 1.16]
        rabatt = [ns("18,24", "€/kW", cap, lo, "Niederspannungsnetz (Kommunalrabatt)"), ns("7,25", "ct/kWh", en, lo, "Niederspannungsnetz (Kommunalrabatt)")]
        aside = [row(1, "0,15", "ct/kWh", "Zuschlag Arbeitspreise Netznutzung", "rlm_annual", "MS", en),
                 row(1, "0,04", "ct/kWh", "Umspannung HS/MS – Tagespreissystem 30T Arbeit", "rlm_annual", "HS_MS", en)]
        daily = [ns("5,553", "ct/kW", cap, lo), ns("0,022", "ct/kWh", en, lo)]
        wrong_unit = base[:3] + [ns("1,16", "€/kWa", en, hi)]
        for rows in (base + rabatt, base + aside, base + daily, wrong_unit):
            core, issues = build_core([to_price(r, 1, 2027) for r in rows])
            self.assertEqual(([core[0][f] for f in ("lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500")], issues), (want, []))
        for r, unit in ((row(3, "8,85", "Ct.", "Arbeitspreis je kWh", "slp", "NS", en), "ct/kWh"), (row(3, "108,00", "€", "Grundpreis per anno", "slp", "NS", "base_price"), "EUR/year"),
                        (row(1, "15,80", "€", "Eintarifzähler halbjährlich", "metering"), "EUR")):
            self.assertEqual(to_price(r, 1, 2027).unit_std, unit)
        self.assertIsNotNone(locate(to_price(row(2, "80,00", "€/Jahr", "Grundpreis, ohne Kommunalrabatt", "slp", "NS", "base_price"), 2, 2027)))
        self.assertIsNone(locate(to_price(row(2, "72,00", "€/Jahr", "Grundpreis, mit Kommunalrabatt", "slp", "NS", "base_price"), 2, 2027)))
        # Zweite Runde: 200 Betreiber
        slp = [row(3, "103,00", "€/Jahr", "Kleinkunden — Grundpreis", "slp", "NS", "base_price", customer="general"),
               row(3, "92,70", "€/Jahr", "Kommunaler Verbrauch — Grundpreis", "slp", "NS", "base_price", customer="general"),
               row(3, "0,00", "€/Jahr", "Ohne Leistungsmessung, Mittelspannung, Grundpreis", "slp", "MS", "base_price", customer="general")]
        core, issues = build_core([to_price(r, 3, 2027) for r in slp])
        self.assertEqual((core[0]["slp_grundpreis"], issues), (103.0, []))
        note = row(1, "5,51", "ct/kWh", "Kleinkunden Arbeitspreis", "slp", "NS", en, customer="general").model_copy(
            update={"conditions": "Für Eigenverbrauch der Gemeinde Kommunalrabatt von 10 % auf den Rechnungsbetrag"})
        self.assertEqual(locate(to_price(note, 1, 2027)), ("NS", "slp_arbeitspreis"))
        self.assertEqual(voltage_from_label("Umspannung auf Mspg., Leistungspreis", "MS_NS"), "HS_MS")
        self.assertEqual(voltage_from_label("Umspannung auf Nspg., Leistungspreis", "MS"), "MS_NS")
        self.assertEqual(to_price(row(2, "31,85", "€/kWh u. Monat", "Mittelspannung", "rlm_monthly", "MS", cap), 2, 2027).unit_std, "EUR/kW/month")
        twice = [row(4, v, u, "Arbeitspreis HT Modul 3", "section14a", "NS", en, module="module3", level="high") for v, u in (("8,40", "ct/kWh"), ("0,08396200", "€/kWh"))]
        self.assertEqual(build_core([to_price(r, 4, 2027) for r in twice])[0][0]["modul3_hoch"], 8.4)
        days = [row(2, v, "€/kW und Monat", "Mittelspannung", "rlm_monthly", "MS", cap) for v in ("31,30", "1,0097", "1,0433", "1,0793", "1,1179")]
        core, issues = build_core([to_price(r, 2, 2027) for r in days])
        self.assertEqual((core[0]["lp_monat"], issues), (31.3, []))
        self.assertTrue(module1_fits(157.35, 12.0))
        price = to_price(row(1, "8,70", "ct/kWh", "Arbeitspreis Nettopreis", "slp", "NS", en), 1, 2027)
        self.assertEqual(locate(price), ("NS", "slp_arbeitspreis"))

    def test_implausible_values_need_review(self):
        rows = [r.model_copy(update={"value": "34,22"}) if r.value == "3,48" and r.category == "slp" else r for r in ewe_rows()]
        self.assertIn("implausible", errors(extract(make_pdf(rows, 12), NAME, 2027, FakeModel(rows))))

    def test_numbers(self):
        for text, value in {"16,52": 16.52, "1.051,37": 1051.37, "− 93,33": -93.33, "4.075": 4075, "18": 18,
                            "0,02816438": 0.02816438, "16.52": 16.52, "93,33-": -93.33}.items():
            self.assertEqual(parse_number(text), value, text)
        self.assertRaises(ValueError, parse_number, "--")

    def test_units(self):
        cases = {("Euro/kW", "rlm_annual"): "EUR/kW/year", ("€/kW", "rlm_monthly"): "EUR/kW/month",
                 ("€/kWa", "rlm_monthly"): "EUR/kW/month",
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
