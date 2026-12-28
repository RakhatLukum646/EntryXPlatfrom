import json
import sqlite3
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import os
import unittest
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from unittest.mock import patch
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discussions import configure_discussions
from push_store import PushStore

BASE = '/api/discussions'


def demo(path):
    app = FastAPI()
    users = {k:dict(account_id=k,name=v,agents=['manager'],roles=['manager'])
             for k,v in zip('abcd',['Данил','Юлия','Женя','Чужой'])}
    app.state.discussion_users=users
    allowed = set('abc')
    accounts = SimpleNamespace(visible_deal=lambda deal,login:deal=='deal' and login in allowed,
                               visible=lambda task,login:login=='a')
    auth = SimpleNamespace(users=users,accounts=accounts)
    store = SimpleNamespace(deal=lambda key: ('st',0,None),db=sqlite3.connect(':memory:',check_same_thread=False),lock=threading.Lock())
    store.db.execute('CREATE TABLE task(id,deal_id,stage,card,spec,done)')
    store.db.execute('INSERT INTO task VALUES(?,?,?,?,?,0)',('task','deal','st','card',
                     json.dumps(dict(id='P1',title='Спецификация'))))
    push = SimpleNamespace(wake=lambda:None,store=PushStore(path/'push.db'))
    for k in users:
        push.store.register('device'+k,'token'+k,'manager',k)
    @app.middleware('http')
    async def login(request: Request,call_next):
        request.state.user=request.headers.get('user','a')
        request.state.agents=['manager']
        return await call_next(request)
    db=configure_discussions(app,SimpleNamespace(store=store),{'opportunities':{'name':'ЖК Дарын'}},
                              auth,path/'bridge.db',path/'files',push)
    return app,db,push,allowed,store


@contextmanager
def setup(tmp_path):
    app,db,push,allowed,store=demo(tmp_path)
    with TestClient(app) as client:
        def send(user,action,status=200,file=None,**body):
            body.setdefault('nonce',uuid4().hex)
            response=client.post(BASE,data={'data':json.dumps(dict(action=action,**body))},
                headers={'user':user,'x-entryx':'discussion'},files={'file':('test.pdf',file)} if file else None)
            assert response.status_code==status,response.text
            return response.json().get('id')
        def get(user,path='',status=200):
            r=client.get(BASE+path,headers={'user':user})
            assert r.status_code==status,r.text
            return r.json() if 'json' in r.headers['content-type'] else r.content
        yield send,get,push,allowed,store
    store.db.close()


def check_access_history_and_versions(setup):
    send,get,push,allowed,store=setup
    assert set(get('a','/task/task')['people'])==set('abcd')
    send('b','open',403,task='task',text='x')
    send('a','open',422,task='task',text='x',add=['unknown'])
    rid=send('a','open',task='task',text='hello',add=['b'],nonce='start',file=b'first')
    assert send('a','open',task='task',text='hello',nonce='start')==rid
    send('a','open',409,task='task',text='duplicate')
    assert get('d')==[]
    get('d','/'+rid,403)
    assert not get('c','/'+rid)['write']
    send('c','text',403,id=rid,text='x')
    send('c','invite',403,id=rid,add=['c'])
    send('b','resolve',403,id=rid)
    send('b','text',422,id=rid,text='@Женя',tags=['c'])
    send('b','text',id=rid,text='@Женя',tags=['c'],add=['c'],file=b'second',nonce='retry')
    send('b','text',id=rid,text='@Женя',nonce='retry')
    history=get('c','/'+rid)
    assert history['write'] and [p['kind'] for p in history['posts']]==['open','invite','text']
    files=get('c','?deal=deal')[0]['files']
    assert [f['version'] for f in files]==[2,1]
    send('a','resolve',id=rid)
    send('a','text',403,id=rid,text='x')
    assert get('c','/'+rid)['room']['resolved']
    new=send('a','open',task='task',text='again',write=True)
    send('c','text',id=new,text='allowed')
    assert not get('c')[0]['joined']
    store.db.execute('DELETE FROM task')
    allowed.remove('b')
    for f,content in zip(files,[b'second',b'first']):
        assert get('a','/files/'+f['id'])==content
        get('b','/files/'+f['id'],403)
    assert len(get('a','/'+rid)['posts'])==4


def check_notifications(setup):
    send,get,push,allowed,store=setup
    rid=send('a','open',task='task',text='start',add=['b'])
    assert get('c')[0]['alerts']==0
    assert get('b')[0]['alerts']==1
    send('b','seen',id=rid,seq=1)
    send('b','mute',id=rid,mute=True)
    send('a','text',id=rid,text='silent')
    assert get('b')[0]['alerts']==0
    send('a','text',id=rid,text='@Юлия',tags=['b'])
    assert get('b')[0]['alerts']==1
    send('a','invite',id=rid,add=['c'])
    assert get('c')[0]['alerts']==1
    send('a','resolve',id=rid)
    push.flush_discussions()
    push.flush_discussions()
    jobs=[]
    while job:=push.store.claim():
        jobs.append(job['login'])
        assert push.discussion_allowed(job['login'],json.loads(job['payload']))
        push.store.delivered(job)
    assert sorted(jobs)==list('bbbcc')
    assert get('b')[0]['alerts']==2
    assert len(get('b','/'+rid+'?after=3')['posts'])==2



def check_read_markers_and_cross_account_retry(setup):
    send,get,push,allowed,store=setup
    rid=send('a','open',task='task',text='first',add=['b'])
    send('a','text',id=rid,text='second')
    send('b','seen',id=rid,seq=2)
    send('b','seen',id=rid,seq=1)
    assert get('b')[0]['unread']==0
    send('b','text',403,id=rid,sender='a',text='old session')
    send('a','text',422,id=rid,text='no tag in body',tags=['b'])
    send('a','text',id=rid,text='third')
    assert get('b')[0]['unread']==1
    allowed.remove('b')
    push.flush_discussions()
    assert not push.store.claim()


def check_reopen_persistent_database(tmp_path):
    app,_,_,_,store=demo(tmp_path)
    with TestClient(app) as c:
        r=c.post(BASE,headers={'x-entryx':'discussion'},data={'data':json.dumps(
            dict(action='open',task='task',text='history',nonce='123'))},files={'file':('a.txt',b'abc')})
        rid=r.json()['id']
    store.db.close()
    app,_,_,_,store=demo(tmp_path)
    with TestClient(app) as c:
        post=c.get(BASE+'/'+rid).json()['posts'][0]
        assert post['body']=='history'
        assert c.get(BASE+'/files/'+post['file']).content==b'abc'
    store.db.close()



class DiscussionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {'DISCUSSIONS_DATABASE_URL': ''}))

    def test_invite_outside_deal(self):
        with setup(self.path) as (send,get,push,allowed,store):
            old=send('a','open',task='task',text='private')
            send('a','resolve',id=old)
            rid=send('a','open',task='task',text='question',file=b'document')
            send('c','invite',id=rid,add=['d'])
            send('c','invite',id=rid,add=['d'])
            send('c','text',403,id=rid,text='reader')
            assert [r['id'] for r in get('d')]==[rid]
            get('d','/'+old,403)
            get('d','/task/task',403)
            h=get('d','/'+rid)
            assert h['write'] and not h['can_open_step']
            assert len(h['posts'])==2
            assert get('d','/files/'+h['posts'][0]['file'])==b'document'
            push.flush_discussions()
            job=push.store.claim()
            assert job['login']=='d' and push.discussion_allowed('d',json.loads(job['payload']))
            send('d','text',id=rid,text='reply')
            send('d','invite',id=rid,add=['b'])
            assert 'b' in get('a','/'+rid)['members']
            send('d','resolve',403,id=rid)
            send('a','resolve',id=rid)
            send('d','invite',403,id=rid,add=['c'])

    def test_external_member_at_creation(self):
        with setup(self.path) as (send,get,*_):
            rid=send('a','open',task='task',text='hello',add=['d'])
            assert get('d','/'+rid)['write']
            assert get('d','?deal=deal')[0]['id']==rid

    def test_service_user_and_inactive_account(self):
        app,_,_,_,store=demo(self.path)
        self.addCleanup(store.db.close)
        # Use the same user directory that the request middleware reads.
        users=app.state.discussion_users
        users['service']=dict(name='Мастер', agents=[],service_role='master')
        users['disabled']=dict(name='Бывший сотрудник',agents=[],active=False)
        with TestClient(app) as client:
            def submit(who,action,**kw):
                data=dict(action=action,nonce=uuid4().hex,**kw)
                return client.post(BASE,headers={'user':who,'x-entryx':'discussion'},
                                   data={'data':json.dumps(data)})
            rid=submit('a','open',task='task',text='question',add=['admin:service']).json()['id']
            assert submit('service','text',id=rid,text='reply').status_code==200
            assert submit('service','invite',id=rid,add=['admin:disabled']).status_code==422
            assert submit('service','invite',id=rid,add=['d']).status_code==200

    def test_access(self):
        with setup(self.path) as data:
            check_access_history_and_versions(data)

    def test_notifications(self):
        with setup(self.path) as data:
            check_notifications(data)

    def test_retry(self):
        with setup(self.path) as data:
            check_read_markers_and_cross_account_retry(data)

    def test_reopen(self):
        check_reopen_persistent_database(self.path)
