import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fastapi import FastAPI,Request
from fastapi.testclient import TestClient
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auth import Auth,COOKIE
from core_context import identity,can_see_task
from engine import PROCESS
from staff import configure_staff

class CoreAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ,{'APP_ADMIN_LOGIN':'admin','APP_ADMIN_PASSWORD':'admin-test-password','SERVICE_ACCOUNTS_FILE':''}):
            self.auth=Auth(Path(self.temp.name))
        self.account=self.auth.accounts
        self.person='manager1@entryx.kz'

    def activate(self,login=None,name='Данил',password='one-time-password'):
        return self.account.save(login or self.person,name,['manager'],'admin',active=True,password=password)

    def test_change_login_preserves_person_and_tasks(self):
        person = self.activate()
        self.account.assign('task','one','manager',self.person,'admin')
        new = 'changed@entryx.kz'
        with self.assertRaises(ValueError):
            self.account.save('engineering@entryx.kz','Данил',['manager'],'admin',edit_id=person['id'])
        updated = self.account.save(new,'Данил',['manager'],'admin',edit_id=person['id'],active=True)
        reopened = type(self.account)(self.account.path)
        self.assertEqual(updated['id'],person['id'])
        self.assertTrue(reopened.visible('task',new))
        self.assertEqual(reopened.resolve('manager',{'id':'one','managerLogin':self.person})['login'],new)
        self.assertNotIn(self.person,[r['login'] for r in reopened.list()])
        self.assertGreaterEqual(len(reopened.history(new)),2)

    def test_created_deal_scope_and_assignment(self):
        from threading import Lock
        from fastapi import HTTPException
        from sales import configure_sales, NewSale
        from core_context import task_person
        other = "manager2@entryx.kz"
        a = self.account
        a.save(self.person, "Данил", ["manager"], "admin", active=True, password="demo-password", deal_scope=["old"])
        self.activate(other, name="Гульбану")
        a.assign("previous", "old", "manager", self.person, "test")
        ids = iter(["first", "second"])
        crm = SimpleNamespace(list=lambda _: [], create=lambda kind, data: {"id": next(ids), **data})
        def on_deal(deal):
            owner = a.resolve("manager", deal)
            self.assertEqual(owner["login"], self.person)
            a.assign("task-" + deal["id"], deal["id"], "manager", owner["login"], "system")
        engine = SimpleNamespace(accounts=a, on_deal=on_deal)
        routes = []
        app = SimpleNamespace(include_router=lambda router: routes.extend(router.routes))
        with patch("sales_workspace.configure_workspace"):
            configure_sales(app, crm, engine, Lock())
        create = next(r.endpoint for r in routes if r.path == "/api/sales/deals")
        manager = SimpleNamespace(state=SimpleNamespace(user=self.person, agents=["manager"]))
        admin = SimpleNamespace(state=SimpleNamespace(user="admin", agents=None))
        draft = NewSale(name="ЖК Отау", customerCompany="Тест", managerLogin=other)
        create(draft, manager)
        with self.assertRaises(HTTPException):
            create(draft.model_copy(update={"managerLogin": ""}), admin)
        create(draft.model_copy(update={"managerLogin": self.person}), admin)
        a.include_created_deal(self.person, "first", "test")
        scope = next(p["deal_scope"] for p in a.list() if p["login"] == self.person)
        self.assertEqual(scope, ["old", "first", "second"])
        self.assertEqual(a.visible_deal_ids(self.person), set(scope))
        self.assertFalse(a.visible_deal_ids(other))
        self.assertTrue(a.visible("task-first", self.person))
        self.assertFalse(a.visible("task-first", other))
        self.assertEqual(task_person(engine, "task-first", "manager"), "Данил")
        self.assertEqual(task_person(engine, "absent", "manager"), "Не назначен")
        self.assertIsNone(a.resolve("manager", {"id": "foreign", "managerLogin": self.person}))
        a.include_created_deal(other, "foreign", other)
        self.assertIsNone(next(p["deal_scope"] for p in a.list() if p["login"] == other))

    def test_admin_repair_for_recorded_manager_only(self):
        from staff import Assignment
        from fastapi import HTTPException
        from unittest.mock import Mock
        self.account.save(self.person, "Данил", ["manager"], "admin", active=True,
                          password="demo-password", deal_scope=["old"])
        app = FastAPI()
        store = Mock()
        store.open_task_ids.return_value = ["open"]
        store.task_row.return_value = ("open", "otau", "SALES_QUALIFY", 0, "manager", "П2/1")
        crm = Mock()
        deal = {"id": "otau", "managerLogin": "someone-else", "stage": "SALES_QUALIFY"}
        crm.get.side_effect = lambda kind, key: deal if kind == "opportunities" else {}
        configure_staff(app, self.auth, SimpleNamespace(store=store), crm, PROCESS)
        assign = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/api/admin/assignments/{task_id}")
        admin = SimpleNamespace(state=SimpleNamespace(user="admin"))
        change = Assignment(login=self.person)
        with self.assertRaises(HTTPException) as error:
            assign("open", change, admin)
        self.assertEqual(error.exception.status_code, 422)
        self.assertIsNone(self.account.assignment("open"))
        deal["managerLogin"] = self.person
        assign("open", change, admin)
        self.assertTrue(self.account.visible("open", self.person))
        self.assertEqual(self.account.visible_deal_ids(self.person), {"otau"})
        self.assertIsNone(self.account.resolve("manager", {**deal, "id": "foreign"}))

    def test_manager_scope(self):
        self.account.save(self.person,'Данил',['manager'],'admin',active=True,password='initial-password',
                          deal_scope=['one','two'])
        self.activate()
        for k in ['one','two']:
            self.assertEqual(self.account.resolve('manager',{'id':k})['login'],self.person)
            self.account.assign(k,k,'manager',self.person,'system')
        self.assertIsNone(self.account.resolve('manager',{'id':'third','managerLogin':self.person}))
        with self.assertRaises(ValueError):
            self.account.assign('task','third','manager',self.person,'system')

    def test_roster_is_persistent_and_starts_without_shared_passwords(self):
        self.assertEqual(len(self.account.list()),16)  # 15 должностей и администратор
        self.assertFalse(any(p['active'] for p in self.account.list()))
        self.activate()
        self.assertTrue(self.auth.check(self.person,'one-time-password','test'))
        self.assertNotIn('password_hash',next(p for p in self.account.list() if p['login']==self.person))

    def test_reset_disable_and_role_change_revoke_issued_sessions(self):
        self.activate()
        cookie=self.auth.issue(self.person)
        self.assertEqual(self.auth.user(cookie),self.person)
        self.activate(name='Новый менеджер',password='another-password')
        self.assertIsNone(self.auth.user(cookie))
        cookie=self.auth.issue(self.person)
        self.account.save(self.person,'Новый менеджер',['yulia'],'admin',active=True)
        self.assertIsNone(self.auth.user(cookie))
        self.assertEqual(self.auth.agents_of(self.person),['zakupka'])
        cookie=self.auth.issue(self.person)
        self.account.save(self.person,'Новый менеджер',['yulia'],'admin',active=False)
        self.assertIsNone(self.auth.user(cookie))

    def test_reassignment_revokes_the_previous_person_and_keeps_name_history(self):
        self.activate()
        other='manager2@entryx.kz'
        self.activate(other,name='Гульбану')
        self.account.assign('task','deal','manager',self.person,'admin')
        engine=SimpleNamespace(accounts=self.account)
        token=identity.set(self.person)
        try:
            self.assertTrue(can_see_task(engine,'task'))
            self.account.assign('task','deal','manager',other,'admin')
            self.assertFalse(can_see_task(engine,'task'))
        finally:
            identity.reset(token)
        self.activate(name='Сменивший сотрудник')
        history=self.account.history(self.person)
        self.assertIn('Данил',str(history))

    def test_password_change_of_the_bootstrap_admin_invalidates_session(self):
        cookie=self.auth.issue('admin')
        with patch.dict(os.environ,{'APP_ADMIN_LOGIN':'admin','APP_ADMIN_PASSWORD':'changed-admin-password','SERVICE_ACCOUNTS_FILE':''}):
            changed=Auth(Path(self.temp.name))
        self.assertIsNone(changed.user(cookie))

    def test_dify_context_is_signed_short_lived_and_bound_to_role_and_account_version(self):
        self.activate()
        token=self.auth.context_token(self.person,'manager')
        self.assertEqual(self.auth.context_user(token,'manager'),self.person)
        self.assertIsNone(self.auth.context_user(token,'finance'))
        self.assertIsNone(self.auth.context_user(token+'0','manager'))
        with patch('auth.time.time',return_value=__import__('time').time()+301):
            self.assertIsNone(self.auth.context_user(token,'manager'))
        self.activate(name='Другой сотрудник')
        self.assertIsNone(self.auth.context_user(token,'manager'))

    def test_chat_pending_answers_are_private_to_each_employee(self):
        from engine import Store
        store=Store(Path(self.temp.name)/'pending.db')
        token=identity.set(self.person)
        try:
            store.set_pending('manager','my-task',1)
            self.assertEqual(store.pending('manager'),('my-task',1))
            identity.set('manager2@entryx.kz')
            self.assertIsNone(store.pending('manager'))
            store.set_pending('manager','other-task',2)
            identity.set(self.person)
            self.assertEqual(store.pending('manager'),('my-task',1))
        finally:identity.reset(token);store.db.close()

    def test_removed_role_revokes_task_and_deal_access(self):
        self.activate()
        self.account.assign('task','deal','manager',self.person,'admin')
        self.assertTrue(self.account.visible_deal('deal',self.person))
        self.account.save(self.person,'Данил',['madina'],'admin',active=True)
        self.assertFalse(self.account.visible('task',self.person))
        self.assertFalse(self.account.visible_deal('deal',self.person))

    def test_staff_cannot_edit_accounts_or_read_password_hashes(self):
        self.activate()
        app=FastAPI()
        @app.middleware('http')
        async def user(request:Request,next):
            request.state.user=self.auth.user(request.cookies.get(COOKIE))
            return await next(request)
        crm=SimpleNamespace(list=lambda _:[],get=lambda *_:{})
        store=SimpleNamespace(open_task_ids=lambda:[])
        configure_staff(app,self.auth,SimpleNamespace(store=store),crm,PROCESS)
        with TestClient(app) as client:
            client.cookies.set(COOKIE,self.auth.issue(self.person))
            self.assertEqual(client.get('/admin').status_code,403)
            self.assertEqual(client.get('/api/admin/staff').status_code,403)
            client.cookies.set(COOKIE,self.auth.issue('admin'))
            self.assertIn('Доброе утро, Юсуп',client.get('/admin').text)
            self.assertEqual(client.get('/api/admin/staff').status_code,200)
            self.assertNotIn('password_hash',client.get('/api/admin/staff').text)
            response=client.post('/api/admin/staff',json={'login':self.person,'name':'Новый','roles':['manager'],'active':True,'issue_password':True})
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(self.auth.check(self.person,response.json()['temporary_password'],'new'))

if __name__=='__main__':
    unittest.main()
