import os
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
import psycopg
from fastapi import HTTPException
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from service_postgres import PostgresServiceClient
from service import StatusChange

@unittest.skipUnless(os.getenv('SERVICE_TEST_DATABASE_URL'),'Set SERVICE_TEST_DATABASE_URL to an EMPTY dedicated *_test database')
class NativePostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn=os.environ['SERVICE_TEST_DATABASE_URL']
        with psycopg.connect(cls.dsn) as db:
            name=db.execute('SELECT current_database()').fetchone()[0]
            if not name.endswith('_test'):raise RuntimeError('Refusing a non-test database')
            if db.execute("SELECT to_regclass('public.requests')").fetchone()[0]:raise RuntimeError('Test database must be empty')
            db.execute(Path(__file__).with_name('fixtures').joinpath('service_postgres.sql').read_text(encoding='utf-8-sig'),prepare=False)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.client=PostgresServiceClient(self.dsn,self.tmp.name)
        self.cid,self.aid,self.rid=map(str,[uuid4(),uuid4(),uuid4()])
        with psycopg.connect(self.dsn) as db:
            db.execute('INSERT INTO complexes(id,name,product) VALUES(%s,%s,%s)',[self.cid,'ЖК тест','door'])
            db.execute('INSERT INTO apartments(id,complex_id,number) VALUES(%s,%s,%s)',[self.aid,self.cid,'12'])
        self.row=self.client.call('POST','requests',body={'id':self.rid,'complex_id':self.cid,'apartment_id':self.aid,'product':'door','type':'warranty','status':'open','problem':"Дверь O'Reilly"})[0]
    def test_real_types_relations_and_pagination(self):
        row=self.client.get(self.rid)
        self.assertEqual(row['complex']['name'],'ЖК тест')
        self.assertEqual(row['apartment']['number'],'12')
        self.assertIsInstance(row['updated_at'],str)
        full=self.client.call('GET','requests',params={'select':'*,complex:complexes(name)','id':'eq.'+self.rid})[0]
        self.assertEqual(full['problem'],self.row['problem'])
        self.assertEqual(full['complex'],{'name':'ЖК тест'})
        self.assertEqual(self.client.count({'id':'eq.'+self.rid}),1)
        self.assertEqual(self.client.call('GET','requests',params={'id':'eq.'+self.rid,'offset':'1','limit':'1'}),[])
    def test_bound_values_and_identifier_whitelist(self):
        attack="x' OR true; DROP TABLE requests; --"
        self.assertEqual(self.client.call('GET','requests',params={'problem':'eq.'+attack}),[])
        for table,params in [('requests; DROP TABLE requests',{}),('requests',{'select':'id);DROP TABLE requests;--'}),('requests',{'order':'id.desc;DROP TABLE requests'})]:
            with self.assertRaises(HTTPException):self.client.call('GET',table,params=params)
        self.assertEqual(self.client.count({'id':'eq.'+self.rid}),1)
    def test_cas_does_not_overwrite_newer_edit(self):
        old=self.row['updated_at'];params={'id':'eq.'+self.rid,'updated_at':'eq.'+old}
        changed=self.client.call('PATCH','requests',params=params,body={'problem':'Обновлено'})
        self.assertEqual(len(changed),1)
        self.assertNotEqual(changed[0]['updated_at'],old)
        self.assertEqual(self.client.call('PATCH','requests',params=params,body={'problem':'Устарело'}),[])
        with self.assertRaises(HTTPException):self.client.call('PATCH','requests',body={'problem':'Все записи'})
    def test_native_foreign_keys_and_parent_guard_are_preserved(self):
        with self.assertRaises(HTTPException):self.client.call('POST','requests',body={'id':str(uuid4()),'complex_id':self.cid,'apartment_id':str(uuid4()),'product':'door','type':'warranty'})
        with self.assertRaises(HTTPException):self.client.call('POST','requests',body={'id':str(uuid4()),'complex_id':self.cid,'apartment_id':self.aid,'product':'lock','type':'warranty'})
        self.assertEqual(self.client.get(self.rid)['product'],'door')
    def test_array_history_file_roundtrip_and_close(self):
        data=b'\xff\xd8\xff'+b'\x00'*20
        key=self.cid+'/'+self.rid+'/after/'+str(uuid4())+'.jpg'
        self.client.storage('POST','object/request-media/'+key,content=data)
        self.assertEqual(self.client.file(key).read_bytes(),data)
        event=self.client.call('POST','request_history',body={'request_id':self.rid,'kind':'comment','body':'Готово','media_paths':[key],'media_kinds':['photo']})[0]
        self.assertEqual(event['media_paths'],[key])
        closed=self.client.change_status(self.rid,StatusChange(status='closed',expected_updated_at=self.row['updated_at']),'chief')
        self.assertEqual(closed['status'],'closed')
        self.assertEqual(closed['closed_by'],'chief')
    def test_in_and_not_in_filters_and_read_only_catalog(self):
        self.assertEqual(self.client.count({'id':'in.('+self.rid+')','status':'not.in.(closed,cancelled)'}),1)
        self.assertEqual(self.client.count({'id':'eq.'+self.rid,'and':'(status.eq.closed)'}),0)
        with self.assertRaises(HTTPException):self.client.call('POST','profiles',body={'id':str(uuid4())})
