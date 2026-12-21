import tempfile
import unittest
from pathlib import Path
import json
from germangrid.storage import Store
from germangrid.bootstrap import bootstrap
from germangrid.models import Extraction
from germangrid.validation import validate
from germangrid.api import create_app
from fastapi.testclient import TestClient

@unittest.skipUnless(all((Path(__file__).resolve().parents[1]/'data/bootstrap'/name).exists() for name in ['germangrid-register.xlsx','netze-bw-2026.pdf','netze-bw-2027.pdf','stuttgart-2026.pdf','stuttgart-2027.pdf','berlin-2026.pdf','berlin-2027.pdf']), 'Originaldateien lokal nicht vorhanden; python -m scripts.prepare_inputs')
class CoreTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(self.temp.name)
        self.base=Path(__file__).resolve().parents[1]/"data/bootstrap"
    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()
    def test_bootstrap_idempotent(self):
        self.assertEqual(bootstrap(self.store,self.base),813)
        bootstrap(self.store,self.base)
        self.assertEqual(len(self.store.rows("SELECT * FROM documents")),6)
        self.assertEqual(len(self.store.rows("SELECT * FROM extractions")),2)
        self.assertEqual({r["status"] for r in self.store.rows("SELECT * FROM extractions")},{"reference_partial"})
        path=Path(self.temp.name)/"export.csv"
        self.store.export(path)
        self.assertEqual(len(path.read_text(encoding="utf-8-sig").splitlines()),41)
        client=TestClient(create_app(self.temp.name))
        self.assertEqual(len(client.get("/operators",params={"q":"Netze BW"}).json()),1)
        result=client.get("/operators/10000843/tariffs",params={"year":2027}).json()
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["status"],"reference_partial")
    def test_invalid_page_and_year(self):
        bootstrap(self.store,self.base)
        row=self.store.rows("SELECT * FROM extractions ORDER BY id")[0]
        result=Extraction.model_validate_json(row["payload"])
        result.year=2025
        result.tariffs[0].components[0].page=999
        issues=validate(result,(self.base/"netze-bw-2026.pdf").read_bytes(),"Netze BW GmbH",2026)
        self.assertTrue(any("Dokumentjahr" in s for s in issues))
        self.assertTrue(any("PDF-Seite" in s for s in issues))
    def test_reject_html(self):
        bootstrap(self.store,self.base)
        with self.assertRaises(ValueError):
            self.store.archive("10000843",2026,"https://example.com",b"<html>not a PDF</html>")
if __name__=="__main__": unittest.main()
