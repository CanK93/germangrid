"""Testdokumente mit echten Preisen (EWE NETZ 2027) und ein steuerbares Modell ohne Netzwerk."""
import re

import pymupdf

from germangrid.models import ChunkResult, DocumentInfo, Row, WindowResult
from germangrid.providers import Truncated

LEVELS = {"HS_MS": "Umspannung 110/20 kV", "MS": "Mittelspannungsnetz 20 kV", "MS_NS": "Umspannung 20/0,4 kV",
          "NS": "Niederspannungsnetz 0,4 kV"}
ANNUAL = {"HS_MS": ("10,28", "2,67", "64,76", "0,49"), "MS": ("11,59", "3,19", "69,87", "0,86"),
          "MS_NS": ("13,80", "3,82", "74,38", "1,40"), "NS": ("12,90", "5,01", "70,72", "2,70")}
MONTHLY = {"HS_MS": ("10,79", "0,49"), "MS": ("11,65", "0,86"), "MS_NS": ("12,40", "1,40"), "NS": ("11,79", "2,70")}
DAILY = {"HS_MS": ("0,02816438", "0,02670000", "0,17742466", "0,00490000"),
         "MS": ("0,03175342", "0,03190000", "0,19142466", "0,00860000"),
         "MS_NS": ("0,03780822", "0,03820000", "0,20378082", "0,01400000"),
         "NS": ("0,03534247", "0,05010000", "0,19375342", "0,02700000")}


def row(page, value, unit, label, category="other", voltage="none", element="other", band="none", module="none",
        level="none", customer="none"):
    return Row(page=page, value=value, unit=unit, label=label, category=category, voltage=voltage, element=element,
               band=band, module=module, tariff_level=level, customer=customer, net_gross="net",
               scenario="applicable", area="", conditions="")


def ewe_rows():
    rows = []
    fields = [("capacity_price", "below_2500"), ("energy_price", "below_2500"),
              ("capacity_price", "from_2500"), ("energy_price", "from_2500")]
    for v, prices in ANNUAL.items():
        for value, (element, band) in zip(prices, fields):
            rows.append(row(4, value, "Euro/kW" if element == "capacity_price" else "Ct/kWh", LEVELS[v],
                            "rlm_annual", v, element, band))
        rows.append(row(5, prices[2], "Euro/kW", "Stromspeicher " + LEVELS[v], "storage", v, "capacity_price"))
    for v, (lp, ap) in MONTHLY.items():
        rows += [row(6, lp, "Euro/kW und Monat", LEVELS[v], "rlm_monthly", v, "capacity_price"),
                 row(6, ap, "Ct/kWh", LEVELS[v], "rlm_monthly", v, "energy_price")]
    rows += [row(7, "102,00", "Euro/a", "Grundpreis", "slp", "NS", "base_price", customer="general"),
             row(7, "3,48", "Ct/kWh", "Arbeitspreis", "slp", "NS", "energy_price", customer="general"),
             row(8, "-93,33", "Euro/a", "Modul 1 pauschale Reduzierung", "section14a", "NS", "lump_sum", module="module1"),
             row(8, "1,39", "Ct/kWh", "Modul 2", "section14a", "NS", "energy_price", module="module2"),
             row(8, "5,52", "Ct/kWh", "Modul 3 HT", "section14a", "NS", "energy_price", module="module3", level="high"),
             row(8, "3,48", "Ct/kWh", "Modul 3 ST", "section14a", "NS", "energy_price", module="module3", level="standard"),
             row(8, "0,35", "Ct/kWh", "Modul 3 NT", "section14a", "NS", "energy_price", module="module3", level="low")]
    for v, prices in DAILY.items():
        for value, (element, band) in zip(prices, fields):
            rows.append(row(11, value, "€/kW*Tag" if element == "capacity_price" else "€/kWh", "PRICAT " + LEVELS[v],
                            "rlm_annual", v, element, band))
    return rows


def make_pdf(rows, pages, heading="EWE NETZ GmbH Entgelte für die Netznutzung Strom 2027 vorläufig"):
    doc = pymupdf.open()
    for n in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text((50, 50), f"{heading} Seite {n}")
        for i, r in enumerate(r for r in rows if r.page == n):
            y = 90 + i * 14
            page.insert_text((50, y), r.label, fontsize=9)
            page.insert_text((330, y), r.value, fontsize=9)
            page.insert_text((420, y), r.unit.replace("€", "EUR"), fontsize=9)
    return doc.tobytes()


class FakeModel:
    """Liefert die wahren Zeilen der angefragten Seiten; edit(rows, call) verfälscht die Antwort."""

    def __init__(self, truth, edit=None, name="EWE NETZ GmbH", year=2027, status="preliminary", max_rows=None, model="fake"):
        self.truth, self.edit, self.model, self.max_rows = truth, edit, model, max_rows
        self.info = DocumentInfo(operator_name=name, year=year, document_kind="price_sheet",
                                 publication_status=status, valid_from=f"{year}-01-01")
        self.prompts, self.other, self.used = [], [], {model}
        self.exhausted, self.paused_until = False, 0.0
        self.windows = []

    def for_document(self, folder):
        return self

    def generate(self, schema, prompt, pdf):
        if schema is WindowResult:
            return WindowResult(windows=self.windows)
        assert schema is ChunkResult
        self.prompts.append(prompt)
        targets = [int(n) for n in re.search(r"nur Preise der Seiten ([\d, ]+)", prompt)[1].split(",")]
        shown = re.search(r"mit den Seiten ([\d, ]+)", prompt)[1].split(",")
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            assert len(doc) == len(shown)
        listed = {int(n): v.split() for n, v in re.findall(r"\nSeite (\d+): (.*)", prompt)}
        rows = [r for r in self.truth if r.page in targets]
        if listed:
            rows = [r for r in rows if r.value.strip("-").replace(".", "") in listed.get(r.page, [])]
        if self.max_rows and len(rows) > self.max_rows:
            raise Truncated("zu lang")
        rows = [r.model_copy() for r in rows]
        if self.edit:
            rows = self.edit(rows, len(self.prompts))
        return ChunkResult(document=self.info, prices=rows, not_prices=self.other)
