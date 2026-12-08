"""Human-approved, deal-scoped product names with an immutable approval trail."""
import json
from datetime import datetime,timezone
from fastapi import HTTPException,Request
from fastapi.responses import FileResponse
from pathlib import Path
from pydantic import BaseModel

class AliasChange(BaseModel):
    task_id:str
    agent:str
    source_name:str
    source_size:str=''
    target_name:str
    target_size:str=''

class DocumentAliases:
    def __init__(self,store):
        self.store=store
        with store.lock:
            store.db.execute('CREATE TABLE IF NOT EXISTS document_alias(deal_id TEXT,source_key TEXT,target_key TEXT,source_name TEXT,target_name TEXT,actor TEXT,at TEXT,PRIMARY KEY(deal_id,source_key))')
            store.db.execute('CREATE TABLE IF NOT EXISTS document_alias_history(deal_id TEXT,source_key TEXT,target_key TEXT,actor TEXT,at TEXT)')
            store.db.commit()

    @staticmethod
    def key(name,size=''):
        from delivery_docs import norm
        return json.dumps([norm(name),norm(size)],ensure_ascii=False)

    def rows(self,deal_id):
        return [dict(zip(('source_key','target_key','source_name','target_name','actor','at'),row)) for row in self.store.db.execute(
            'SELECT source_key,target_key,source_name,target_name,actor,at FROM document_alias WHERE deal_id=? ORDER BY source_key',(deal_id,))]

    def mappings(self,deal_id):
        return {tuple(json.loads(r['source_key'])):tuple(json.loads(r['target_key'])) for r in self.rows(deal_id)}

    def save(self,deal_id,change,actor):
        source,target=self.key(change.source_name,change.source_size),self.key(change.target_name,change.target_size)
        at=datetime.now(timezone.utc).isoformat()
        with self.store.lock:
            self.store.db.execute('INSERT INTO document_alias VALUES(?,?,?,?,?,?,?) ON CONFLICT(deal_id,source_key) DO UPDATE SET target_key=excluded.target_key,target_name=excluded.target_name,actor=excluded.actor,at=excluded.at',
                (deal_id,source,target,change.source_name,change.target_name,actor,at))
            self.store.db.execute('INSERT INTO document_alias_history VALUES(?,?,?,?,?)',(deal_id,source,target,actor,at))
            self.store.db.commit()

def configure_aliases(app,engine,reviewer,check_agent):
    def task(request,task_id,agent):
        from engine import step_of
        from core_context import can_see_task
        check_agent(request,agent)
        row=engine.store.task_row(task_id)
        if not row or not can_see_task(engine,task_id) or row[4]!='yulia' or agent!='zakupka' or (step_of(row) or {}).get('document_review')!='invoice_spec':
            raise HTTPException(404,'Задача сверки не найдена')
        return row
    def tables(deal_id):
        loaded=reviewer.saved(deal_id,'factory_scans')
        invoice=reviewer.waybill(loaded) if loaded else None
        spec=reviewer.saved(deal_id,'spec_final')
        return (invoice or {}).get('items',[]),((spec or {}).get('summary') or {}).get('items',[])
    @app.get('/document-aliases',include_in_schema=False)
    def page(request:Request,task_id:str,agent:str):
        task(request,task_id,agent)
        return FileResponse(Path(__file__).with_name('static')/'document-aliases.html')
    @app.get('/api/document-aliases')
    def data(request:Request,task_id:str,agent:str):
        row=task(request,task_id,agent)
        left,right=tables(row[1])
        return {'source':left,'target':right,'items':reviewer.aliases.rows(row[1])}
    @app.post('/api/document-aliases')
    def save(change:AliasChange,request:Request):
        row=task(request,change.task_id,change.agent)
        left,right=tables(row[1])
        match=lambda rows,n,s:any(reviewer.aliases.key(r.get('name'),r.get('size'))==reviewer.aliases.key(n,s) for r in rows)
        if not match(left,change.source_name,change.source_size) or not match(right,change.target_name,change.target_size):
            raise HTTPException(409,'Позиции документов изменились. Обновите список.')
        reviewer.aliases.save(row[1],change,request.state.user)
        engine.store.log(row[1],'document_alias',f"{request.state.user}: «{change.source_name}» соответствует «{change.target_name}»")
        return {'report':reviewer.review_task(change.task_id,row[1])}
