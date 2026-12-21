"""One real document end-to-end. Produces CSV, JSON report and an SQLite DB."""
import json
import os
from pathlib import Path
from germangrid.bootstrap import URLS
from germangrid.gemini import Gemini
from germangrid.pipeline import process
from germangrid.storage import Store
from germangrid.models import Extraction

def main():
    out=Path("results")
    out.mkdir(exist_ok=True)
    year=2027
    store=Store(out/"runtime")
    # Official BNetzA operator ID from the archived 2026 register.
    store.db.execute("INSERT OR IGNORE INTO operators VALUES(?,?,?,?,?)",
        ("10000843","Netze BW GmbH","1",2026,"https://www.netzentgelttransparenz.de/990270"))
    store.db.commit()
    store.add_source("10000843",year,URLS[year],"https://www.netze-bw.de/unternehmen/veroeffentlichungen")
    ai=Gemini()
    process(store,{"id":"10000843","name":"Netze BW GmbH"},year,ai,known_only=True)
    records=store.rows("SELECT model,status,payload,issues FROM extractions ORDER BY id DESC")
    jobs=store.rows("SELECT state,detail FROM jobs ORDER BY id")
    report={"requested_model":ai.requested_model,"model":ai.model,"api_attempts":ai.attempts,"year":year,"jobs":jobs,"extractions":[],"reference_checks":[]}
    for record in records:
        payload=Extraction.model_validate_json(record["payload"])
        report["extractions"].append({"model":record["model"],"status":record["status"],"issues":json.loads(record["issues"]),"payload":payload.model_dump()})
        # The first live check uses known reference prices, independent of automatic validation.
        expected={"capacity_price":147.45,"energy_price":1.05}
        values={}
        for tariff in payload.tariffs:
            if (tariff.category=="rlm_annual" and tariff.voltage=="MS" and tariff.hours_min_inclusive==2500 and tariff.scenario=="applicable" and tariff.net_gross=="net"):
                for c in tariff.components: values.setdefault(c.kind,[]).append(c.value)
        checks=[{"kind":k,"expected":v,"observed":values.get(k,[]),"pass":values.get(k)==[v]} for k,v in expected.items()]
        report["reference_checks"]=checks
    (out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    store.export(out/"netzentgelte.csv")
    print(json.dumps({"jobs":jobs,"reference_checks":report["reference_checks"]},ensure_ascii=False,indent=2))
    if not records:
        raise SystemExit("Live-Test fehlgeschlagen: keine Modellantwort verarbeitet; API-Versuche siehe report.json")
    if not report["reference_checks"] or not all(c["pass"] for c in report["reference_checks"]):
        raise SystemExit("Live-Test fehlgeschlagen: RLM-Referenzabweichung")
    if records[0]["status"]!="auto_checked":
        raise SystemExit("Extraktion vorhanden, aber fachliche Prüfung erforderlich; siehe report.json")
if __name__=="__main__": main()
