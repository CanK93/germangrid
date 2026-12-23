import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from germangrid import acquire as acq
from germangrid.api import create_app
from germangrid.cli import check_reference, main, pending, run_extract, summary
from germangrid.core import FIELDS
from germangrid.data import OPERATORS, Data, merge, write_csv
from germangrid.models import Candidate, ChunkResult, Discovery
from germangrid.providers import Gemini, Models, OpenAI, ProviderError, QuotaExhausted, Truncated, Unavailable, all_required
from tests.fakes import FakeModel, ewe_rows, make_pdf

EWE, URL = "10001846", "https://ewe.example/2026/preisblatt-strom-2027.pdf"
QUIET = lambda *_: None
# Echte Linkliste der Bielefelder Netz GmbH (Dezember 2026), inklusive der beiden Fallen.
PAGE = """<a href="/fileadmin/user_upload/Preisblatt_Strom_2027.pdf">Preisblätter Netznutzung Strom 2027 (PDF)</a>
<a href="/fileadmin/user_upload/Fiktives_Preisblatt_Strom_2027.pdf">Preisblätter Netznutzung Strom 2027 fiktiv ohne Bundeszuschuss (PDF)</a>
<a href="/fileadmin/user_upload/Preisblatt_Strom_2026.pdf">Preisblätter Netznutzung Strom 2026 (PDF)</a>
<a href="/fileadmin/user_upload/HLF2027_Auswertung.pdf">Hochlastzeitfenster der Bielefelder Netz für das Jahr 2027 (PDF)</a>
<a href="/gas/Preisblatt_Gas_2027.pdf">Preisblatt Netznutzung Gas 2027 (PDF)</a>"""


def http(routes):
    calls = []

    def handle(request):
        calls.append(request)
        answer = routes.get(str(request.url), httpx.Response(404))
        return answer(request) if callable(answer) else answer
    c = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    c.calls = calls
    return c


class PipelineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        sleep = patch("time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.root = folder.name
        self.data = Data(self.root, cache=self.root + "/cache")
        write_csv(self.data.root / "operators.csv", OPERATORS, [
            {"operator_id": EWE, "name": "EWE NETZ GmbH", "network_no": 1, "registry_year": 2026},
            {"operator_id": "2", "name": "Bielefelder Netz GmbH", "network_no": 1, "registry_year": 2026}])
        self.rows = ewe_rows()
        self.pdf = make_pdf(self.rows, 12)

    def states(self):
        return {k[2]: r["state"] for k, r in self.data.acquisition().items()}

    def test_acquire_then_extract_are_independent(self):
        self.data.add_source(EWE, 2027, URL)
        acq.acquire(self.data, 2027, http=http({URL: httpx.Response(200, content=self.pdf, headers={"etag": '"a"'})}), report=QUIET)
        self.assertEqual(self.states(), {URL: "ok"})
        # Beim nächsten Mal sperrt der Server: das vorhandene PDF bleibt auswertbar.
        acq.acquire(self.data, 2027, http=http({URL: httpx.Response(403)}), report=QUIET)
        self.assertEqual(self.states(), {URL: "blocked"})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(run_extract(self.data, 2027, FakeModel(self.rows)), {"auto_checked": 1})
            self.assertEqual(run_extract(self.data, 2027, FakeModel(self.rows)), {})  # nichts doppelt bezahlen
        self.assertEqual(len(pending(self.data, 2027, force=True)), 1)

    def test_windows_are_added_to_earlier_results(self):
        self.test_acquire_then_extract_are_independent()
        record = next(self.data.tariffs(2027))
        del record["windows"]
        self.data.save_tariff(record)
        model = FakeModel(self.rows)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(run_extract(self.data, 2027, model), {"auto_checked": 1})
        self.assertEqual(model.prompts, [])  # Preise werden nicht erneut bezahlt
        self.assertEqual(next(self.data.tariffs(2027))["windows"], [])

    def test_two_sheets_of_one_operator_are_joined(self):
        """Ratingen, Marburg, Zwickau: Kunden mit und ohne Leistungsmessung in getrennten PDFs."""
        slp = [r for r in self.rows if r.category in ("slp", "section14a")]
        rlm = [r for r in self.rows if r.category in ("rlm_annual", "rlm_monthly") and r.page < 8]
        for name, rows in (("slp", slp), ("rlm", rlm)):
            url = f"https://ewe.example/{name}-2027.pdf"
            self.data.add_source(EWE, 2027, url)
            acq.acquire(self.data, 2027, http=http({url: httpx.Response(200, content=make_pdf(rows, 9))}), report=QUIET)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(run_extract(self.data, 2027, FakeModel(rows)), {"review_required": 1})  # jedes für sich unvollständig
        record, = self.data.current(2027)
        low = next(r for r in record["core"] if r["voltage"] == "NS")
        self.assertEqual((low["lp_ab_2500"], low["slp_arbeitspreis"], low["modul2_arbeitspreis"]), (70.72, 3.48, 1.39))
        self.assertEqual(record["status"], "auto_checked")
        self.assertEqual(len({p["sha256"] for p in record["prices"]}), 2)

    def test_not_modified(self):
        self.data.add_source(EWE, 2027, URL)
        c = http({URL: lambda r: httpx.Response(304) if r.headers.get("if-none-match") == '"a"'
                  else httpx.Response(200, content=self.pdf, headers={"etag": '"a"'})})
        for state in ("ok", "unchanged"):
            acq.acquire(self.data, 2027, http=c, report=QUIET)
            self.assertEqual(self.states(), {URL: state})
        self.assertEqual(len(pending(self.data, 2027)), 1)

    def test_states(self):
        for response, state in ((httpx.Response(403), "blocked"), (httpx.Response(404), "gone"), (httpx.Response(503), "unavailable"),
                                (httpx.Response(200, content=b"<html>Just a moment</html>"), "not_pdf"),
                                (httpx.Response(503, headers={"cf-mitigated": "challenge"}), "blocked")):
            row = acq.acquire_one(self.data, http({URL: response}), {"operator_id": EWE, "year": 2027, "url": URL}, {})
            self.assertEqual(row["state"], state)

    def test_dead_link_is_replaced_from_official_page(self):
        base = "https://www.bielefelder-netz.de/"
        page, new = base + "entgelte/", base + "fileadmin/user_upload/Preisblatt_Strom_2027.pdf"
        self.data.add_source("2", 2027, base + "Preisblatt_Strom_2027_vorlaeufig.pdf", page)
        c = http({page: httpx.Response(200, text=PAGE), new: httpx.Response(200, content=self.pdf)})
        self.assertEqual(acq.find_links(c, page, 2027), [new])
        acq.acquire(self.data, 2027, http=c, report=QUIET)
        self.assertEqual(self.states()[new], "ok")

    def test_link_search_follows_the_menu(self):
        base = "https://www.bielefelder-netz.de"
        page = base + "/stromnetz/netzzugang/entgelte-netznutzung/"
        c = http({base + "/": httpx.Response(200, text='<a href="/stromnetz/netzzugang/entgelte-netznutzung/">Entgelte Netznutzung</a>'
                                             '<a href="/gasnetz/netzzugang/entgelte-netznutzung/">Entgelte Netznutzung</a>'),
                  page: httpx.Response(200, text=PAGE)})
        self.assertEqual(acq.find_links(c, base + "/", 2027), [base + "/fileadmin/user_upload/Preisblatt_Strom_2027.pdf"])
        self.assertFalse(any("gasnetz" in str(r.url) for r in c.calls))

    def test_link_search_on_sites_missed_in_december(self):
        """Echte Menüs vom 22.12.2026: Hier fand die erste Fassung nichts."""
        sites = {
            "https://www.stst.de": ({"/": '<a href="/strom/">Strom</a><a href="/gas/">Gas</a><a href="/netze/">Netze</a>',
                "/netze/": '<a href="/netze/gasnetz/">Mehr erfahren</a><a href="/netze/stromnetz/">Mehr erfahren</a>',
                "/netze/stromnetz/": '<a href="/f/Preisblatt_Stein_Strom_2027_final.pdf">Netznutzungsentgelte gültig ab 01.01.2027</a>'
                    '<a href="/f/Wiederverkaeufernachweis-Strom-2024-bis-2027.pdf">Wiederverkäufernachweis</a>'}, "/f/Preisblatt_Stein_Strom_2027_final.pdf"),
            "https://werke-cadolzburg.de": ({"/": '<a href="/strom/">Strom C</a><a href="/wasser/">Wasser C</a>',
                "/strom/": '<a href="/strom/stromnetz/">Stromnetz</a><a href="/veroeffentlichungen/">Veröffentlichungen</a>',
                "/strom/stromnetz/": '<a href="/u/vorl.-Netzentgelte-2027.pdf">vorl. Netzentgelte 2027</a><a href="/u/Hochlastzeitfenster-2027.pdf">Hochlastzeitfenster 2027</a>',
                "/veroeffentlichungen/": ""}, "/u/vorl.-Netzentgelte-2027.pdf"),
            "https://www.stadtwerke-altdorf.de": ({"/": '<a href="/stromvertrieb">Stromvertrieb</a><a href="/stromnetz">Stromnetz</a>',
                "/stromnetz": '<a href="/stromnetz/veroeffentlichungen">Netzzugang und Entgelte</a>',
                "/stromnetz/veroeffentlichungen": '<a href="/f/2026_Netznutzungsentgelte_zum_15.10.2026_vorlaeufig_fuer_2027.pdf">vorläufig für 2027 (pdf)</a>'},
                "/f/2026_Netznutzungsentgelte_zum_15.10.2026_vorlaeufig_fuer_2027.pdf"),
            "https://likra.de": ({"/": '<a href="/netz/erdgas/netzentgelte/">Netzentgelte</a><a href="/netz/strom/netzentgelte/">Netzentgelte</a>',
                "/netz/strom/netzentgelte/": '<a href="/f/2027/Preisblatt_Netznutzung_Strom_ab_01.01.2027.pdf">Preisblatt Netznutzung Strom ab 01.01.2027</a>'
                    '<a href="/f/2027/Preisblatt_Netznutzung_Strom_-_ohne_Zuschuss-_ab_01.01.2027.pdf">Schattenpreisblatt Netznutzung Strom ab 01.01.2027</a>'},
                "/f/2027/Preisblatt_Netznutzung_Strom_ab_01.01.2027.pdf"),
            "https://www.burgbernheim.de": ({"/": '<a href="/rathaus/">Rathaus</a><a href="/stadtwerke-erdgas/">Stadtwerke &amp; Erdgas GmbH</a>',
                "/stadtwerke-erdgas/": '<a href="/stadtwerke-erdgas/stromnetz/">Stromnetz</a><a href="/stadtwerke-erdgas/wasser/">Wasserversorgung</a>',
                "/stadtwerke-erdgas/stromnetz/": '<a href="/tools/downloads/?archiv=288&amp;cb=1797919463906">Vorläufiges Preisblatt Netzentgelte ab 01.01.2027 PDF</a>'
                    '<a href="/tools/downloads/?archiv=279&amp;cb=1797919463906">Preisblatt Netzentgelte ab 01.01.2026 PDF</a>'}, "/tools/downloads/?archiv=288"),
            "https://g-ku.de": ({"/": '<a href="http://g-ku.de/wasser/">Wasserversorgung</a><a href="http://g-ku.de/strom/">Stromversorgung</a>',
                "/strom/": '<a href="http://g-ku.de/informationen-fuer-marktpartner/">Marktpartner-Informationen</a>',
                "/informationen-fuer-marktpartner/": '<a href="https://g-ku.de/u/2026/12/Netznutzungsentgelt-ab-01.01.-2027.pdf">Netznutzungsentgelt ab 01.01.2027</a>'
                    '<a href="https://g-ku.de/u/Fiktive-Netzentgelte-2027.pdf">Fiktive Netzentgelte 2027</a>'}, "/u/2026/12/Netznutzungsentgelt-ab-01.01.-2027.pdf")}
        for base, (pages, expected) in sites.items():
            c = http({base + path: httpx.Response(200, text=html) for path, html in pages.items()})
            self.assertEqual(acq.find_links(c, base + "/", 2027), [base + expected])

    def test_page_as_source_is_watched_until_the_sheet_appears(self):
        page, sheet = "https://ewe.example/", "https://ewe.example/Preisblatt_Netzentgelte_Strom_2027.pdf"
        self.data.add_source(EWE, 2027, page, page)
        acq.acquire(self.data, 2027, http=http({page: httpx.Response(200, text='<a href="/Netzentgelte_Strom_2026.pdf">2026</a>')}), report=QUIET)
        self.assertEqual(self.states(), {"": "not_found"})
        self.assertIn("kein passendes PDF", next(r["reason"] for r in self.data.missing(2027) if r["operator_id"] == EWE))
        make = lambda pdf: http({page: httpx.Response(200, text=f'<a href="{sheet}">2027</a>'), sheet: httpx.Response(200, content=pdf)})
        acq.acquire(self.data, 2027, http=make(make_pdf([], 1, "Netzbilanz 2027")), report=QUIET, missing=True)
        self.assertNotIn(sheet, self.states())  # anderes PDF wird nicht übernommen
        acq.acquire(self.data, 2027, http=make(make_pdf(self.rows, 12)), report=QUIET)
        self.assertEqual(self.states()[sheet], "ok")

    def test_base_href(self):
        """Passau, Herzogenaurach, Neuffen: relative Links beziehen sich auf <base>, nicht auf die Seite."""
        html = '<base href="https://www.herzowerke.de/"><a href="files/Preisblatt_Strom_2027.pdf">Preisblatt</a>'
        self.assertEqual(acq.parse_links(html, "https://www.herzowerke.de/de/netz/stromnetz/"),
                         [("https://www.herzowerke.de/files/Preisblatt_Strom_2027.pdf", "Preisblatt")])

    def test_embedded_pdf_viewer(self):
        html = '<a href="/pdfjs/web/viewer.html?file=%2Ffiles%2Fnetz%2F2027_NNE.pdf">Netzentgelte 2027</a>'
        self.assertEqual(acq.parse_links(html, "https://netz.lkw-kitzingen.de/lieferanten")[0][0], "https://netz.lkw-kitzingen.de/files/netz/2027_NNE.pdf")

    def test_sheet_behind_download_page_and_plain_names(self):
        base = "https://werk.example"
        sheet = base + "/download/netzentgelte-strom-2027/?wpdmdl=7"
        c = http({base + "/": httpx.Response(200, text='<a href="/download/netzentgelte-strom-2027/">Netzentgelte Strom 2027</a>'),
                  base + "/download/netzentgelte-strom-2027/": httpx.Response(
                      200, text='<a href="#" data-downloadurl="/download/netzentgelte-strom-2027/?wpdmdl=7&refresh=6ab1">Download</a>')})
        self.assertEqual(acq.find_links(c, base + "/", 2027)[0], sheet)
        for url, text, page in ((base + "/?download_dokument=5", "Preisblatt 2027", base + "/netzbetreiber/strom/"),
                                (base + "/PB-Strom-2027.pdf", "PDF-Ansicht", base + "/netznutzung-strom/"),
                                (base + "/v?file=Netznutzungsentgelte/2027%20Preisblatt.pdf", "", base + "/v")):
            self.assertGreater(acq.score(url, text, 2027, page), 0, url)
        self.assertEqual(acq.score(base + "/NNE_2027.xlsx", "Netzentgelte Strom 2027", 2027), 0)

    def test_operator_name_ignores_legal_form_and_accepts_own_host(self):
        same = acq.same_operator
        self.assertTrue(same("Elektrizitätswerk Oberwössen eG", "", "Elektrizitätsgenossenschaft Oberwössen"))
        self.assertTrue(same("Gemeindewerke Pleinfeld", "", "Entgelte 2027", "https://gw-pleinfeld.de/x.pdf"))
        self.assertFalse(same("Stadtwerke Deidesheim", "", "Stadtwerke Bad Dürkheim GmbH", "https://sw-duerkheim.de/x.pdf"))

    def test_fictive_sheet_is_dropped_and_replaced(self):
        page = "https://ewe.example/netz/"
        wrong, right = page + "Preisblatt_Netzentgelte_Strom_2027_fiktiv.pdf", page + "Preisblatt_Netzentgelte_Strom_2027.pdf"
        make = lambda: http({page: httpx.Response(200, text=f'<a href="{right}">2027</a>'),
                             right: httpx.Response(200, content=make_pdf([], 1, "Netzentgelte 2027 Leistungspreis Arbeitspreis ct/kWh")),
                             wrong: httpx.Response(200, content=make_pdf([], 1, "Netzentgelte 2027"))})
        self.data.add_source(EWE, 2027, wrong, page, "search")
        self.data.record(**acq.acquire_one(self.data, make(), {"operator_id": EWE, "year": 2027, "url": wrong}, {}))
        acq.acquire(self.data, 2027, http=make(), report=QUIET)
        self.assertNotIn(wrong, self.states())
        self.assertEqual(self.states()[right], "ok")

    def test_rejection(self):
        self.assertEqual(acq.rejection("Entgelte Netz-Nutzung 2027 Leistungspreis Wirkarbeit Ct/kWh", 2027), "")
        self.assertTrue(acq.rejection("Strom Zuhause 2027 Arbeitspreis Grundpreis kWh Vertragslaufzeit Netzentgelt", 2027))
        self.assertTrue(acq.rejection("Netzentgelte Gas 2027 Ausspeisepunkte Arbeitspreis ct/kWh Leistungspreis Sockelbetrag", 2027))
        self.assertTrue(acq.rejection("Netzstrukturdaten 2027 Jahresarbeit kWh", 2027))
        self.assertTrue(acq.rejection("", 2027, "https://x.de/Sonderstrompreise-Haushalt.pdf"))

    def test_scores(self):
        for url in ("https://www.ulm-netze.de/fileadmin/Strom/Preisblaetter/Ulm-Netze-Strom-Netznutzungspreise-2027.pdf",
                    "https://x.de/nne-b-2027_20261215.pdf", "https://x.de/wp-content/uploads/2026/12/Preisblatt-2027-Netzentgelte-Strom.pdf"):
            self.assertGreater(acq.score(url, "", 2027), 0, url)
            self.assertEqual(acq.score(url, "", 2028), 0, url)

    def test_discovery_checks_documents_and_remembers_misses(self):
        class Search:
            asked = []

            def search(self, name, year):
                self.asked.append(name)
                hit = [Candidate(url=URL, official_page="https://ewe.example/")] if "EWE" in name else \
                    [Candidate(url="https://bi.example/netz/", official_page="https://bi.example/netz/")]
                return Discovery(documents=hit)
        c, search = http({URL: httpx.Response(200, content=make_pdf(self.rows, 12))}), Search()
        for _ in range(2):
            acq.discover(self.data, 2027, search, 10, http=c, report=QUIET)
        self.assertEqual(len(search.asked), 2)  # Fehlschlag wird 14 Tage nicht erneut bezahlt
        self.assertIn("https://bi.example/netz/", [x["url"] for x in self.data.sources(2027)])  # Seite bleibt vorgemerkt
        self.assertEqual(self.states(), {URL: "ok", "": "not_found"})

    def test_final_sheet_replaces_preliminary_and_api(self):
        final = URL.replace("2027", "2027-final")
        for url, pdf, status in ((URL, self.pdf, "preliminary"), (final, make_pdf(self.rows, 13), "final")):
            self.data.add_source(EWE, 2027, url)
            acq.acquire(self.data, 2027, http=http({url: httpx.Response(200, content=pdf)}), report=QUIET)
            with redirect_stdout(io.StringIO()):
                run_extract(self.data, 2027, FakeModel(self.rows, status=status))
        self.assertEqual([r["document"]["url"] for r in self.data.current(2027)], [final])
        api = TestClient(create_app(self.data.build()))
        core = api.get("/tariffs", params={"year": 2027, "voltage": "MS", "checked_only": True}).json()
        self.assertEqual([(r["lp_ab_2500"], r["source_url"]) for r in core], [(69.87, final)])
        detail = api.get(f"/operators/{EWE}/tariffs", params={"year": 2027}).json()
        self.assertEqual((len(detail["core"]), len(detail["prices"]), len(detail["documents"])), (4, len(self.rows), 2))
        self.assertEqual(api.get("/operators/9/tariffs", params={"year": 2027}).status_code, 404)
        self.assertEqual(api.get("/coverage", params={"year": 2027}).json()["operators"], 2)
        self.assertTrue((self.data.root / "netzentgelte-2027.csv").read_text().count("\n") == 5)

    def test_side_sheet_does_not_replace_main_sheet(self):
        """wesernetz: endgültiges Blatt nur zu § 14a neben vorläufigem Hauptpreisblatt."""
        side = [r for r in self.rows if r.page == 8]
        for n, rows, status in ((12, self.rows, "preliminary"), (8, side, "final")):
            url = f"https://ewe.example/{n}/preisblatt-2027.pdf"
            sha, pages = self.data.store_document(make_pdf(rows, n))
            self.data.record(operator_id=EWE, year=2027, url=url, state="ok", sha256=sha, pages=pages, fetched_at=f"2026-12-{n + 10}")
            with redirect_stdout(io.StringIO()):
                run_extract(self.data, 2027, FakeModel(rows, status=status))
        self.assertEqual([r["document"]["url"] for r in self.data.current(2027)], ["https://ewe.example/12/preisblatt-2027.pdf"])

    def test_preliminary_side_sheet_makes_result_preliminary(self):
        """inetz: endgültiges Hauptpreisblatt, § 14a kommt noch aus einem vorläufigen Blatt."""
        for n, rows, status in ((12, [r for r in self.rows if r.page != 8], "final"), (8, [r for r in self.rows if r.page == 8], "preliminary")):
            url = f"https://ewe.example/{n}/preisblatt-2027.pdf"
            sha, pages = self.data.store_document(make_pdf(rows, n))
            self.data.record(operator_id=EWE, year=2027, url=url, state="ok", sha256=sha, pages=pages, fetched_at=f"2026-12-{n + 10}")
            with redirect_stdout(io.StringIO()):
                run_extract(self.data, 2027, FakeModel(rows, status=status))
        [record] = self.data.current(2027)
        ns = next(r for r in record["core"] if r["voltage"] == "NS")
        self.assertEqual((ns["modul2_arbeitspreis"], record["info"]["publication_status"]), (1.39, "preliminary"))

    def test_time_windows_come_from_the_sheet_with_module3_prices(self):
        """Jena: Das Hauptblatt nennt HT/NT-Zeiten für Zweitarifzähler, die Zeiten zu Modul 3 stehen im § 14a-Blatt."""
        def record(sha, core, start):
            return {"operator_id": EWE, "year": 2027, "status": "auto_checked", "issues": [], "prices": [], "core": [core],
                    "info": {"publication_status": "final"}, "document": {"url": sha, "sha256": sha},
                    "windows": [{"page": 1, "level": "high", "quarters": [], "start": start, "end": "22:00"}]}
        empty = {"area": "", "voltage": "NS", **dict.fromkeys(FIELDS), "pages": [1]}
        main_sheet = record("a", empty | {"slp_grundpreis": 60.0, "slp_arbeitspreis": 6.46}, "06:00")
        side = record("b", empty | {"modul3_standard": 6.46, "modul3_hoch": 8.6, "modul3_niedrig": 1.66}, "16:45")
        self.assertEqual([w["start"] for w in merge([main_sheet, side])["windows"]], ["16:45"])

    def test_review_adds_quarters_printed_apart_from_the_times(self):
        write_csv(self.data.root / "reviewed.csv", ["operator_id", "sha256", "cell", "value", "note"],
                  [{"operator_id": EWE, "sha256": "abc", "cell": "windows.quartale", "value": "3,4", "note": ""}])
        window = {"page": 1, "level": "high", "quarters": [], "start": "17:00", "end": "19:00"}
        reviewed = self.data.review({"operator_id": EWE, "document": {"sha256": "abcdef"}, "core": [], "issues": [],
                                     "windows": [window, window | {"level": "low", "quarters": [1]}]})
        self.assertEqual([w["quarters"] for w in reviewed["windows"]], [[3, 4], [1]])

    def test_quota_stops_run_without_losing_results(self):
        for i in range(3):
            url = f"https://ewe.example/{i}/preisblatt-2027.pdf"
            self.data.add_source(EWE, 2027, url)
            sha, pages = self.data.store_document(make_pdf(self.rows, 12 + i))
            self.data.record(operator_id=EWE, year=2027, url=url, state="ok", sha256=sha, pages=pages, fetched_at="2026-12-21")

        class Limited(FakeModel):
            def generate(self, *args):
                if len(self.prompts) >= 6:
                    raise QuotaExhausted("Tageskontingent")
                return super().generate(*args)
        with redirect_stdout(io.StringIO()):
            outcome = run_extract(self.data, 2027, Limited(self.rows), workers=1)
        self.assertGreaterEqual(outcome["auto_checked"], 1)
        self.assertEqual(outcome["auto_checked"], len(list(self.data.tariffs(2027))))
        self.assertGreaterEqual(outcome["quota"], 1)

    def test_import_reference_and_summary(self):
        path = self.data.root / "hand.pdf"
        path.write_bytes(self.pdf)
        out = io.StringIO()
        with redirect_stdout(out), patch.dict(os.environ, {"GERMANGRID_CACHE": self.root + "/cache"}):
            main(["--root", self.root, "import-pdf", EWE, "2027", str(path), "--url", URL])
            run_extract(self.data, 2027, FakeModel(self.rows))
        fields = ["operator_id", "name", "year", "voltage", "lp_unter_2500", "ap_unter_2500", "lp_ab_2500", "ap_ab_2500", "sha256"]
        sha = next(iter(self.data.tariffs(2027)))["document"]["sha256"]
        write_csv(self.data.root / "reference/rlm_annual.csv", fields, [dict(zip(fields, (EWE, "EWE", 2027, "MS", 11.59, 3.19, 69.87, 0.87, sha))),
                  dict(zip(fields, (EWE, "EWE", 2027, "MS", 1, 1, 1, 1, "anderes Dokument")))])
        checked, wrong = check_reference(self.data, 2027)
        self.assertEqual((checked, len(wrong)), (4, 1))
        self.assertIn("3 von 4 richtig", summary(self.data, 2027))


class ProviderTest(unittest.TestCase):
    def setUp(self):
        sleep = patch("time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.answer = ChunkResult(document=FakeModel([]).info, prices=[], not_prices=[]).model_dump_json()

    def gemini(self, *responses):
        queue = list(responses)
        c = httpx.Client(transport=httpx.MockTransport(lambda r: queue.pop(0)), headers={"x-goog-api-key": "geheim"})
        return Gemini(client=c, attempts=3)

    def ok(self, reason="STOP"):
        return httpx.Response(200, json={"candidates": [{"finishReason": reason, "content": {"parts": [{"text": self.answer}]}}]})

    def test_temporary_errors_are_retried(self):
        model = self.gemini(httpx.Response(503), httpx.Response(429, text="PerMinute"), self.ok())
        self.assertEqual(model.generate(ChunkResult, "x", b"%PDF-").prices, [])
        self.assertEqual(model.calls, 3)

    def test_usage_and_daily_limit(self):
        answer = httpx.Response(200, json=self.ok().json() | {"usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 5, "thoughtsTokenCount": 2}})
        with tempfile.TemporaryDirectory() as folder:
            for responses in ((httpx.Response(503), answer), ()):  # zweiter Durchgang aus dem Zwischenspeicher
                models = Models([self.gemini(*responses)], folder)
                models.generate(ChunkResult, "x", b"%PDF-")
                self.assertEqual(dict(models.usage["gemini-3.5-flash-lite"]), {"requests": 2, "input": 9, "output": 5, "thinking": 2})
        with self.assertRaisesRegex(QuotaExhausted, "Tageslimit 500 Anfragen"):
            self.gemini(httpx.Response(429, text='{"quotaId": "RequestsPerDay", "quotaValue": "500"}')).generate(ChunkResult, "x", b"")

    def test_errors(self):
        for response, error in ((httpx.Response(429, text="GenerateRequestsPerDayPerProject"), QuotaExhausted),
                                (httpx.Response(403), QuotaExhausted), (httpx.Response(400, text="geheim"), ProviderError),
                                (self.ok("MAX_TOKENS"), Truncated), (self.ok("SAFETY"), ProviderError)):
            with self.assertRaises(error) as caught:
                self.gemini(response).generate(ChunkResult, "x", b"%PDF-")
            self.assertNotIn("geheim", str(caught.exception))

    def test_fallback_and_resume(self):
        first, second = self.gemini(*[httpx.Response(503)] * 3), self.gemini(self.ok(), self.ok())
        second.model = "ersatz"
        with tempfile.TemporaryDirectory() as folder:
            models = Models([first, second], folder)
            for prompt in ("a", "b", "a"):  # das überlastete Modell pausiert, die dritte Anfrage kommt von Platte
                models.generate(ChunkResult, prompt, b"%PDF-")
            self.assertEqual((first.calls, second.calls, models.used), (3, 2, {"ersatz"}))
        with self.assertRaises(Unavailable):
            Models([self.gemini(*[httpx.Response(503)] * 9)]).generate(ChunkResult, "a", b"%PDF-")
        with self.assertRaises(QuotaExhausted):
            Models([self.gemini(httpx.Response(403))]).generate(ChunkResult, "a", b"%PDF-")

    def test_openai(self):
        seen = []

        def handle(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [
                {"type": "output_text", "text": '{"documents": []}'}]}]})
        model = OpenAI(client=httpx.Client(transport=httpx.MockTransport(handle)))
        self.assertEqual(model.search("Test", 2027).documents, [])
        self.assertTrue(seen[0]["text"]["format"]["strict"])

    def test_schema_is_strict_enough_for_openai(self):
        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                    self.assertFalse(node["additionalProperties"])
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(all_required(ChunkResult.model_json_schema()))

    def test_webpage_as_pdf(self):
        from germangrid.pages import read_pages
        from germangrid.webpage import decode, to_pdf
        html = """<nav>Menü</nav><h2>Preisblatt gültig ab 1. Januar 2027</h2><table><tr><td><p>Niederspannung</p></td><td>4,12 €/kW</td></tr></table>
                  <h2>Preisblatt gültig ab 1. Januar 2026</h2><table><tr><td>Niederspannung</td><td>9,99 €/kW</td></tr></table>"""
        pdf = to_pdf(html, 2027)
        assert pdf == to_pdf(html, 2027)
        page = read_pages(pdf)[0]
        assert page.values == ["4,12"] and "Niederspannung | 4,12 €/kW" in " ".join(page.text.split()) and "Menü" not in page.text
        assert read_pages(to_pdf(html, 2026))[0].values == ["9,99"]
        assert decode("gültig".encode("cp1252")) == decode("gültig".encode()) == "gültig"

    def test_acronym_in_address_identifies_operator(self):
        from germangrid.validation import same_operator
        assert same_operator("EVB Netze GmbH Eisenach", "EVB Netze GmbH", "", "https://www.evb-netze.de/x.pdf")
        assert not same_operator("EVB Netze GmbH Eisenach", "EVB Netze GmbH", "", "https://www.example.de/x.pdf")

    def test_excel_sheet_as_pdf(self):
        import io
        import openpyxl
        from germangrid.pages import read_pages
        from germangrid.webpage import excel_to_pdf
        book = openpyxl.Workbook()
        book.active.append(["Niederspannung", 12.5, 0.0375, 2027])
        out = io.BytesIO()
        book.save(out)
        page = read_pages(excel_to_pdf(out.getvalue()))[0]
        assert "Niederspannung | 12,50 | 0,0375 | 2027" in " ".join(page.text.split())

    def test_module1_sum_and_units(self):
        from types import SimpleNamespace as N
        from germangrid.core import settle_module1
        parts = {67.23: "a", 48.3: "b", 115.53: "summe"}
        self.assertEqual(settle_module1(parts, []), {115.53: "summe"})
        self.assertEqual(settle_module1(parts, [N(amount_std=6.44)]), {115.53: "summe"})
        self.assertEqual(settle_module1({67.23: "a", 120.0: "b"}, []), {67.23: "a", 120.0: "b"})  # keine Summe: bleibt offen

    def test_fetch_completes_missing_intermediate_once(self):
        def broken(request):
            raise httpx.ConnectError("certificate verify failed: unable to get local issuer certificate")
        good = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"%PDF-1")))
        bad = lambda: httpx.Client(transport=httpx.MockTransport(broken))
        with patch("germangrid.acquire.complete_chain", return_value=good) as chain:
            self.assertEqual(acq.fetch(bad(), "https://a.de/x.pdf", attempts=1).body, b"%PDF-1")
        with patch("germangrid.acquire.complete_chain", side_effect=lambda url: bad()) as chain:
            self.assertEqual(acq.fetch(bad(), "https://a.de/x.pdf", attempts=1).state, "unavailable")
            chain.assert_called_once()

    def test_review_corrects_values_and_survives_recheck(self):
        from germangrid.core import FIELDS
        from germangrid.data import CONFIRMED, REVIEWED, Data, write_csv
        data = Data(tempfile.mkdtemp())
        write_csv(data.root / "reviewed.csv", REVIEWED, [
            {"operator_id": "1", "sha256": "abc", "cell": "NS.slp_arbeitspreis", "value": "8", "note": ""},
            {"operator_id": "1", "sha256": "abc", "cell": "windows.high", "value": "1,4 17:00-22:00", "note": ""}])
        ns = {"area": "", "voltage": "NS", **dict.fromkeys(FIELDS), "pages": [2], "lp_unter_2500": 10.0, "ap_unter_2500": 5.0,
              "lp_ab_2500": 100.0, "ap_ab_2500": 1.0, "slp_grundpreis": 50.0}
        issue = {"severity": "error", "code": "ambiguous", "message": "NS slp_arbeitspreis: widersprüchliche Werte", "page": 2}
        record = {"operator_id": "1", "document": {"sha256": "abcdef"}, "core": [ns], "issues": [issue], "status": "review_required"}
        new = data.review(record)
        assert new["core"][0]["slp_arbeitspreis"] == 8 and new["status"] == "auto_checked"
        assert [i["code"] for i in new["issues"] if i["message"].endswith(CONFIRMED)] == ["transition_2500"]
        assert new["windows"][0]["quarters"] == [1, 4]
        assert data.review(new) == new
        assert data.review(record | {"operator_id": "2"})["status"] == "review_required"
        wrong = record | {"issues": [issue | {"code": "wrong_operator"}]}
        assert data.review(wrong)["status"] == "review_required"  # Werte bestätigt, Name nicht
        write_csv(data.root / "reviewed.csv", REVIEWED, [{"operator_id": "1", "sha256": "abc", "cell": "operator", "value": "", "note": "umbenannt"}])
        assert data.review(wrong)["status"] == "auto_checked"


if __name__ == "__main__":
    unittest.main()
