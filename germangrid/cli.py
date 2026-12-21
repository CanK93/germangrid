import argparse
import json
import os
from pathlib import Path
from .storage import Store
from .bootstrap import bootstrap
from .ai import AI
from .gemini import Gemini
from .pipeline import process, download

def make_parser():
    p=argparse.ArgumentParser(prog="germangrid")
    p.add_argument("--data",default=os.getenv("GERMANGRID_DATA","data/runtime"))
    sub=p.add_subparsers(dest="cmd",required=True)
    b=sub.add_parser("bootstrap"); b.add_argument("--input",default="data/bootstrap")
    r=sub.add_parser("import-register"); r.add_argument("xlsx")
    s=sub.add_parser("add-source"); s.add_argument("operator_id"); s.add_argument("year",type=int); s.add_argument("url"); s.add_argument("--official-page",default="")
    run=sub.add_parser("collect"); run.add_argument("--year",type=int,required=True)
    group=run.add_mutually_exclusive_group(required=True); group.add_argument("--operator"); group.add_argument("--all",action="store_true")
    run.add_argument("--limit",type=int); run.add_argument("--refresh-discovery",action="store_true")
    run.add_argument("--provider",choices=["gemini","openai"],default=os.getenv("GERMANGRID_PROVIDER","gemini"))
    run.add_argument("--known-only",action="store_true",help="Nur vorhandene Quellen, keine KI-Websuche")
    f=sub.add_parser("fetch"); f.add_argument("--year",type=int,required=True)
    e=sub.add_parser("export"); e.add_argument("csv")
    sub.add_parser("status")
    j=sub.add_parser("jobs"); j.add_argument("--limit",type=int,default=30)
    a=sub.add_parser("serve"); a.add_argument("--port",type=int,default=8000)
    return p

def main():
    args=make_parser().parse_args()
    store=Store(args.data)
    if args.cmd=="bootstrap": print(f"{bootstrap(store,args.input)} Registereinträge importiert")
    elif args.cmd=="import-register": print(f"{store.import_register(args.xlsx)} Registereinträge importiert")
    elif args.cmd=="add-source": store.add_source(args.operator_id,args.year,args.url,args.official_page)
    elif args.cmd=="fetch":
        for source in store.rows("SELECT * FROM sources WHERE year=?",(args.year,)):
            try:
                store.archive(source["operator_id"],args.year,source["url"],download(source["url"]))
                store.job(source["operator_id"],args.year,"downloaded",source["url"])
            except Exception as e:
                store.job(source["operator_id"],args.year,"error",f"{source['url']}: {type(e).__name__}: {e}")
    elif args.cmd=="collect":
        if args.limit is not None and args.limit<1: raise SystemExit("--limit muss positiv sein")
        operators=store.rows("SELECT * FROM operators WHERE id=? OR name=?",(args.operator,args.operator)) if args.operator else store.rows("SELECT * FROM operators ORDER BY id")
        if args.limit: operators=operators[:args.limit]
        if not operators: raise SystemExit("Keine Netzbetreiber gefunden")
        ai=Gemini() if args.provider=='gemini' else AI()
        for i,op in enumerate(operators,1):
            print(f"[{i}/{len(operators)}] {op['name']} {args.year}",flush=True)
            try: process(store,op,args.year,ai,args.refresh_discovery,known_only=args.known_only)
            except Exception as e: store.job(op["id"],args.year,"error",f"{type(e).__name__}: {e}")
        print(json.dumps(store.rows("SELECT state,COUNT(*) AS count FROM jobs WHERE year=? GROUP BY state",(args.year,)),ensure_ascii=False))
    elif args.cmd=="export": store.export(args.csv); print(Path(args.csv).resolve())
    elif args.cmd=="status":
        report={}
        for table in ("operators","sources","documents","extractions"):
            report[table]=store.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
        report["by_status"]=store.rows("SELECT status,COUNT(*) AS n FROM extractions GROUP BY status")
        report["coverage"]=store.rows("SELECT year,COUNT(DISTINCT operator_id) AS operators_with_pdf FROM documents GROUP BY year")
        print(json.dumps(report,indent=2,ensure_ascii=False))
    elif args.cmd=="jobs": print(json.dumps(store.rows("SELECT * FROM jobs ORDER BY id DESC LIMIT ?",(args.limit,)),indent=2,ensure_ascii=False))
    elif args.cmd=="serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(args.data),host="127.0.0.1",port=args.port)

if __name__=="__main__":
    main()
