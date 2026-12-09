"""Native PostgreSQL adapter for the service's narrow record interface.
No REST/Data API, Supabase client or cloud storage is used in this mode.
Identifiers come from a fixed table list and introspected columns; values are bound.
"""
from datetime import datetime,timezone,timedelta
from threading import RLock
import re
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from fastapi import HTTPException
from service_files import PrivateFiles

TABLES={'requests','profiles','complexes','apartments','request_history','media'}
RELATIONS={'complex':('complexes','complex_id'),'apartment':('apartments','apartment_id')}

class PostgresServiceClient:
    is_local=False
    has_local_files=True
    source_name='entryx'
    url=''
    def __init__(self,dsn,files):
        if not dsn:raise ValueError('SERVICE_DATABASE_URL is required for SERVICE_SOURCE=postgres')
        self.dsn=dsn;self.store=PrivateFiles(files);self.columns={};self.lock=RLock()

    @property
    def configured(self):return bool(self.dsn)

    def connect(self):
        return psycopg.connect(self.dsn,connect_timeout=5,options='-c statement_timeout=20000 -c lock_timeout=5000',application_name='entryx-service')

    def _columns(self,db,table):
        if table not in TABLES:raise HTTPException(422,'Неизвестный раздел источника')
        with self.lock:
            if table not in self.columns:
                self.columns[table]=dict(db.execute("SELECT column_name,udt_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",[table]).fetchall())
        return self.columns[table]

    def column(self,db,table,name,alias='t'):
        if name not in self._columns(db,table):raise HTTPException(422,'Неизвестное поле источника')
        return sql.Identifier(alias,name)

    def projection(self,db,table,select):
        if select=='*':return sql.SQL('to_jsonb(t)')
        parts=re.split(r',(?=(?:[^()]*\([^()]*\))*[^()]*$)',select)
        wildcard='*' in parts
        values=[]
        for part in parts:
            if part=='*':continue
            if not part:raise HTTPException(422,'Неверный список полей')
            relation=re.fullmatch(r'(complex|apartment):(complexes|apartments)\(([A-Za-z_,]+)\)',part)
            if relation:
                alias,target,selected=relation.groups()
                if table!='requests' or RELATIONS[alias][0]!=target:raise HTTPException(422,'Неизвестная связь')
                nested=[]
                for name in selected.split(','):
                    nested.extend([sql.Literal(name),self.column(db,target,name,'r')])
                expr=sql.SQL('(SELECT jsonb_build_object({}) FROM public.{} r WHERE r.id={})').format(
                    sql.SQL(',').join(nested),sql.Identifier(target),self.column(db,table,RELATIONS[alias][1]))
                values.extend([sql.Literal(alias),expr])
            else:values.extend([sql.Literal(part),self.column(db,table,part)])
        result=sql.SQL('jsonb_build_object({})').format(sql.SQL(',').join(values))
        return sql.SQL('to_jsonb(t) || {}').format(result) if wildcard else result

    def where(self,db,table,params):
        clauses=[];values=[]
        def condition(field,expression):
            column=self.column(db,table,field)
            if expression=='is.null':return sql.SQL('{} IS NULL').format(column)
            neg=expression.startswith('not.in.')
            if neg or expression.startswith('in.'):
                items=expression[7:] if neg else expression[3:]
                if not items.startswith('(') or not items.endswith(')'):raise HTTPException(422,'Неверный фильтр списка')
                items=items[1:-1].split(',') if items[1:-1] else []
                if len(items)>1000:raise HTTPException(422,'Слишком длинный фильтр')
                if not items:return sql.SQL('TRUE' if neg else 'FALSE')
                values.extend(items)
                return sql.SQL('{} {} ({})').format(column,sql.SQL('NOT IN' if neg else 'IN'),sql.SQL(',').join(sql.Placeholder() for _ in items))
            op,sep,value=expression.partition('.')
            operator={'eq':'=','neq':'<>','gte':'>=','lte':'<='}.get(op)
            if not sep or not operator:raise HTTPException(422,'Неверный фильтр')
            values.append(value)
            return sql.SQL('{} {} %s').format(column,sql.SQL(operator))
        for field,expression in params.items():
            if field in {'select','order','limit','offset'}:continue
            if field=='and':
                if not expression.startswith('(') or not expression.endswith(')'):raise HTTPException(422,'Неверный фильтр')
                for term in expression[1:-1].split(','):
                    name,sep,rest=term.partition('.')
                    if not sep:raise HTTPException(422,'Неверный фильтр')
                    clauses.append(condition(name,rest))
            else:clauses.append(condition(field,expression))
        return sql.SQL(' AND ').join(clauses) if clauses else sql.SQL('TRUE'),values

    def order(self,db,table,value):
        parts=[]
        for part in value.split(','):
            name,_,direction=part.partition('.')
            if direction not in {'asc','desc',''}:raise HTTPException(422,'Неверная сортировка')
            parts.append(sql.SQL('{} {} NULLS LAST').format(self.column(db,table,name),sql.SQL('DESC' if direction=='desc' else 'ASC')))
        return sql.SQL(',').join(parts)

    @staticmethod
    def failure(error):
        if isinstance(error,(psycopg.errors.UniqueViolation,psycopg.errors.ForeignKeyViolation,psycopg.errors.CheckViolation,psycopg.errors.RaiseException)):
            return HTTPException(409,'Нарушена связь данных или запись уже существует')
        if isinstance(error,psycopg.DataError):return HTTPException(422,'Неверный формат данных')
        return HTTPException(503,'База сервиса временно недоступна')

    def call(self,method,table,*,params=None,body=None):
        params=params or {}
        if method not in {'GET','POST','PATCH'}:raise HTTPException(405,'Операция источника не поддерживается')
        try:
            with self.connect() as db:
                columns=self._columns(db,table)
                projection=self.projection(db,table,params.get('select','*'))
                where,values=self.where(db,table,params)
                if method=='GET':
                    limit,offset=int(params.get('limit',1000)),int(params.get('offset',0))
                    if not 0<=limit<=1000000 or not 0<=offset<=1000000:raise HTTPException(422,'Неверная страница')
                    query=sql.SQL('SELECT {} FROM public.{} t WHERE {} ORDER BY {} LIMIT %s OFFSET %s').format(
                        projection,sql.Identifier(table),where,self.order(db,table,params.get('order','created_at.desc,id.desc')))
                    return [r[0] for r in db.execute(query,[*values,limit,offset])]
                if table not in {'requests','apartments','media','request_history'}:
                    raise HTTPException(403,'Этот справочник доступен только для чтения')
                if not isinstance(body,dict) or not body or not all(k in columns for k in body):raise HTTPException(422,'Неизвестные поля записи')
                names=list(body)
                data=[Jsonb(body[k]) if columns[k] in {'json','jsonb'} and body[k] is not None else body[k] for k in names]
                if method=='POST':
                    mutation=sql.SQL('INSERT INTO public.{} ({}) VALUES ({}) RETURNING *').format(sql.Identifier(table),sql.SQL(',').join(sql.Identifier(k) for k in names),sql.SQL(',').join(sql.Placeholder() for _ in names))
                else:
                    if not any(k not in {'select','order','limit','offset'} for k in params):raise HTTPException(422,'Изменение без фильтра запрещено')
                    assignments=sql.SQL(',').join(sql.SQL('{}=%s').format(sql.Identifier(k)) for k in names)
                    mutation=sql.SQL('UPDATE public.{} t SET {} WHERE {} RETURNING t.*').format(sql.Identifier(table),assignments,where)
                    data+=values
                query=sql.SQL('WITH changed AS ({}) SELECT {} FROM changed t').format(mutation,projection)
                return [r[0] for r in db.execute(query,data)]
        except psycopg.Error as error:raise self.failure(error) from None
        except (ValueError,TypeError):raise HTTPException(422,'Неверные параметры источника') from None

    def count(self,params):
        try:
            with self.connect() as db:
                where,values=self.where(db,'requests',params)
                return db.execute(sql.SQL('SELECT count(*) FROM public.requests t WHERE {}').format(where),values).fetchone()[0]
        except psycopg.Error as error:raise self.failure(error) from None

    def get(self,request_id):
        from service import DETAIL_FIELDS
        rows=self.call('GET','requests',params={'id':'eq.'+str(request_id),'select':DETAIL_FIELDS,'limit':'1'})
        if not rows:raise HTTPException(404,'Заявка не найдена')
        return rows[0]

    def change_status(self,request_id,change,login):
        # Keep the existing status/CAS contract. PostgreSQL triggers write the audit trail.
        from service import ServiceClient
        return ServiceClient.change_status(self,request_id,change,login)

    def file(self,path):return self.store.path('request-media',path)
    def storage(self,*args,**kwargs):return self.store.storage(*args,**kwargs)
