"""Download official inputs on demand instead of committing third-party PDFs."""
import csv
from pathlib import Path
from germangrid.bootstrap import URLS
from germangrid.storage import REGISTER_URL
from germangrid.pipeline import download

def main():
    base=Path("data/bootstrap")
    base.mkdir(parents=True,exist_ok=True)
    sources=[("germangrid-register.xlsx",REGISTER_URL)]
    sources += [(f"netze-bw-{year}.pdf",url) for year,url in URLS.items()]
    for row in csv.DictReader((base/"sources.csv").open(encoding="utf-8")):
        if row["filename"]!="bayernwerk-2027.pdf": sources.append((row["filename"],row["url"]))
    for filename,url in sources:
        p=base/filename
        if p.exists(): continue
        data=download(url)
        if filename.endswith(".pdf") and not data.startswith(b"%PDF-"): raise ValueError(f"{filename}: kein PDF")
        if filename.endswith(".xlsx") and not data.startswith(b"PK"): raise ValueError(f"{filename}: keine XLSX")
        p.write_bytes(data)
        print(filename,len(data))

if __name__=="__main__": main()
