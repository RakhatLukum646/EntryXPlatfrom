import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import Store
from extra_files import configure_extras


class ExtraTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = Store(root/'bridge.db')
        self.addCleanup(self.store.db.close)
        self.store.set_deal('deal','stage',0)
        self.store.add_task('task','deal','stage',0,dict(role='manager',card='1',options=[dict(upload='contract')]))
        self.store.add_task('next','deal','stage',0,dict(role='manager',card='2'))
        accounts = Obj(visible_deal=lambda d,u: u!='outside', visible=lambda t,u: u in ('owner','other'),
                       assignment=lambda t: dict(login='other', active=True))
        auth = Obj(users={k:dict(name=k,account_id=k) for k in ('owner','other','outside','viewer')},accounts=accounts)
        app=FastAPI()

        @app.middleware('http')
        async def user(request:Request, call_next):
            request.state.user=request.headers.get('user','owner')
            request.state.agents=['manager']
            return await call_next(request)

        self.notices=configure_extras(app,Obj(store=self.store,accounts=accounts),auth,root)
        self.client=self.enterContext(TestClient(app))

    def post(self, action='add', file=None, tid='task', user='owner', **data):
        return self.client.post('/api/step-extras/'+tid, headers={'x-entryx':'extras','user':user},
            data=dict(action=action,**data),files={'file':('image.jpg',file)} if file is not None else None)

    def files(self):
        return self.client.get('/api/step-extras/deal').json()['task']['files']

    def test_partial_retry(self):
        self.assertFalse(self.files())
        self.assertEqual(self.post(file=b'one',nonce='a').status_code,200)
        self.assertEqual(self.post(file=b'',nonce='b').status_code,422)
        self.assertEqual(len(self.files()),1)
        self.post(file=b'one',nonce='a')
        self.post(file=b'two',nonce='b')
        self.assertEqual(len(self.files()),2)
        self.assertFalse(self.store.docs('deal'))
        self.assertFalse(self.notices('other'))

    def test_edit_and_permission(self):
        self.assertEqual(self.post(tid='next',file=b'a',nonce='n').status_code,404)
        self.assertEqual(self.post(user='viewer',file=b'a',nonce='n').status_code,403)
        fid=self.post(file=b'a',nonce='n').json()['id']
        path='/step-files/'+fid
        self.assertEqual(self.client.get(path,headers={'user':'outside'}).status_code,403)
        self.assertEqual(self.post('delete',fid=fid,user='other').status_code,403)
        self.post('edit',fid=fid,note='Допик')
        self.post('replace',fid=fid,file=b'new',nonce='b')
        self.assertEqual(self.files()[0]['note'],'Допик')
        self.assertEqual(self.client.get(path).content,b'new')
        self.post('delete',fid=fid)
        self.assertEqual(self.client.get(path).status_code,404)

    def test_late(self):
        fid=self.post(file=b'a',nonce='a').json()['id']
        self.store.mark_done('task')
        for action in ('delete','replace','edit'):
            self.assertEqual(self.post(action,fid=fid).status_code,409)
        self.post(file=b'late',nonce='b')
        self.assertTrue(self.files()[-1]['late'])
        self.assertEqual(len(self.notices('other')),1)
        self.assertFalse(self.notices('owner'))
        self.assertEqual(self.store.open_task_ids(),['next'])

    def test_content_reaches_assistant(self):
        def wait():
            self.notices.pool.submit(lambda: None).result()
        def add(name, data, nonce, **extra):
            return self.client.post('/api/step-extras/task', headers={'x-entryx':'extras'},
                data=dict(action='add', nonce=nonce, **extra), files={'file':(name, data)}).json()['id']
        self.assertEqual(self.notices.facts('deal'), [])
        fid = add('memo.txt', 'Срок поставки 20 дней'.encode(), 'a', note='от заказчика')
        add('plan.dwg', b'binary', 'b')
        wait()
        text = '\n'.join(self.notices.facts('deal'))
        self.assertIn('«memo.txt» (комментарий: от заказчика): Срок поставки 20 дней', text)
        self.assertIn('«plan.dwg»: текст не прочитан', text)
        self.assertEqual(self.notices.facts('other-deal'), [])
        self.post('delete', fid=fid)
        self.assertNotIn('Срок поставки', '\n'.join(self.notices.facts('deal')))
