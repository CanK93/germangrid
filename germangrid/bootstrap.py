from pathlib import Path
import csv
from .models import Component, Tariff, Extraction
from .validation import validate

URLS={
2026:"https://assets.cdn.netze-bw.de/xytfb1vrn7of/7eQvxehZzn3ECbR9rALmyD/ecc795b9dcd666ce1f53d9d04362a321/netzentgelte-strom-netze-bw-gmbh-2026.pdf",
2027:"https://assets.cdn.netze-bw.de/xytfb1vrn7of/7n2uyuVHCiQYxVweEU4nhE/a3578c1e11b061ed49b50cca39f69d19/netzentgelte-strom-2027.pdf"}
# Abgelesene Referenzdaten (physische Seite 3 beider Original-PDFs).
VALUES={
2026:[("HS","16,51","5,27","141,51","0,27"),("HS_MS","17,19","5,49","147,36","0,28"),("MS","16,61","6,32","148,05","1,06"),("MS_NS","16,52","6,26","146,49","1,06"),("NS","18,64","7,49","171,87","1,36")],
2027:[("HS","16,27","5,88","155,42","0,31"),("HS_MS","16,35","5,92","156,74","0,31"),("MS","16,52","6,29","147,45","1,05"),("MS_NS","16,19","6,11","142,69","1,05"),("NS","16,86","7,19","162,98","1,35")]}
def bootstrap(store, base):
    base=Path(base)
    count=store.import_register(base/"germangrid-register.xlsx")
    for year,url in URLS.items():
        pdf=(base/f"netze-bw-{year}.pdf").read_bytes()
        store.add_source("10000843",year,url,"https://www.netze-bw.de/unternehmen/veroeffentlichungen")
        doc=store.archive("10000843",year,url,pdf)
        if store.rows("SELECT id FROM extractions WHERE document_id=? AND model='manual_reference' ",(doc,)): continue
        tariffs=[]
        for voltage,l1,a1,l2,a2 in VALUES[year]:
            for low,lp,ap in [(True,l1,a1),(False,l2,a2)]:
                comps=[Component(kind=kind,value=float(v.replace(",",".")),unit=unit,page=3,original_value=v,original_label=label)
                       for kind,v,unit,label in [("capacity_price",lp,"EUR/kW/year","Leistungspreis"),("energy_price",ap,"ct/kWh","Arbeitspreis")]]
                tariffs.append(Tariff(category="rlm_annual",area="Netzgebiet Netze BW",voltage=voltage,
                   conditions="Jahresleistungspreissystem",hours_min_inclusive=None if low else 2500,
                   hours_max_exclusive=2500 if low else None,scenario="applicable",net_gross="net",components=comps))
        result=Extraction(operator_name="Netze BW GmbH",year=year,document_kind="price_sheet",publication_status="final",
                   valid_from=f"{year}-01-01",valid_until=None,tariffs=tariffs,
                   notes=["Manuelle Referenzextraktion aus Preisblatt 1; nur RLM-Jahresleistungspreise. Weitere Preisblätter und Sonderregelungen noch nicht erfasst."])
        issues=validate(result,pdf,"Netze BW GmbH",year)
        status=store.save_extraction(doc,result,"manual_reference",issues,manual=True)
        store.job("10000843",year,status,"Nur RLM-Jahresleistungspreise")
    with (base/"sources.csv").open(newline="",encoding="utf-8") as f:
        for row in csv.DictReader(f):
            oid=row["operator_id"]; year=int(row["year"])
            store.add_source(oid,year,row["url"],row["official_page"])
            path=base/row["filename"]
            if path.exists():
                store.archive(oid,year,row["url"],path.read_bytes())
    return count
