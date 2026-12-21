import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
import openpyxl
import pymupdf

REGISTER_URL = "https://www.netzentgelttransparenz.de/990270"

def now():
    return datetime.now(timezone.utc).isoformat()

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "germangrid.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS operators(id TEXT PRIMARY KEY, name TEXT NOT NULL, network_no TEXT, registry_year INT, source TEXT);
        CREATE TABLE IF NOT EXISTS sources(operator_id TEXT REFERENCES operators(id), year INT, url TEXT, official_page TEXT, PRIMARY KEY(operator_id,year,url));
        CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY, operator_id TEXT REFERENCES operators(id), year INT, url TEXT, sha256 TEXT, path TEXT, pages INT, fetched_at TEXT);
        CREATE TABLE IF NOT EXISTS extractions(id INTEGER PRIMARY KEY, document_id TEXT REFERENCES documents(id), model TEXT, created_at TEXT, status TEXT, payload TEXT, issues TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, operator_id TEXT REFERENCES operators(id), year INT, state TEXT, detail TEXT, created_at TEXT);
        """)
    def rows(self, query, args=()):
        return [dict(row) for row in self.db.execute(query,args)]
    def import_register(self, path):
        sheet = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = list(sheet.values)
        if rows[2][:3] != ("Unternehmen", "Betriebs-Nr.", "Netznr."):
            raise ValueError("Unbekanntes Registerformat")
        count = 0
        for row in rows[4:]:
            if isinstance(row[1],int) and isinstance(row[6],int):
                self.db.execute("INSERT INTO operators VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, network_no=excluded.network_no, registry_year=excluded.registry_year, source=excluded.source",
                    (str(row[1]),row[0],str(row[2]),row[6],REGISTER_URL))
                count += 1
        self.db.commit()
        return count
    def add_source(self, operator_id,year,url,official_page):
        self.db.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,?)",(operator_id,year,url,official_page))
        self.db.commit()
    def archive(self, operator_id, year, url, data):
        if not data.startswith(b"%PDF-"):
            raise ValueError("Datei ist kein PDF")
        with pymupdf.open(stream=data,filetype="pdf") as doc:
            pages=len(doc)
            if pages == 0 or doc.needs_pass: raise ValueError("PDF leer oder verschlüsselt")
        sha=hashlib.sha256(data).hexdigest()
        doc_id=hashlib.sha256(f"{operator_id}|{year}|{url}|{sha}".encode()).hexdigest()
        path=Path("documents") / f"{sha}.pdf"
        (self.root/path).parent.mkdir(exist_ok=True)
        if not (self.root/path).exists(): (self.root/path).write_bytes(data)
        self.db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?,?,?,?)",(doc_id,operator_id,year,url,sha,str(path),pages,now()))
        self.db.commit()
        return doc_id
    def save_extraction(self, doc_id, result, model, issues, manual=False):
        status="review_required" if issues else ("reference_partial" if manual else "auto_checked")
        self.db.execute("INSERT INTO extractions(document_id,model,created_at,status,payload,issues) VALUES(?,?,?,?,?,?)",
            (doc_id, model, now(), status, result.model_dump_json(), json.dumps(issues, ensure_ascii=False)))
        self.db.commit()
        return status
    def job(self, operator_id, year,state,detail):
        self.db.execute("INSERT INTO jobs(operator_id,year,state,detail,created_at) VALUES(?,?,?,?,?)",(operator_id,year,state,detail,now()))
        self.db.commit()
    def export(self, path):
        rows=self.rows("""SELECT e.*,d.operator_id,d.year,d.url,d.sha256,o.name,d.fetched_at FROM extractions e
          JOIN documents d ON d.id=e.document_id JOIN operators o ON o.id=d.operator_id
          WHERE e.id=(SELECT MAX(e2.id) FROM extractions e2 WHERE e2.document_id=e.document_id)
          ORDER BY o.name,d.year,e.id""")
        fields="operator_id name year status publication_status valid_from valid_until category area voltage conditions hours_min_inclusive hours_max_exclusive scenario net_gross kind value unit page original_value original_label source_url sha256 fetched_at model issues".split()
        with open(path,"w",newline="",encoding="utf-8-sig") as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
            for row in rows:
                payload=json.loads(row["payload"])
                common={k:row[k] for k in ("operator_id","name","year","status","sha256","fetched_at","model","issues")}
                common.update({k:payload[k] for k in ("publication_status","valid_from","valid_until")},source_url=row["url"])
                for tariff in payload["tariffs"]:
                    for component in tariff["components"]:
                        writer.writerow(common | {k:v for k,v in tariff.items() if k!="components"} | component)
