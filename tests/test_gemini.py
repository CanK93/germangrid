import base64
import json
import tempfile
import unittest
from unittest.mock import patch
import httpx
import pymupdf
from germangrid.gemini import Gemini
from germangrid.models import Extraction
from germangrid.pipeline import process
from germangrid.storage import Store
from germangrid.validation import validate

def reference():
    doc=pymupdf.open()
    p=doc.new_page()
    p.insert_text((50,50),"Netze BW GmbH 2027\n17,00 6,00\n142,00 1,00")
    data=doc.tobytes()
    doc.close()
    tariffs=[]
    for low,lp,ap in [(True,17,6),(False,142,1)]:
        tariffs.append(dict(category="rlm_annual",area="Netzgebiet",voltage="MS",conditions="Jahresleistungspreis",
            hours_min_inclusive=None if low else 2500,hours_max_exclusive=2500 if low else None,
            scenario="applicable",net_gross="net",components=[
                dict(kind="capacity_price",value=lp,unit="EUR/kW/year",page=1,original_value=f"{lp},00",original_label="Leistungspreis"),
                dict(kind="energy_price",value=ap,unit="ct/kWh",page=1,original_value=f"{ap},00",original_label="Arbeitspreis")]))
    result=Extraction(operator_name="Netze BW GmbH",year=2027,document_kind="price_sheet",publication_status="final",
        valid_from="2027-01-01",valid_until=None,tariffs=tariffs,notes=[])
    return data,result

class GeminiTest(unittest.TestCase):
    def test_pdf_schema_and_database(self):
        pdf,result=reference()
        def handler(req):
            self.assertTrue(str(req.url).endswith("/gemini-3.8-flash:generateContent"))
            body=json.loads(req.content)
            self.assertEqual(body["generationConfig"]["responseMimeType"],"application/json")
            self.assertEqual(body["generationConfig"]["responseJsonSchema"],Extraction.model_json_schema())
            self.assertEqual(base64.b64decode(body["contents"][0]["parts"][1]["inlineData"]["data"]),pdf)
            self.assertNotIn("tools",body)
            return httpx.Response(200,json={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":result.model_dump_json()}]}}]})
        client=httpx.Client(transport=httpx.MockTransport(handler))
        model=Gemini(client=client,model="gemini-3.8-flash")
        self.assertEqual(model.extract("Netze BW GmbH",2027,pdf),result)
        self.assertEqual(validate(result,pdf,"Netze BW GmbH",2027),[])
        with tempfile.TemporaryDirectory() as d:
            store=Store(d)
            store.db.execute("INSERT INTO operators VALUES(?,?,?,?,?)",("1","Netze BW GmbH","1",2026,"https://example.com"))
            store.db.commit()
            store.add_source("1",2027,"https://example.com/price.pdf","https://example.com")
            with patch("germangrid.pipeline.download",return_value=pdf):
                process(store,{"id":"1","name":"Netze BW GmbH"},2027,model,known_only=True)
            self.assertEqual(store.rows("SELECT model,status FROM extractions"),[{"model":"gemini-3.8-flash","status":"auto_checked"}])
            store.db.close()
        client.close()
    def test_503_retries_and_model_fallback(self):
        pdf,result=reference()
        calls=[]
        def handler(req):
            calls.append(str(req.url))
            if len(calls)<=2:
                return httpx.Response(503,headers={"Retry-After":"30"})
            return httpx.Response(200,json={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":result.model_dump_json()}]}}]})
        client=httpx.Client(transport=httpx.MockTransport(handler))
        model=Gemini(client=client,model="gemini-3.8-flash")
        with patch("germangrid.gemini.time.sleep") as sleep:
            self.assertEqual(model.extract("Netze BW GmbH",2027,pdf),result)
        self.assertEqual(sleep.call_count,2)
        self.assertGreaterEqual(sleep.call_args_list[0].args[0],30)
        self.assertEqual(model.model,"gemini-3.6-flash")
        self.assertEqual([a["status"] for a in model.attempts],[503,503,200])
        client.close()
    def test_all_models_unavailable(self):
        client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(503)))
        model=Gemini(client=client,model="gemini-3.8-flash")
        with patch("germangrid.gemini.time.sleep"):
            with self.assertRaisesRegex(RuntimeError,"vorübergehend nicht verfügbar"):
                model.extract("Netze BW GmbH",2027,b"%PDF-")
        self.assertEqual(len(model.attempts),6)
        client.close()
    def test_forbidden_does_not_log_secret(self):
        client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(403,text="SECRET")))
        with self.assertRaisesRegex(RuntimeError,"Gemini HTTP 403") as cm:
            Gemini(client=client).extract("Netze BW GmbH",2027,b"%PDF-")
        self.assertNotIn("SECRET",str(cm.exception))
        client.close()
    def test_truncation_rejected(self):
        client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,json={"candidates":[{"finishReason":"MAX_TOKENS"}]})))
        with self.assertRaisesRegex(RuntimeError,"keine vollständige"):
            Gemini(client=client).extract("Netze BW GmbH",2027,b"%PDF-")
        client.close()
    def test_known_only_does_not_search(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(d)
            store.db.execute("INSERT INTO operators VALUES(?,?,?,?,?)",("1","Test","1",2026,"https://example.com"))
            store.db.commit()
            process(store,{"id":"1","name":"Test"},2027,None,known_only=True)
            self.assertEqual(store.rows("SELECT state FROM jobs"),[{"state":"no_source"}])
            store.db.close()

if __name__=="__main__": unittest.main()
