"""Reproducible pilot on independently checked original 2027 tariff PDFs."""
import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from germangrid.gemini import Gemini
from germangrid.pipeline import download
from germangrid.storage import Store, REGISTER_URL
from germangrid.validation import validate

MODEL = "gemini-3.5-flash-lite"
MANIFEST = Path("data/pilot/sources.csv")


def reference_checks(result, source):
    checks = []
    for side in ("low", "high"):
        for short, kind, unit in (
            ("lp", "capacity_price", "EUR/kW/year"),
            ("ap", "energy_price", "ct/kWh"),
        ):
            values = []
            for t in result.tariffs:
                if (t.category, t.voltage, t.scenario, t.net_gross) != (
                    "rlm_annual", "MS", "applicable", "net"
                ):
                    continue
                if side == "low" and t.hours_max_exclusive != 2500:
                    continue
                if side == "high" and t.hours_min_inclusive != 2500:
                    continue
                values.extend({"value": c.value, "page": c.page} for c in t.components
                              if c.kind == kind and c.unit == unit)
            expected = float(source[f"{side}_{short}"])
            page = int(source["high_ap_page"] if side == "high" and short == "ap" else source["page"])
            checks.append({"band": side, "kind": kind, "unit": unit,
                           "expected": expected, "source_page": page, "observed": values,
                           "pass": len(values) == 1 and values[0]["value"] == expected,
                           "page_match": len(values) == 1 and values[0]["page"] == page})
    return checks


def extract_one(source):
    ai = None
    pdf = result = None
    stage = "download"
    row = {"operator_id": source["operator_id"], "name": source["name"], "url": source["url"],
           "model": MODEL, "status": "error", "reference_checks": [], "issues": [],
           "components": 0, "sha256_match": False, "api_attempts": []}
    try:
        pdf = download(source["url"])
        if not pdf.startswith(b"%PDF-"):
            raise ValueError("Keine PDF-Datei")
        row["sha256_match"] = hashlib.sha256(pdf).hexdigest() == source["sha256"]
        stage = "model"
        ai = Gemini(model=MODEL)
        ai.models = (MODEL,)  # no fallback; this pilot measures Flash-Lite only
        result = ai.extract(source["name"], int(source["year"]), pdf)
        row["components"] = sum(len(t.components) for t in result.tariffs)
        row["publication_status"] = result.publication_status
        stage = "validation"
        row["issues"] = validate(result, pdf, source["name"], int(source["year"]))
        if row["sha256_match"]:
            row["reference_checks"] = reference_checks(result, source)
            for check in row["reference_checks"]:
                if not check["pass"] or not check["page_match"]:
                    row["issues"].append(f"Referenzabweichung: MS {check['band']} {check['kind']}")
        else:
            row["issues"].append("Quelldokument geändert; Referenzwerte nicht vergleichbar")
        row["status"] = "review_required" if row["issues"] else "auto_checked"
    except Exception as exc:
        row["status"] = f"{stage}_error"
        row["error"] = f"{type(exc).__name__}: {exc}"
        if result is not None:
            row["issues"].append(row["error"])
    finally:
        if ai is not None:
            row["api_attempts"] = ai.attempts
            ai.client.close()
    return row, pdf, result


def write_report(out, rows):
    checks = [c for r in rows for c in r["reference_checks"]]
    report = {"model": MODEL, "completed": len(rows),
              "extracted": sum(r["components"] > 0 for r in rows),
              "auto_checked": sum(r["status"] == "auto_checked" for r in rows),
              "components": sum(r["components"] for r in rows),
              "reference_checks": len(checks), "reference_passes": sum(c["pass"] for c in checks),
              "reference_page_passes": sum(c["page_match"] for c in checks),
              "operators": rows}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["operator_id", "name", "status", "publication_status", "components",
              "sha256_match", "checks", "passes", "issues", "error", "url"]
    with (out / "summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row | {"checks": len(row["reference_checks"]),
                                   "passes": sum(c["pass"] for c in row["reference_checks"]),
                                   "issues": " | ".join(row["issues"])})
    return report


def main():
    out = Path("results")
    out.mkdir(exist_ok=True)
    store = Store(out / "runtime")
    with MANIFEST.open(newline="", encoding="utf-8") as file:
        sources = list(csv.DictReader(file))
    rows = []
    # Bound concurrent requests; keep independent operator results on partial failures.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(extract_one, s): s for s in sources}
        for future in as_completed(futures):
            source = futures[future]
            oid, year = source["operator_id"], int(source["year"])
            row, pdf, result = future.result()
            store.db.execute("INSERT OR IGNORE INTO operators VALUES(?,?,?,?,?)",
                             (oid, source["name"], source["network_no"], int(source["registry_year"]), REGISTER_URL))
            store.db.commit()
            store.add_source(oid, year, source["url"], source["official_page"])
            try:
                if pdf is not None and pdf.startswith(b"%PDF-"):
                    docid = store.archive(oid, year, source["url"], pdf)
                    if result is not None:
                        store.save_extraction(docid, result, MODEL, row["issues"])
            except Exception as exc:
                row["status"] = "storage_error"
                row["error"] = f"{type(exc).__name__}: {exc}"
            store.job(oid, year, row["status"], row.get("error", source["url"]))
            rows.append(row)
            report = write_report(out, rows)
            store.export(out / "netzentgelte.csv")
            print(json.dumps({k: v for k, v in row.items() if k != "issues"}, ensure_ascii=False), flush=True)
    store.db.close()
    print(json.dumps({k: v for k, v in report.items() if k != "operators"}, ensure_ascii=False), flush=True)
    if report["auto_checked"] != len(sources):
        raise SystemExit("Pilot nicht vollständig automatisch geprüft; Ergebnisse und Abweichungen im Artifact.")


if __name__ == "__main__":
    main()
