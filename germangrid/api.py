"""Lese-API auf der erzeugten SQLite-Datenbank."""
import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query


def create_app(database):
    app = FastAPI(title="GermanGrid", version="2.0.0")
    uri = Path(database).resolve().as_uri() + "?mode=ro"

    def query(sql, args=()):
        db = sqlite3.connect(uri, uri=True)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()

    @app.get("/operators")
    def operators(q: str = "", limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return query("SELECT * FROM operators WHERE name LIKE ? ORDER BY name LIMIT ? OFFSET ?", (f"%{q}%", limit, offset))

    @app.get("/tariffs")
    def tariffs(year: int, voltage: str | None = None, checked_only: bool = False,
                limit: int = Query(1000, ge=1, le=10000), offset: int = Query(0, ge=0)):
        """Kerntarife aller Betreiber."""
        return query("""SELECT * FROM core WHERE year=? AND (? IS NULL OR voltage=?) AND (NOT ? OR quality='auto_checked')
                        ORDER BY operator, area, voltage LIMIT ? OFFSET ?""",
                     (year, voltage, voltage, checked_only, limit, offset))

    @app.get("/operators/{operator_id}/tariffs")
    def operator_tariffs(operator_id: str, year: int):
        """Kerntarife, sämtliche Einzelpreise mit Belegseite und Prüfergebnisse eines Betreibers."""
        if not query("SELECT 1 FROM operators WHERE operator_id=?", (operator_id,)):
            raise HTTPException(404, "Unbekannter Netzbetreiber")
        key = (operator_id, year)
        documents = query("SELECT * FROM documents WHERE operator_id=? AND year=?", key)
        return {"core": query("SELECT * FROM core WHERE operator_id=? AND year=?", key),
                "prices": query("SELECT * FROM prices WHERE operator_id=? AND year=?", key),
                "windows": query("SELECT * FROM windows WHERE operator_id=? AND year=?", key),
                "documents": [d | {"issues": json.loads(d["issues"])} for d in documents]}

    @app.get("/coverage")
    def coverage(year: int):
        states = query("SELECT status AS state, COUNT(DISTINCT operator_id) AS operators FROM documents WHERE year=? GROUP BY status", (year,))
        access = query("SELECT state, COUNT(DISTINCT operator_id) AS operators FROM acquisition WHERE year=? GROUP BY state", (year,))
        total = query("SELECT COUNT(*) AS n FROM operators")[0]["n"]
        return {"operators": total, "extraction": states, "acquisition": access}
    return app
