import json
from fastapi import FastAPI, Query, HTTPException
from .storage import Store

def create_app(root):
    app=FastAPI(title="GermanGrid",version="0.1.0")
    def query(sql,args=()):
        store=Store(root)
        try: return store.rows(sql,args)
        finally: store.db.close()
    @app.get("/operators")
    def operators(q: str="", limit: int=Query(100,ge=1,le=1000),offset: int=Query(0,ge=0)):
        return query("SELECT * FROM operators WHERE name LIKE ? ORDER BY name LIMIT ? OFFSET ?",("%"+q+"%",limit,offset))
    @app.get("/operators/{operator_id}/tariffs")
    def tariffs(operator_id:str,year:int):
        if not query("SELECT id FROM operators WHERE id=?",(operator_id,)): raise HTTPException(404,"Unknown operator")
        rows=query("""SELECT e.status,e.payload,e.issues,e.model,e.created_at,d.url,d.sha256,d.fetched_at
          FROM extractions e JOIN documents d ON e.document_id=d.id WHERE d.operator_id=? AND d.year=?
          AND e.id=(SELECT MAX(e2.id) FROM extractions e2 WHERE e2.document_id=e.document_id)""",(operator_id,year))
        return [{**r,"payload":json.loads(r["payload"]),"issues":json.loads(r["issues"])} for r in rows]
    @app.get("/coverage")
    def coverage():
        return query("SELECT year,COUNT(DISTINCT operator_id) AS operators_with_pdf,COUNT(*) AS documents FROM documents GROUP BY year")
    return app
