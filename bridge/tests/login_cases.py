"""Настоящее приложение моста с подставной CRM. Запускается из test_logins.py отдельным процессом:
импорт app читает настройки из окружения (в том числе bridge/.env), и в общий процесс тестов их тащить нельзя."""
import re
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import twenty

twenty.Twenty.list = lambda self, plural, params=None: []  # при импорте мост спрашивает у CRM сотрудников

import app  # noqa: E402
import auth as auth_module  # noqa: E402
import password_reset  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

DEALS = {i: {"id": i, "name": f"Объект {i}", "stage": "SALES_NEW"} for i in ("deal-a", "deal-b")}
app.crm.list = lambda plural, params=None: [dict(d) for d in DEALS.values()] if plural == "opportunities" else []
app.crm.get = lambda plural, key: dict(DEALS.get(key, {})) if plural == "opportunities" else {}
app.crm.open_tasks = lambda: []
app.crm.update = lambda *a, **k: None
password_reset.in_background = lambda job: job()  # письмо «уходит» сразу, чтобы тест его увидел

PASSWORD = "employee-test-password"
MANAGER, OTHER, ACCOUNTANT, ADMIN = ("manager1@entryx.kz", "manager2@entryx.kz", "accountant2@entryx.kz",
                                     "admin@entryx.kz")
OUTSIDE = {"x-forwarded-for": "203.0.113.7"}  # запрос из интернета через nginx


class Outbox:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, files):
        self.sent.append((to, body))

    def token(self):
        return re.search(r"https://entryx\.test/reset#token=(\S+)", self.sent[-1][1]).group(1)


class Base(unittest.TestCase):
    def setUp(self):
        auth_module._fails.clear()
        accounts = app.auth.accounts
        with accounts.connect() as db:
            db.execute("DELETE FROM core_password_resets")
            db.execute("DELETE FROM core_assignments")
            db.execute("DELETE FROM core_invites")
            db.execute("UPDATE core_accounts SET archived=0")
        for login, name, roles in ((MANAGER, "Данил", ["manager"]), (OTHER, "Гульбану", ["manager"]),
                                   (ACCOUNTANT, "Анара", ["anara"]), (ADMIN, "Администратор", ["admin"])):
            accounts.save(login, name, roles, "test", active=True, password=PASSWORD,
                          email=login.replace("@entryx.kz", "@mail.test"))
        app.auth.refresh()
        app.engine.mailer = self.mail = Outbox()
        # Новый ограничитель на каждый тест не нужен: у каждого теста свой «IP».
        Base.counter = getattr(Base, "counter", 0) + 1
        self.ip = {"x-forwarded-for": f"198.51.100.{Base.counter}"}

    def client(self, login=None, password=PASSWORD):
        client = TestClient(app.app, headers=self.ip)
        if login:
            response = client.post("/api/login", json={"login": login, "password": password})
            self.assertEqual(response.status_code, 200, response.text)
        return client


class OtherRolesAreClosed(Base):
    def setUp(self):
        super().setUp()
        for task_id, deal_id, login in (("task-mine", "deal-a", MANAGER), ("task-other", "deal-b", OTHER)):
            app.engine.store.add_task(task_id, deal_id, "SALES_NEW", 0, {"role": "manager", "card": "C"})
            app.auth.accounts.assign(task_id, deal_id, "manager", login, "test")

    def test_admin_switch_uses_employee_scope(self):
        client = self.client(ADMIN)
        headers = {'X-Entryx-Switch': '1'}
        enter, leave = '/api/session/employee', '/api/session/return'
        users = [row['login'] for row in client.get('/api/whoami').json()['employees']]
        self.assertTrue({MANAGER, OTHER, ACCOUNTANT}.issubset(users))
        self.assertNotIn(ADMIN, users)
        self.assertEqual(client.post(enter, json={'login': MANAGER}).status_code, 403)
        for login in (ADMIN, 'rescue', 'missing'):
            self.assertEqual(client.post(enter, headers=headers, json={'login': login}).status_code, 403)
        self.assertEqual(client.post(enter, headers=headers, json={'login': MANAGER}).status_code, 200)
        me = client.get('/api/whoami').json()
        self.assertEqual(me['login'], MANAGER)
        self.assertTrue(me['switched'])
        self.assertFalse(me['admin'])
        self.assertNotIn('employees', me)
        self.assertEqual(client.get('/api/admin/staff').status_code, 403)
        self.assertEqual(client.post(enter, headers=headers, json={'login': OTHER}).status_code, 403)
        self.assertEqual(client.get('/api/me?agent=manager&deal_id=deal-b').status_code, 404)
        self.assertEqual(client.get('/api/me?agent=manager&deal_id=deal-a').status_code, 200)
        self.assertEqual(client.post(leave, headers=headers).status_code, 200)
        self.assertEqual(client.get('/api/whoami').json()['login'], ADMIN)
        self.assertEqual(self.client(MANAGER).post(leave, headers=headers).status_code, 403)

    def test_switch_expires_with_either_account(self):
        for login in (ADMIN, MANAGER):
            client = self.client(ADMIN)
            response = client.post('/api/session/employee', headers={'X-Entryx-Switch': '1'}, json={'login': MANAGER})
            self.assertEqual(response.status_code, 200)
            with app.auth.accounts.connect() as db:
                db.execute('UPDATE core_accounts SET version=version+1 WHERE login=?', (login,))
            self.assertEqual(client.get('/api/whoami').status_code, 401)
            self.assertEqual(client.post('/api/session/return', headers={'X-Entryx-Switch':'1'}).status_code, 401)

    def test_scoped_analytics_reader(self):
        keys='/api/analytics-reader/key'
        path='/api/analytics-reader/summary'
        owner=self.client(ADMIN)
        viewer=self.client()
        self.assertEqual(viewer.get(path).status_code,401)
        self.assertEqual(owner.get(path).status_code,401)
        self.assertEqual(self.client(MANAGER).post(keys).status_code,403)
        token=owner.post(keys).json()['token']
        viewer.headers.update({'Authorization':'Bearer '+token})
        with patch.dict(DEALS['deal-a'], name='ДЕМО ЖК-2'):
            for scope,count in [('unmarked',1),('marked',1),('all',2)]:
                r=viewer.get(path,params={'scope':scope})
                self.assertEqual(r.status_code,200,r.text[:140])
                self.assertEqual(r.json()['included'],count)
                self.assertNotIn('installation', r.json())
                self.assertNotIn('deal-a',r.text)
                self.assertNotIn('deal-b',r.text)
                self.assertNotIn(MANAGER,r.text)
                self.assertNotIn('ДЕМО ЖК',r.text)
        self.assertEqual(viewer.get(path+'?days=0').status_code,422)
        self.assertEqual(viewer.get('/api/tracker').status_code,401)
        self.assertEqual(viewer.post('/api/analytics/facts',json={}).status_code,401)
        self.assertEqual(viewer.post(keys).status_code,401)
        self.assertEqual(owner.delete(keys).status_code,200)
        self.assertEqual(viewer.get(path).status_code,401)

    def test_without_login_nothing_opens(self):
        client = TestClient(app.app, headers=OUTSIDE)
        for path in ("/api/me?agent=manager", "/api/tracker", "/api/admin/staff", "/context?agent=manager"):
            self.assertEqual(client.get(path, follow_redirects=False).status_code, 401, path)
        for path in ("/sync", "/twenty/webhook"):
            self.assertEqual(client.post(path, json={}).status_code, 401, path)
        self.assertEqual(client.get("/app", follow_redirects=False).status_code, 303)

    def test_paused_installation(self):
        self.assertFalse(app.installation_switch.ENABLED)
        import engine
        self.assertEqual([o['then'] for o in engine.OPTION_SETS['payment_decide']], ['payment_wait'])
        self.assertIn('2.1/2',engine.STEP_CATALOG)
        self.assertFalse(hasattr(app.engine, 'installation_followup'))
        admin=self.client(ADMIN)
        for url in ('/installation','/api/installation','/api/installation-notices',
                    '/api/installation/deal-a/flow','/service-install-notices','/service-install/deal-a'):
            self.assertEqual(admin.get(url).status_code,404,url)
        self.assertEqual(admin.post('/api/installation/deal-a/flow',json={}).status_code,404)
        self.assertNotIn('foreman',admin.get('/api/admin/staff').json()['roles'])
        self.assertNotIn('/installation',admin.get('/mobile-shell.js').text)
        original={'id':'deal-a','serviceHandoverDate':'2026-01-01','productionDue':'2026-01-05'}
        self.assertEqual(app.installation_switch.service_snapshot([original]),[{'id':'deal-a','productionDue':'2026-01-05'}])
        self.assertIn('serviceHandoverDate',original)

    def test_employee_cannot_open_screens_of_another_role(self):
        client = self.client(ACCOUNTANT)
        for path in ("/app?agent=manager", "/api/me?agent=manager", "/api/me?agent=", "/api/inbox?agent=manager",
                     "/api/inbox", "/api/history?agent=manager", "/chat?agent=manager", "/context?agent=manager",
                     "/context", "/api/tracker", "/api/tasks", "/tasks", "/status", "/staff", "/api/admin/staff",
                     "/api/admin/assignments", "/flow-console", "/api/flow-console/live", "/sales/new"):
            self.assertEqual(client.get(path, follow_redirects=False).status_code, 403, path)
        self.assertEqual([a["key"] for a in client.get("/api/agents").json()],
                         [app.PROCESS["roles"]["anara"]["agent"]])

    def test_employee_cannot_act_as_another_role(self):
        client = self.client(ACCOUNTANT)
        body = {"agent": "manager", "task_id": "task-mine", "deal_id": "deal-a", "query": "готово"}
        for path in ("/api/answer", "/api/chat", "/api/check", "/api/docs", "/api/pto", "/api/document-review"):
            # 404 — задачу отсёк общий фильтр исполнителя, 403 — проверка роли. Обе — отказ.
            self.assertIn(client.post(path, json=body).status_code, (403, 404), path)
            self.assertEqual(client.post(path, json={"agent": "manager"}).status_code, 403, path)
        self.assertEqual(client.post("/api/sales/deals", json={"name": "Чужая"}).status_code, 403)
        self.assertEqual(client.post("/api/admin/staff", json={"login": ACCOUNTANT, "name": "Анара",
                                                               "roles": ["admin"], "active": True}).status_code, 403)

    def test_employee_cannot_touch_a_colleagues_task_in_the_same_role(self):
        client = self.client(MANAGER)
        body = {"agent": "manager", "task_id": "task-other", "deal_id": "deal-b"}
        for path in ("/api/answer", "/api/check", "/api/pto", "/api/document-review", "/api/docs"):
            self.assertEqual(client.post(path, json=body).status_code, 404, path)
            # Без заголовка JSON проверка в общем фильтре не срабатывает — её делает сам адрес.
            raw = client.post(path, content=__import__("json").dumps(body), headers={"content-type": "text/plain"})
            self.assertEqual(raw.status_code, 404, path)
        for path in ("/api/seal?agent=manager&task_id=task-other&sha=x",
                     "/api/carrier-draft?agent=manager&task_id=task-other"):
            self.assertEqual(client.get(path).status_code, 404, path)
        self.assertEqual(client.get("/api/seal?agent=manager&task_id=task-mine&sha=x").status_code, 200)

    def test_employee_cannot_drive_the_process_through_internal_addresses(self):
        client = self.client(MANAGER)
        self.assertEqual(client.post("/sync").status_code, 403)
        done = {"eventName": "task.updated", "record": {"id": "task-other", "status": "DONE"}}
        self.assertEqual(client.post("/twenty/webhook", json=done).status_code, 403)

    def test_admin_account_sees_every_deal_and_role(self):
        client = self.client(ADMIN)
        self.assertTrue(client.get("/api/whoami").json()["admin"])
        tracker = client.get("/api/tracker")
        self.assertEqual(tracker.status_code, 200)
        for deal in DEALS.values():
            self.assertIn(deal["name"], tracker.text)
        for path in ("/api/me?agent=manager", "/api/me?agent=anara", "/api/inbox?agent=manager", "/api/tasks",
                     "/api/admin/staff", "/api/seal?agent=manager&task_id=task-other&sha=x"):
            self.assertEqual(client.get(path).status_code, 200, path)

    def test_admin_sees_every_page_of_the_platform(self):
        pages = {i["path"]: i for i in self.client(ADMIN).get("/api/admin/pages").json()["items"]}
        for path in ("/admin", "/staff", "/sales/register", "/app", "/crm", "/analytics/deals", "/forgot"):
            self.assertIn(path, pages)
        self.assertEqual(pages["/sales/register"]["url"], "https://entryx.test/sales/register")
        self.assertFalse([p for p in pages if p.startswith("/api") or "{" in p or p.endswith((".js", ".css"))])
        self.assertFalse([p for p, i in pages.items() if i["group"] == "Прочее"], "у новой страницы нет описания в site_map.PAGES")
        self.assertEqual(self.client(MANAGER).get("/api/admin/pages").status_code, 403)


class NewDealFromChat(Base):
    def test_manager_passes_p1_and_p2_with_original_excel(self):
        import base64
        from io import BytesIO
        import json
        from uuid import uuid4
        from zipfile import ZipFile
        from openpyxl import Workbook

        legacy = (Path(__file__).parent / 'fixtures' / 'sales-spec.xls').read_bytes()
        workbook = Workbook()
        for line in ('ТЗ на технические двери', 'ЖК Учебный — 107 шт', 'Адрес объекта: Алматы, Абая 1', '2050×960'):
            workbook.active.append([line])
        standard, strict = BytesIO(), BytesIO()
        workbook.save(standard)
        with ZipFile(standard) as old, ZipFile(strict, 'w') as new:
            for name in old.namelist():
                data = old.read(name)
                data = data.replace(b'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
                                    b'http://purl.oclc.org/ooxml/spreadsheetml/main')
                data = data.replace(b'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
                                    b'http://purl.oclc.org/ooxml/officeDocument/relationships')
                new.writestr(name, data)
        rows = {}

        def create(kind, body):
            key = str(uuid4())
            rows.setdefault(kind, {})[key] = {'id': key, **body}
            return rows[kind][key]

        def update(kind, key, body):
            record = rows.get(kind, {}).get(key)
            if record:
                record.update(body)
            return record

        def list_rows(kind, params=None):
            return list(rows.get(kind, {}).values())

        procurement = 'procurement@entryx.kz'
        app.auth.accounts.save(procurement, 'Юлия', ['yulia'], 'test', active=True, password=PASSWORD)
        manager, other, admin = self.client(MANAGER), self.client(OTHER), self.client(ADMIN)
        yulia = self.client(procurement)
        with patch.object(app.crm, 'create', side_effect=create), patch.object(app.crm, 'update', side_effect=update), \
             patch.object(app.crm, 'list', side_effect=list_rows), patch.object(app.crm, 'open_tasks', side_effect=lambda: list_rows('tasks')), \
             patch.object(app.crm, 'get', side_effect=lambda kind, key: rows.get(kind, {}).get(key, {})), \
             patch.object(app.crm, 'attach'), patch('sales_intake.converted_count', return_value=None):
            for name, content in (('ТЗ.xls', legacy), ('ТЗ.xlsx', strict.getvalue())):
                with self.subTest(name=name):
                    files = {'file': (name, content)}
                    preview = manager.post('/api/sales/preview', files=files)
                    self.assertEqual(preview.status_code, 200, preview.text)
                    self.assertEqual(preview.json()['fields']['doorsCount'], '107')
                    self.assertEqual(preview.json()['size'], '2050×960')
                    response = manager.post('/api/sales/with-source', files=files, data={'draft': json.dumps({
                        'name': 'ЖК Проверка ' + name, 'customerCompany': 'ТОО Тест', 'doorsCount': 105,
                        'contactName': 'Асхат', 'contactPhone': '87011234567', 'channel': 'Звонок',
                        'confirmedDuplicate': True,  # названия двух прогонов похожи намеренно
                    })})
                    self.assertEqual(response.status_code, 200, response.text)
                    deal_id = response.json()['id']
                    own = lambda client: [t for t in client.get('/api/me?agent=manager').json()['tasks'] if t['deal_id'] == deal_id]
                    p1, = own(manager)
                    self.assertFalse(own(other))
                    self.assertEqual(p1['step_id'], 'П1/1')
                    self.assertEqual(p1['person'], 'Данил')
                    self.assertEqual(p1['intake_quantity'], '107')
                    values = {f['key']: f['value'] for f in p1['fields']}
                    self.assertEqual(set(values), {'salesDoorType', 'salesContactName', 'salesContactPhone', 'doorsCount',
                                                   'objectAddress', 'gisLink'})
                    # Введённое в форме подставлено и показывается сводкой, пустое — только 2ГИС.
                    self.assertEqual(values['salesContactPhone'], '+77011234567')
                    self.assertEqual(values['gisLink'], '')
                    self.assertEqual(rows['opportunities'][deal_id]['techDoors'], True)
                    self.assertEqual(rows['opportunities'][deal_id]['salesContactPhone'], '+77011234567')
                    self.assertEqual(values['objectAddress'], 'Алматы, Абая 1')
                    response = manager.post('/api/answer', json={'agent': 'manager', 'task_id': p1['id'], 'opt': 0,
                        'fields': {'gisLink': 'https://2gis.kz/almaty/geo/1'}})
                    self.assertEqual(response.status_code, 200, response.text)
                    p2, = own(manager)
                    self.assertFalse(own(other))
                    self.assertEqual(p2['step_id'], 'П2/1')
                    self.assertEqual({f['key']: f['value'] for f in p2['fields']}['salesDoorType'], 'Технические')
                    self.assertEqual(p2['source_tz']['name'], name)
                    self.assertEqual(manager.get('/files/' + p2['source_tz']['id']).content, content)
                    self.assertEqual(other.get('/files/' + p2['source_tz']['id']).status_code, 404)
                    preview_response = manager.get('/files/' + p2['source_tz']['id'] + '?preview=excel')
                    self.assertEqual(preview_response.status_code, 200, preview_response.text)
                    self.assertIn('2050×960', str(preview_response.json()['sheets']))
                    self.assertEqual(other.get('/files/' + p2['source_tz']['id'] + '?preview=excel').status_code, 404)
                    from docx import Document
                    from io import BytesIO
                    document = Document()
                    document.add_paragraph("Тестовая спецификация")
                    table = document.add_table(rows=1, cols=2)
                    table.cell(0, 0).text = "Дверь"
                    table.cell(0, 1).text = "107"
                    output = BytesIO()
                    document.save(output)
                    word_request = {'task_id': p2['id'], 'agent': 'manager', 'mode': 'word',
                                    'name': 'spec.docx', 'data': base64.b64encode(output.getvalue()).decode()}
                    preview_word = manager.post('/api/task-file-preview', json=word_request)
                    self.assertEqual(preview_word.status_code, 200, preview_word.text)
                    self.assertEqual(preview_word.json()['blocks'], [
                        {'text': 'Тестовая спецификация'}, {'rows': [['Дверь', '107']]}])
                    self.assertIn(other.post('/api/task-file-preview', json=word_request).status_code, (403, 404))
                    self.assertEqual({f['key']: f['value'] for f in p2['fields']}['salesTzSource'], 'От заказчика')
                    check = manager.post('/api/check', json={
                        'agent': 'manager', 'task_id': p2['id'], 'kind': 'sales_tz', 'name': name,
                        'data': base64.b64encode(content).decode(),
                    })
                    self.assertTrue(check.json()['ok'], check.text)
                    self.assertIn('В сделке 105 шт, в ТЗ 107 шт. Какое верное?', check.json()['message'])
                    if name.endswith('.xlsx'):
                        moved = admin.post('/api/admin/assignments/' + p2['id'], json={'login': OTHER})
                        self.assertEqual(moved.status_code, 200, moved.text)
                        self.assertFalse(own(manager))
                        self.assertEqual(manager.get('/files/' + p2['source_tz']['id']).status_code, 404)
                        self.assertEqual(own(other)[0]['person'], 'Гульбану')
                        self.assertEqual(rows['opportunities'][deal_id]['managerLogin'], OTHER)
                        moved = admin.post('/api/admin/assignments/' + p2['id'], json={'login': MANAGER})
                        self.assertEqual(moved.status_code, 200, moved.text)
                    response = manager.post('/api/answer', json={'agent': 'manager', 'task_id': p2['id'], 'opt': 0,
                        'fields': {'salesRequestedProductionDays': '30'}})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(rows['opportunities'][deal_id]['stage'], 'SALES_CALC')
                    self.assertEqual(rows['opportunities'][deal_id]['doorsCount'], '105')
                    self.assertEqual(app.engine.store.docs(deal_id, 'sales_tz')[-1]['name'], name)
                    p3, = [task for task in yulia.get('/api/me?agent=zakupka').json()['tasks'] if task['deal_id'] == deal_id]
                    self.assertEqual(p3['step_id'], 'П3/1')
                    self.assertEqual(p3['person'], 'Юлия')
                    doc = next(doc for doc in p3['docs'] if doc['name'] == name)
                    self.assertEqual(yulia.get('/files/' + doc['id']).content, content)

    def test_similar_deal_of_another_manager_is_named_without_a_link(self):
        rows = [{'id': 'other-deal', 'name': 'ЖК Отау', 'stage': 'SALES_QUALIFY', 'managerLogin': OTHER}]
        with patch.object(app.crm, 'list', return_value=rows):
            manager = self.client(MANAGER)
            for name in ('жк отау', 'ОАТУ', 'Otau'):
                found, = manager.get('/api/sales/duplicates', params={'name': name}).json()
                self.assertEqual((found['name'], found['stage'], found['manager'], found['id']),
                                 ('ЖК Отау', 'Подготовка ТЗ', 'Гульбану', None), name)
                response = manager.post('/api/sales/deals', json={'name': name, 'customerCompany': 'ТОО Тест'})
                self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(manager.get('/api/sales/duplicates', params={'name': 'Отау 2'}).json(), [])

    def test_word_and_legacy_office_sources(self):
        import io
        import docx
        import sales_intake
        manager = self.client(MANAGER)
        word = docx.Document()
        word.add_paragraph("Объект: ЖК Нур")
        word.add_paragraph("Заказчик: ТОО Строй")
        word.add_paragraph("40 входных дверей")
        buf = io.BytesIO()
        word.save(buf)
        with patch.object(sales_intake, "converted_count", return_value=None):
            response = manager.post("/api/sales/preview", files={"file": ("тз.docx", buf.getvalue())})
        self.assertEqual(response.status_code, 200, response.text)
        fields = response.json()["fields"]
        self.assertEqual((fields["name"], fields["customerCompany"], fields["doorsCount"], fields["doorType"]),
                         ("ЖК Нур", "ТОО Строй", "40", "Квартирные"))
        legacy = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64
        for name in ("тз.doc", "смета.xls"):
            response = manager.post("/api/sales/preview", files={"file": (name, legacy)})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["fields"], {})
        for name, body in (("фото.jpg", b"not a photo"), ("тз.docx", b"not a zip"), ("тз.doc", b"plain text")):
            self.assertEqual(manager.post("/api/sales/preview", files={"file": (name, body)}).status_code, 422)

    def test_intake_source_and_preview(self):
        import io
        import json
        import openpyxl
        import pymupdf
        import sales_intake
        manager = self.client(MANAGER)
        self.assertEqual(manager.get('/sales-intake.js').status_code, 200)
        self.assertEqual(manager.get('/api/sales/suggestions').status_code, 200)
        self.assertEqual(self.client(ACCOUNTANT).get('/api/sales/suggestions').status_code, 403)
        self.assertEqual(manager.post('/api/sales/deals',json={'name':'Новый'}).status_code,422)
        self.assertEqual(manager.post('/api/sales/preview',files={'file':('fake.xlsx', b'fake')}).status_code,422)
        wb = openpyxl.Workbook()
        for x in ['ЖК Тест', 'Заказчик: Компания', '15 технических дверей']:
            wb.active.append([x])
        buf = io.BytesIO()
        wb.save(buf)
        files = {'file': ('spec.xlsx', buf.getvalue())}
        with patch.object(sales_intake,'converted_count',return_value=16):
            response = manager.post('/api/sales/preview',files=files)
            self.assertEqual(response.json()['fields'],dict(name='ЖК Тест',customerCompany='Компания',
                                                           doorsCount=16,doorType='Технические'))
        pdf = pymupdf.open()
        pdf.new_page().insert_text((70,70),'Test')
        with patch.object(sales_intake,'converted_count',side_effect=TimeoutError):
            response = manager.post('/api/sales/preview',files={'file':('source.pdf',pdf.tobytes())})
            self.assertFalse(response.json()['converted'])
        with patch.object(app.crm,'create',return_value={'id':'draft-test'}) as create, patch.object(app.engine,'on_deal') as start:
            response = manager.post('/api/sales/with-source',files=files,data={'draft':json.dumps(
                dict(name='ЖК Новый',customerCompany='ТОО',doorsCount=16,channel='Тендер',doorType='Входные'))})
            self.assertEqual(response.status_code,200,response.text)
            fields = create.call_args.args[1]
            self.assertEqual(fields['managerLogin'],MANAGER)
            self.assertEqual(fields['doorsCount'],'16')
            self.assertEqual(fields['salesLeadChannel'], 'Тендер')
            self.assertIs(fields['techDoors'], False)
            self.assertEqual(fields['salesTzSource'],'От заказчика')
            start.assert_called_once()
            self.assertEqual(next((app.FILES_DIR/'draft-test').glob('*')).read_bytes(),buf.getvalue())


    def test_review_pages(self):
        admin = self.client(ADMIN)
        self.assertEqual(admin.get('/api/admin/counters').status_code,403)
        self.assertEqual(admin.get('/status',follow_redirects=False).headers['location'],'/#check')
        self.assertNotIn('/status',[i['path'] for i in admin.get('/api/admin/pages').json()['items']])
        for role in [MANAGER,ACCOUNTANT]:
            client = self.client(role)
            for path in ['/api/admin/counters','/api/step-feedback/all','/api/tracker','/status','/api/flow-console/live','/api/analytics-mcp/keys']:
                self.assertEqual(client.get(path).status_code,403,path)
        client = self.client(MANAGER)
        self.assertEqual(client.post('/api/sales/deals',json={'name':'жк  ОБЪЕКТ deal-a'}).status_code,409)

    def test_old_new_deal_link_opens_the_form_in_chat(self):
        response = self.client(MANAGER).get("/sales/new", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        from urllib.parse import unquote
        self.assertEqual(unquote(response.headers["location"]), "/app?agent=manager&question=/создать#achat")

    def test_manager_creates_deal_with_first_card_fields(self):
        made, updated = [], []
        with patch.object(app.crm, "create", lambda plural, data: made.append(data) or {"id": "deal-new", **data}), \
             patch.object(app.crm, "update", lambda plural, key, data: updated.append((key, data))), \
             patch.object(app.engine, "on_deal", lambda deal: None):
            client = self.client(MANAGER)
            bad = client.post("/api/sales/deals", json={"name": "ЖК Юсуп", "doorType": "Деревянные"})
            self.assertEqual(bad.status_code, 422)
            self.assertEqual(client.post("/api/sales/deals", json={"name": "ЖК Юсуп", "gisLink": "2gis"}).status_code, 422)
            response = client.post("/api/sales/deals", json={
                "name": " жк   Юсуп ", "customerCompany": "ТОО Тест", "doorType": "Технические", "objectAddress": "Алматы, Абая 1",
                "gisLink": "https://2gis.kz/almaty/geo/1", "contactName": "Асхат", "contactPhone": "+7 701 123 45 67"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(updated, [])
        self.assertEqual(made, [{"name":"ЖК Юсуп","stage":"SALES_NEW","managerLogin":MANAGER,"customerCompany":"ТОО Тест","techDoors": True, "salesDoorType": "Технические", "objectAddress": "Алматы, Абая 1",
                                                 "gisLink": "https://2gis.kz/almaty/geo/1",
                                                 "salesContactName": "Асхат",
                                                 "salesContactPhone": "+77011234567"}])

    def test_manager_can_start_a_deal_with_the_customer_contract(self):
        from uuid import uuid4
        from engine import step_of, upload_kinds

        client = self.client(MANAGER)
        records = {}

        def create(kind, data):
            row = {"id": str(uuid4()), **data}
            records.setdefault(kind, {})[row["id"]] = row
            return row

        with (
            patch.object(app.crm, "create", side_effect=create),
            patch.object(app.crm, "get", side_effect=lambda kind, key: records.get(kind, {}).get(key, {})),
        ):
            draft = {"name": "ЖК С договором", "customerCompany": "ТОО Тест"}
            self.assertEqual(client.post("/api/sales/deals", json={**draft, "startStage": "SVERKA"}).status_code, 422)
            result = client.post("/api/sales/deals", json={**draft, "startStage": "DOGOVOR"})
        self.assertEqual(result.status_code, 200, result.text)
        deal_id = result.json()["id"]
        self.assertEqual(records["opportunities"][deal_id]["stage"], "DOGOVOR")
        task_id, = records["tasks"]
        step = step_of(app.engine.store.task_row(task_id))
        self.assertEqual(step["id"], "1/1")
        self.assertEqual(upload_kinds(step["options"][0]), ["contract", "spec"])
        self.assertEqual(app.auth.accounts.assignment(task_id)["login"], MANAGER)


class CrmDeleteDeal(Base):
    DEAL = "11111111-1111-4111-8111-111111111111"

    def post(self, client, deal):
        with patch.object(app.crm, "get", return_value=deal), patch.object(app.crm, "delete") as delete:
            response = client.post(f"/api/crm/{self.DEAL}", headers={"x-entryx": "crm"},
                                   json={"action": "delete", "stage": deal["stage"], "updated": deal["updatedAt"]})
        return response, delete

    def test_only_admin_deletes_deal(self):
        deal = {"id": self.DEAL, "name": "ЖК Удаляемый", "stage": "SALES_NEW", "updatedAt": "2026-12-21T00:00:00Z"}
        app.engine.store.add_task("task-del", self.DEAL, "SALES_NEW", 0, {"role": "manager", "card": "C"})
        response, delete = self.post(self.client(MANAGER), deal)
        self.assertIn(response.status_code, (403, 404), response.text)
        delete.assert_not_called()
        response, delete = self.post(self.client(ADMIN), deal)
        self.assertEqual(response.status_code, 200, response.text)
        delete.assert_called_once_with("opportunities", self.DEAL)
        left = app.engine.store.db.execute("SELECT count(*) FROM task WHERE deal_id=?", (self.DEAL,)).fetchone()[0]
        self.assertEqual(left, 0)


class CrmNewDealButton(Base):
    def test_desktop_agent_only_runs_information_rules(self):
        client = self.client(MANAGER)
        self.assertIn("crm-agent.js", client.get("/crm").text)
        self.assertEqual(client.get("/crm-assets/crm-agent.js").status_code, 200)
        with patch.object(app.assistant, "answer", return_value=None) as answer:
            response = client.post("/api/crm-agent/query", json={
                "agent": "manager", "query": "Создай сделку и поставь задачу"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"blocks": []})
            only = answer.call_args.kwargs["only"]
            self.assertIn("week", only)
            self.assertFalse(only & {"task", "letter", "tell", "mention", "ask", "taskdraft"})
        denied = self.client(ACCOUNTANT).post("/api/crm-agent/query", json={
            "agent": "manager", "query": "Что на этой неделе?"})
        self.assertEqual(denied.status_code, 403)

    def test_form_asset_and_who_may_create(self):
        admin = self.client(ADMIN)
        asset = admin.get("/crm-assets/crm-new-deal.js")
        self.assertEqual(asset.status_code, 200)
        self.assertIn("crmNewDeal", asset.text)
        with patch.object(app.crm, "list", return_value=[]):
            self.assertTrue(admin.get("/api/crm").json()["create"])
            self.assertTrue(self.client(MANAGER).get("/api/crm").json()["create"])
            self.assertFalse(self.client(ACCOUNTANT).get("/api/crm").json()["create"])


class AdminCreatesDealForManager(Base):
    def test_admin_must_pick_a_manager_and_the_deal_belongs_to_them(self):
        admin, manager = self.client(ADMIN), self.client(MANAGER)
        listed = admin.get("/api/sales/managers").json()
        self.assertIn(MANAGER, [m["login"] for m in listed])
        self.assertEqual(manager.get("/api/sales/managers").json(), [])  # менеджеру выбирать не из кого: сделка своя
        draft = {"name": "ЖК Выбор", "customerCompany": "ТОО Тест"}
        created = []
        with patch.object(app.crm, "list", return_value=[]), patch.object(app.crm, "create", side_effect=lambda kind, data: created.append(data) or {"id": "d1", **data}):
            self.assertEqual(admin.post("/api/sales/deals", json=draft).status_code, 422)  # без выбора
            self.assertEqual(admin.post("/api/sales/deals", json={**draft, "managerLogin": "nobody"}).status_code, 422)
            self.assertEqual(admin.post("/api/sales/deals", json={**draft, "managerLogin": MANAGER}).status_code, 200)
            self.assertEqual(manager.post("/api/sales/deals", json={**draft, "name": "ЖК Свой", "managerLogin": OTHER}).status_code, 200)
        self.assertEqual([d["managerLogin"] for d in created if d.get("name", "").startswith("ЖК")], [MANAGER, MANAGER])  # менеджер не может подменить владельца


class Invites(Base):
    def invite(self, login=MANAGER):
        result = self.client(ADMIN).post("/api/admin/staff/invite", json={"login": login})
        self.assertEqual(result.status_code, 200, result.text)
        link = result.json()["link"]
        self.assertIn("/invite#token=", link)
        return link.split("#token=")[1]

    def test_only_admin_invites_and_not_admins(self):
        self.assertEqual(self.client(MANAGER).post("/api/admin/staff/invite", json={"login": OTHER}).status_code, 403)
        self.assertEqual(self.client(ADMIN).post("/api/admin/staff/invite", json={"login": ADMIN}).status_code, 422)

    def test_invite_sets_email_and_password_and_logs_in(self):
        old = self.client(MANAGER)
        token = self.invite()
        self.assertEqual(old.get("/api/whoami").status_code, 200)  # до принятия всё работает по-старому
        anon = TestClient(app.app, headers=self.ip)
        self.assertEqual(anon.get("/invite").status_code, 200)
        info = anon.post("/api/invite/check", json={"token": token}).json()
        self.assertEqual((info["name"], info["login"]), ("Данил", MANAGER))
        self.assertEqual(anon.post("/api/invite", json={"token": token, "email": "d@mail.test", "password": "weak"}).status_code, 400)
        self.assertEqual(anon.post("/api/invite", json={"token": token, "email": "manager2@mail.test",
                                                         "password": "Danil-2026!"}).status_code, 400)
        done = anon.post("/api/invite", json={"token": token, "email": "Danil@Mail.test", "password": "Danil-2026!"})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(anon.get("/api/whoami").json()["login"], MANAGER)  # сразу вошёл
        self.assertEqual(old.get("/api/whoami").status_code, 401)  # прежние сессии завершены
        self.assertEqual(anon.post("/api/invite/check", json={"token": token}).status_code, 404)  # одноразовая
        self.client("danil@mail.test", "Danil-2026!")
        fresh = TestClient(app.app, headers={"x-forwarded-for": "198.51.100.251"})
        self.assertEqual(fresh.post("/api/login", json={"login": MANAGER, "password": PASSWORD}).status_code, 401)

    def test_new_invite_cancels_old_and_link_expires(self):
        first, second = self.invite(), self.invite()
        anon = TestClient(app.app, headers=self.ip)
        self.assertEqual(anon.post("/api/invite/check", json={"token": first}).status_code, 404)
        with app.auth.accounts.connect() as db:
            db.execute("UPDATE core_invites SET expires=?", (time.time() - 1,))
        self.assertEqual(anon.post("/api/invite/check", json={"token": second}).status_code, 404)

    def test_invite_everyone_skips_admins_and_disabled(self):
        app.auth.accounts.save(OTHER, "Гульбану", ["manager"], "test", active=False)
        items = self.client(ADMIN).post("/api/admin/staff/invite-all").json()["items"]
        logins = {i["login"] for i in items}
        self.assertIn(MANAGER, logins)
        self.assertIn("coo@entryx.kz", logins)  # у кого пароля ещё не было — тоже
        self.assertNotIn(ADMIN, logins)
        self.assertNotIn(OTHER, logins)
        token = next(i for i in items if i["login"] == "coo@entryx.kz")["link"].split("#token=")[1]
        anon = TestClient(app.app, headers=self.ip)
        self.assertEqual(anon.post("/api/invite", json={"token": token, "email": "zhenya@mail.test",
                                                         "password": "Zhenya-2026!"}).status_code, 200)
        self.assertEqual(anon.get("/api/whoami").json()["login"], "coo@entryx.kz")  # доступ включился


class ArchiveStaff(Base):
    def test_archive_closes_access_keeps_history_and_can_be_undone(self):
        user = self.client(MANAGER)
        admin = self.client(ADMIN)
        self.assertEqual(self.client(OTHER).post("/api/admin/staff/archive", json={"login": MANAGER}).status_code, 403)
        done = admin.post("/api/admin/staff/archive", json={"login": MANAGER})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(user.get("/api/whoami").status_code, 401)  # сессия закрыта
        fresh = TestClient(app.app, headers={"x-forwarded-for": "198.51.100.252"})
        self.assertEqual(fresh.post("/api/login", json={"login": MANAGER, "password": PASSWORD}).status_code, 401)
        person = next(p for p in admin.get("/api/admin/staff").json()["items"] if p["login"] == MANAGER)
        self.assertTrue(person["archived"])
        self.assertFalse(person["active"])
        self.assertTrue(any("archived" in h["body"] for h in app.auth.accounts.history(MANAGER)))
        self.assertEqual(admin.post("/api/admin/staff/invite", json={"login": MANAGER}).status_code, 422)
        logins = {i["login"] for i in admin.post("/api/admin/staff/invite-all").json()["items"]}
        self.assertNotIn(MANAGER, logins)
        with self.assertRaises(ValueError):  # включить доступ, не вернув из архива, нельзя
            app.auth.accounts.save(MANAGER, "Данил", ["manager"], "test", active=True)
        self.assertEqual(admin.post("/api/admin/staff/restore", json={"login": MANAGER}).status_code, 200)
        app.auth.accounts.save(MANAGER, "Данил", ["manager"], "test", active=True)
        self.client(MANAGER)

    def test_cannot_archive_with_open_tasks(self):
        app.auth.accounts.assign("task-open", "deal-a", "manager", MANAGER, "test")
        with patch.object(app.engine.store, "open_task_ids", return_value=["task-open"]):
            refused = self.client(ADMIN).post("/api/admin/staff/archive", json={"login": MANAGER})
        self.assertEqual(refused.status_code, 422)
        self.assertIn("переназначьте", refused.json()["detail"])


class Passwords(Base):
    def test_only_hashes_are_stored(self):
        with app.auth.accounts.connect() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn(PASSWORD, dump)
        self.assertIn("pbkdf2_sha256$", dump)

    def test_login_by_email(self):
        client = self.client("Manager1@mail.test")
        self.assertEqual(client.get("/api/whoami").json()["login"], MANAGER)

    def test_email_belongs_to_one_account(self):
        with self.assertRaises(ValueError):
            app.auth.accounts.save(OTHER, "Гульбану", ["manager"], "test", active=True, email="manager1@mail.test")

    def test_forged_forwarded_header_does_not_reset_the_lockout(self):
        codes = [TestClient(app.app).post("/api/login", json={"login": MANAGER, "password": "wrong"},
                                          headers={"x-forwarded-for": f"10.0.0.{i}, 192.0.2.9"}).status_code
                 for i in range(7)]
        self.assertEqual(codes[-1], 429)

    def ask(self, login):
        email = login.replace("@entryx.kz", "@mail.test") if login.endswith("@entryx.kz") else login
        return self.client().post("/api/password/forgot", json={"email": email})

    def reset(self, token, password="Brand-new-1"):
        return self.client().post("/api/password/reset", json={"token": token, "password": password})

    def test_reset_link_works_once_and_ends_old_sessions(self):
        old_session = self.client(MANAGER)
        self.assertEqual(self.ask(MANAGER).status_code, 200)
        self.assertEqual(self.mail.sent[-1][0], "manager1@mail.test")
        token = self.mail.token()
        with app.auth.accounts.connect() as db:
            self.assertNotIn(token, "\n".join(db.iterdump()))
        for weak in ("Sh0rt!", "no-capital-1", "No-digits-here", "NoSpecial123"):  # слабый пароль ссылку не тратит
            self.assertEqual(self.reset(token, weak).status_code, 400, weak)
        self.assertIn("спецсимвол", self.reset(token, "NoSpecial123").json()["detail"])
        self.assertEqual(self.reset(token).status_code, 200)
        self.assertEqual(self.reset(token, "Yet-another-2").status_code, 400)
        self.assertEqual(old_session.get("/api/whoami").status_code, 401)
        self.client(MANAGER, "Brand-new-1")
        self.assertEqual(self.client().post("/api/login", json={"login": MANAGER, "password": PASSWORD}).status_code, 401)

    def test_reset_link_expires(self):
        self.ask("manager1@mail.test")
        token = self.mail.token()
        with patch("core_accounts.time.time", return_value=time.time() + 30 * 60 + 1):
            self.assertEqual(self.reset(token).status_code, 400)
        self.client(MANAGER)  # пароль прежний

    def test_new_link_cancels_the_previous_one(self):
        self.ask(MANAGER)
        first = self.mail.token()
        with patch("core_accounts.time.time", return_value=time.time() + 61):
            self.ask(MANAGER)
        self.assertEqual(len(self.mail.sent), 2)
        self.assertEqual(self.reset(first).status_code, 400)

    def test_repeated_requests_send_one_letter(self):
        self.assertEqual(self.ask(MANAGER).json()["message"], "Ссылка отправлена на manager1@mail.test. Она действует 30 минут.")
        again = self.ask(MANAGER)
        self.assertEqual(again.status_code, 429)
        self.assertIn("через минуту", again.json()["detail"])
        self.assertEqual(len(self.mail.sent), 1)

    def test_account_change_by_admin_cancels_the_link(self):
        self.ask(MANAGER)
        app.auth.accounts.save(MANAGER, "Новый человек", ["manager"], "test", active=False)
        self.assertEqual(self.reset(self.mail.token()).status_code, 400)

    def test_unknown_email_is_reported_and_login_is_not_accepted(self):
        # Правка Юсупа 18.12: форма спрашивает только почту и прямо говорит, что такого пользователя нет.
        unknown = self.ask("nobody@mail.test")
        self.assertEqual((unknown.status_code, unknown.json()["detail"]), (404, "Такого пользователя нет"))
        self.assertEqual(self.client().post("/api/password/forgot", json={"login": MANAGER}).status_code, 422)
        app.auth.accounts.save(OTHER, "Гульбану", ["manager"], "test", active=False, email="manager2@mail.test")
        self.assertIn("выключен", self.ask(OTHER).json()["detail"])
        self.assertEqual(self.mail.sent, [])

    def test_requests_are_limited_and_mail_must_be_configured(self):
        self.assertEqual([self.ask("nobody@mail.test").status_code for _ in range(6)][-1], 429)
        app.engine.mailer = None
        self.ip = {"x-forwarded-for": "192.0.2.200"}
        self.assertEqual(self.ask(MANAGER).status_code, 503)

    def test_pages_open_without_login(self):
        for path in ("/login", "/forgot", "/reset"):
            self.assertEqual(self.client().get(path).status_code, 200, path)


class ZStandaloneInstallation(Base):
    """Exercise the retained workflow in isolation after default-mode tests."""
    @classmethod
    def setUpClass(cls):
        flag = patch.object(app.installation_switch, 'ENABLED', True)
        flag.start()
        cls.addClassCleanup(flag.stop)
        app.configure_installations(app.app, app.crm, app.engine, app.FILES_DIR, app.service_desk)

    def setUp(self):
        super().setUp()
        for task_id, deal_id, login in (("task-mine", "deal-a", MANAGER), ("task-other", "deal-b", OTHER)):
            app.engine.store.add_task(task_id, deal_id, "SALES_NEW", 0, {"role": "manager", "card": "C"})
            app.auth.accounts.assign(task_id, deal_id, "manager", login, "test")



    def test_foreman_only_assigned_installation(self):
        login='crew-test'
        app.auth.accounts.save(login,'Бригадир',['foreman'],'test',active=True,password=PASSWORD,deal_scope=['deal-a'])
        app.auth.refresh()
        c=self.client(login)
        self.assertEqual(c.get('/app',follow_redirects=False).headers['location'],'/installation')
        self.assertEqual(c.get('/api/agents').status_code,403)
        self.assertEqual(c.get('/api/installation/deal-b').status_code,404)
        self.assertEqual(c.get('/api/installation/deal-a/flow').status_code,200)
        self.assertEqual(c.post('/api/installation/deal-a/flow',json={'version':0,'action':'finish'}).status_code,403)

    def test_installation_defect_files(self):
        admin = self.client(ADMIN)
        base = '/api/installation/deal-b'
        url = base + '/files?day=2026-12-14&kind=label'
        files = {'file': ('door.mp4', b'\x00\x00\x00\x20ftypisom')}
        self.assertEqual(admin.post(url, files=files).status_code, 422)
        with patch.object(app.crm, 'attach', return_value={'id':'video'}) as attach:
            result = admin.post(url+'&door=204', files=files)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(result.json()['synced'])
            self.assertEqual(attach.call_args.args[2], 'deal-b')
        doc = next(d for d in admin.get(base).json()['docs'] if d['id']==result.json()['id'])
        self.assertEqual(doc['door'], '204')
        self.assertEqual(doc['kind'], 'install_label')

    def test_installation_dossier(self):
        user = self.client(MANAGER)
        base = '/api/installation/deal-a'
        self.assertEqual(user.get('/installation').status_code, 200)
        self.assertEqual([p['id'] for p in user.get('/api/installation').json()['items']], ['deal-a'])
        self.assertEqual(user.get('/api/installation/deal-b').status_code, 404)
        self.assertEqual(self.client(ACCOUNTANT).get('/api/installation').status_code, 403)
        pdf = b'%PDF-1.5\nexample'
        files = {'file': ('акт.pdf', pdf)}
        url = base + '/files?day=2026-12-14&kind='
        self.assertEqual(user.post(url+'daily', files=files).status_code, 403)
        self.assertEqual(user.post(url+'avr', files={'file': ('bad.pdf', b'bad')}).status_code, 422)
        with patch.object(app.crm, 'attach', side_effect=RuntimeError('offline')):
            result = user.post(url+'avr', files=files)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertFalse(result.json()['synced'])
        uid = result.json()['id']
        path = '/files/'+uid
        self.assertEqual(user.get(path).content, pdf)
        self.assertEqual(self.client(OTHER).get(path).status_code, 404)
        self.assertEqual(self.client(ACCOUNTANT).get(path).status_code, 404)
        with patch.object(app.crm, 'attach', return_value={'id':'crm-1'}) as attach:
            self.assertTrue(user.post(base+'/retry/'+uid).json()['synced'])
            self.assertTrue(user.post(base+'/retry/'+uid).json()['synced'])
            self.assertTrue(user.post(url+'avr', files=files).json()['duplicate'])
            attach.assert_called_once_with('акт.pdf', pdf, 'deal-a')
        docs = [d for d in user.get(base).json()['docs'] if d['id']==uid]
        self.assertEqual(len(docs), 1)
        self.assertTrue(docs[0]['synced'])
        self.assertEqual(docs[0]['actor'], MANAGER)
        self.assertEqual(docs[0]['kind'], 'install_avr')

if __name__ == "__main__":
    unittest.main()
