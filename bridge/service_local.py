"""EntryX-owned service records. Does not migrate or modify any DoorApp database."""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from uuid import uuid4,uuid5,NAMESPACE_URL
from fastapi import HTTPException

TABLES={'requests','profiles','complexes','apartments','request_history','media'}

class LocalServiceClient:
    configured=True
    is_local=True
    url=''
    def __init__(self,path,files):
        self.path,self.files=Path(path),Path(files)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS service_source_records(kind TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(kind,id))')
        for name in ('Дмитрий','Александр'):
            identifier=str(uuid5(NAMESPACE_URL,'entryx-service-installer:'+name))
            if not self.call('GET','profiles',params={'id':'eq.'+identifier}):
                self.call('POST','profiles',body={'id':identifier,'full_name':name,'role':'installer'})

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=20)
        try:
            with db:yield db
        finally:db.close()

    def _matches(self,row,params):
        for field,expression in params.items():
            if field in {'select','order','limit','offset'}:continue
            if field=='and':
                for clause in expression.strip('()').split(','):
                    key,op,value=clause.split('.',2)
                    if not self._matches(row,{key:op+'.'+value}):return False
                continue
            if expression.startswith('not.in.'):
                if str(row.get(field)) in expression[7:].strip('()').split(','):return False
            elif expression.startswith('in.'):
                if str(row.get(field)) not in expression[3:].strip('()').split(','):return False
            else:
                op,value=expression.split('.',1)
                actual=str(row.get(field) or '')
                if op=='is' and value=='null':
                    if row.get(field) is not None:return False
                    continue
                if op=='eq' and actual!=value:return False
                if op=='neq' and actual==value:return False
                if op=='gte' and actual<value:return False
                if op=='lte' and actual>value:return False
                if op not in {'eq','neq','gte','lte'}:raise HTTPException(422,'Неподдерживаемый фильтр источника')
        return True

    @staticmethod
    def _projection(row,select):
        if not select or select=='*':return row
        fields=re.split(r',(?=(?:[^()]*\([^()]*\))*[^()]*$)',select)
        return {**(row if '*' in fields else {}), **{field.split(':')[0]:row.get(field.split(':')[0]) for field in fields if field!='*'}}

    def call(self,method,table,*,params=None,body=None):
        if table not in TABLES:raise HTTPException(422,'Неизвестный раздел источника')
        params=params or {}
        with self.connect() as db:
            if method!='GET':db.execute('BEGIN IMMEDIATE')
            all_rows=[json.loads(r[0]) for r in db.execute('SELECT body FROM service_source_records WHERE kind=?',(table,))]
            rows=[r for r in all_rows if self._matches(r,params)]
            if method=='POST':
                row=dict(body or {})
                row['id']=str(row.get('id') or uuid4())
                existing=next((r for r in all_rows if r['id']==row['id']),None)
                if existing:
                    if any(existing.get(k)!=v for k,v in row.items()):raise HTTPException(409,'Запись с этим идентификатором уже существует')
                    return [existing]
                row.setdefault('created_at',datetime.now(timezone.utc).isoformat())
                row.setdefault('updated_at',row['created_at'])
                db.execute('INSERT INTO service_source_records VALUES(?,?,?)',(table,row['id'],json.dumps(row,ensure_ascii=False)))
                return [row]
            if method=='PATCH':
                updated=[]
                for old in rows:
                    row={**old,**(body or {})}
                    db.execute('UPDATE service_source_records SET body=? WHERE kind=? AND id=?',(json.dumps(row,ensure_ascii=False),table,old['id']))
                    updated.append(row)
                return updated
            if method!='GET':raise HTTPException(405,'Источник поддерживает чтение, создание и изменение записей')
            for part in reversed(params.get('order','created_at.desc,id.desc').split(',')):
                key,_,direction=part.partition('.')
                rows.sort(key=lambda r:str(r.get(key) or ''),reverse=direction=='desc')
            offset,limit=int(params.get('offset',0)),int(params.get('limit',10000))
            if offset<0 or limit<0:raise HTTPException(422,'Неверная страница')
            rows=rows[offset:offset+limit]
            if table=='requests':
                for row in rows:
                    for alias,target,key in [('complex','complexes','complex_id'),('apartment','apartments','apartment_id')]:
                        linked=db.execute('SELECT body FROM service_source_records WHERE kind=? AND id=?',(target,row.get(key,''))).fetchone()
                        row[alias]=json.loads(linked[0]) if linked else None
            return [self._projection(r,params.get('select')) for r in rows]

    def count(self,params):
        return len(self.call('GET','requests',params={**params,'limit':'1000000','select':'id'}))

    def get(self,request_id):
        rows=self.call('GET','requests',params={'id':'eq.'+str(request_id)})
        if not rows:raise HTTPException(404,'Заявка не найдена')
        return rows[0]

    def change_status(self,request_id,change,login):
        row=self.get(request_id)
        if row['updated_at']!=change.expected_updated_at:raise HTTPException(409,'Заявка уже изменилась. Обновите карточку.')
        if row['status']==change.status:return row
        at=datetime.now(timezone.utc).isoformat()
        body={'status':change.status,'updated_at':at,'closed_at':at[:10] if change.status=='closed' else None,'closed_by':login if change.status=='closed' else None}
        rows=self.call('PATCH','requests',params={'id':'eq.'+str(request_id),'updated_at':'eq.'+row['updated_at']},body=body)
        if not rows:raise HTTPException(409,'Заявка изменилась')
        self.call('POST','request_history',body={'request_id':str(request_id),'kind':'status','body':'Статус: '+change.status,'actor_name':login})
        return rows[0]

    def file(self,path):
        target=(self.files/path).resolve()
        if not target.is_relative_to(self.files.resolve()) or '..' in Path(path).parts:raise HTTPException(422,'Некорректный путь файла')
        return target

    def storage(self,method,path,*,body=None,content=None,headers=None):
        if method=='POST' and path.startswith('object/request-media/'):
            from urllib.parse import unquote
            target=self.file(unquote(path.removeprefix('object/request-media/')))
            target.parent.mkdir(parents=True,exist_ok=True)
            try:
                with target.open('xb') as f:f.write(content or b'')
            except FileExistsError:raise HTTPException(409,'Файл уже существует') from None
            return {'saved':True}
        if method=='DELETE' and path=='object/request-media':
            for item in (body or {}).get('prefixes',[]):self.file(item).unlink(missing_ok=True)
            return {}
        raise HTTPException(422,'Файл открывается через карточку заявки')
