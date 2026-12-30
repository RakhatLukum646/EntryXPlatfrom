"""Behavioral regression tests for the customer success flow. No live CRM writes."""
import copy
import io
import sys
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from engine import add_bank_days, Agents, BUSINESS_TZ, Engine, PROCESS, STEP_CATALOG, STAGES, Store, calendar_date, options_of, step_of, STEP_CATALOG, checks_of, fill
import carrier
from pto import Pto
from appdata import NOISE, card_of, crew_options, feed_of, group_text
import doc_check
import chat_docs
from chat_views import ChatViews
from tracker import all_tasks


def group_titles(node):
    """Все записи «group» из шагов процесса, на любой глубине."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("group", "overdue_group"):
                yield from [value] if isinstance(value, str) else value
            else:
                yield from group_titles(value)
    elif isinstance(node, list):
        for item in node:
            yield from group_titles(item)


class MemoryCRM:
    def __init__(self, deal):
        self.data = {"opportunities": {deal["id"]: copy.deepcopy(deal)}, "tasks": {}, "workspaceMembers": {}}
        self.files = []
        self.counter = 0

    def list(self, kind):
        return copy.deepcopy(list(self.data.get(kind, {}).values()))

    def get(self, kind, key):
        return copy.deepcopy(self.data.get(kind, {}).get(key, {}))

    def create(self, kind, value):
        self.counter += 1
        item = {**copy.deepcopy(value), "id": f"record{self.counter:06}"}
        self.data.setdefault(kind, {})[item["id"]] = item
        return copy.deepcopy(item)

    def update(self, kind, key, value):
        self.data[kind][key].update(copy.deepcopy(value))
        return self.get(kind, key)

    def delete(self, kind, key):
        self.data.get(kind, {}).pop(key, None)

    def attach(self, name, data, deal_id):
        self.files.append((name, data, deal_id))

    def open_tasks(self):
        return [t for t in self.list("tasks") if t.get("status") != "DONE"]


class FakeLaunches:
    """Запуск Entryx в СмартПТО: v1 переводится, следующие версии сравниваются с предыдущей."""

    def __init__(self):
        self.calls, self.launch = [], None

    def create(self, title, spec=None, factory=None):
        self.calls.append(("create", spec and spec[0], factory and factory[0]))
        versions = [{"number": 1, "workbook": None, "conversion": {"id": "c1", "status": "processing"}, "comparison": None}]
        if factory:
            versions.append({"number": 2, "workbook": {"name": factory[0], "url": "/kp"}, "conversion": None, "comparison": None})
        self.launch = {"id": "L1", "step": 1, "revision": 1, "completed_at": None, "initial_review": {}, "versions": versions}
        return self.launch

    def get(self, launch_id):
        return copy.deepcopy(self.launch)

    def act(self, launch_id, action, file=None, **data):
        self.calls.append((action, launch_id, file and file[0]))
        if action == "add_version":
            n = len(self.launch["versions"]) + 1
            self.launch["versions"].append({"number": n, "workbook": {"name": file[0], "url": "/kp"},
                                            "conversion": None, "comparison": {"id": f"d{n}", "status": "processing"}})
        if action == "approve_final":
            self.launch["step"] = 3
        return self.launch

    def finish_conversion(self):
        v1 = self.launch["versions"][0]
        v1["conversion"]["status"], v1["workbook"] = "done", {"name": "gladium.xlsx", "url": "/out"}
        self.launch.update(step=2, initial_review={"state": "ready", "row_count": 65, "issues": []})

    def finish_comparison(self, number, summary):
        self.finish_conversion()
        v = self.launch["versions"][number - 1]
        v["comparison"] = {"id": f"d{number}", "status": "done", "summary": summary}

    def run(self, run_id):
        return {"artifacts": [{"role": "primary_input", "artifact": {"original_filename": "in.xlsx", "download_url": "/in"}},
                              {"role": "result:version_diff", "artifact": {"original_filename": "kp_diff.xlsx", "download_url": "/diff"}}]}

    def download(self, path):
        return path.encode()


class TargetFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.deal = {"id": "project1", "name": "ЖК Атлант · ENX-152", "stage": "DOGOVOR", "doorsCount": "120",
                     "productionDue": "2000-01-01", "borderDate": "2000-01-02", "readyDate": "2000-01-03",
                     "factory": "Гладиум", "paymentDue": "2000-01-04", "originalsReceived": False}
        self.crm = MemoryCRM(self.deal)
        self.store = Store(Path(self.temp.name) / "test.db")
        self.engine = Engine(self.crm, None, self.store)
        self.mails, self.rows = [], []
        self.engine.mailer = type("M", (), {"send": lambda _, *a: self.mails.append(a)})()
        self.engine.registry = type("R", (), {"add": lambda _, row: self.rows.append(row) or "https://sheet/#A2"})()
        self.views = ChatViews(self.crm, self.engine, lambda: None)

    def tearDown(self):
        self.engine.draft_pool.shutdown()
        self.store.db.close()
        self.temp.cleanup()

    def open_rows(self):
        return [self.store.task_row(t) for t in self.store.open_task_ids()]

    def find(self, screen):
        return next((r for r in self.open_rows() if step_of(r).get("id") == screen), None)

    def test_all_tasks_lists_every_open_task_with_its_owner(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        tasks = all_tasks(self.crm, self.engine)["tasks"]
        self.assertTrue(tasks)
        self.assertEqual({t["id"] for t in tasks}, set(self.store.open_task_ids()))
        for item in tasks:
            self.assertEqual(item["person"], PROCESS["roles"][item["role"]]["person"])
            self.assertEqual(item["deal"], self.deal["name"])
            self.assertTrue(item["title"])
        self.crm.update("tasks", tasks[0]["id"], {"status": "DONE"})
        self.assertNotIn(tasks[0]["id"], [t["id"] for t in all_tasks(self.crm, self.engine)["tasks"]])

    def test_group_feed_shows_each_piece_of_news_once(self):
        for kind, text in [("group", "В группу: Сделка в «Сверке»"),
                           ("stage", "Бот перевёл сделку: «Договор с заказчиком» → «Сверка»"),
                           ("task", "Задача для Юлия: Сверить спецификацию"),
                           ("answer", "Юлия: «Отправлено»"),
                           ("problem", "Юлия: «Срок сдвигается». Причина: завод занят")]:
            self.store.log("project1", kind, text)
        feed = feed_of(self.views, self.deal)
        self.assertEqual([(e["title"], e["text"], e["prob"]) for e in feed],
                         [("Сделка в «Сверке»", "Договор и спецификация заказчика подписаны. Сверка — Юлия, 3 дня.", False), ("Юлия: «Срок сдвигается»", "завод занят", True)])
        self.assertEqual([e["next"] for e in feed], ["Юлия: сверить спецификацию", ""])

    def test_group_status_text_skips_lines_without_deal_data(self):
        deal = {**self.deal, "truckNumber": "718 KZA 01", "sntNumber": "15"}
        self.assertEqual(group_text("Машина найдена", deal), "718 KZA 01")
        self.assertEqual(group_text("СНТ выставлена: 15", deal), "До прохода границы. Номер СНТ в сделке.")
        self.assertEqual(group_text("Нет такого статуса", deal), "")
        posted = {g for stage in PROCESS["stages"] for g in group_titles(stage)}
        posted.update(s['group_on_enter'] for s in PROCESS['stages'] if s.get('group_on_enter'))
        self.assertFalse(set(PROCESS["group_texts"]) - posted, "текст для статуса, которого нет в шагах")

    def test_pto_runs_only_on_demand_and_does_not_close_the_task(self):
        files_dir = Path(self.temp.name) / "files"
        client = FakeLaunches()
        pto = Pto(self.engine, client, files_dir, "http://app")
        step = {**STEP_CATALOG["1/7"], "role": "yulia", "card": "1"}
        self.store.add_task("task1", "project1", "SVERKA", 0, step)
        with self.assertRaises(ValueError):  # без спецификации заказчика отправлять нечего
            pto.start("task1", [("kp.xlsx", b"kp")])
        self.engine.save_files("project1", "", "spec", [("spec.pdf", b"spec")], "manager", files_dir, "http://app")
        self.assertEqual(client.calls, [])
        with self.assertRaisesRegex(ValueError, "только .xlsx"):  # КП завода — только Excel Гладиума
            pto.start("task1", [("kp.pdf", b"kp")])
        pto.start("task1", [("kp.xlsx", b"kp")])
        self.assertEqual(client.calls, [("create", "spec.pdf", "kp.xlsx")])
        pto.poll()
        self.assertEqual(pto.last("task1")["status"], "running")  # v1 ещё переводится, сравнения нет
        client.finish_comparison(2, {"added": 1, "changed": 3})
        pto.poll()
        run = pto.last("task1")
        self.assertEqual((run["status"], [f["name"] for f in run["files"]]), ("done", ["kp_diff.xlsx"]))
        self.assertIn("добавлено 1, изменено 3", run["note"])
        self.assertTrue(run["link"].endswith("/entryx/launches/L1"))
        self.assertFalse([d for d in self.store.docs("project1") if d["task_id"] == "task1"])
        self.assertIn("task1", self.store.open_task_ids())
        # Новая версия от завода — в тот же запуск, сравнение с предыдущей.
        pto.start("task1", [("kp_v3.xlsx", b"kp3")])
        self.assertEqual(client.calls[-1], ("add_version", "L1", "kp_v3.xlsx"))
        self.assertEqual(pto.last("task1")["status"], "running")
        client.finish_comparison(3, {"changed": 0})
        pto.poll()
        self.assertIn("версия 3", pto.last("task1")["note"])
        # «Спецификации сходятся» утверждает последнюю версию в ПТО.
        pto.before_answer(self.store.task_row("task1"), 0)
        self.assertEqual(client.calls[-1], ("approve_final", "L1", None))

    def test_converted_file_goes_on_to_signing_and_running_conversion_blocks_it(self):
        files_dir = Path(self.temp.name) / "files"
        client = FakeLaunches()
        pto = Pto(self.engine, client, files_dir, "http://app")
        self.engine.save_files("project1", "", "spec", [("original.pdf", b"spec")], "manager", files_dir, "http://app")
        self.store.add_task("task2", "project1", "DOGOVOR", 0, {**STEP_CATALOG["1/2a"], "role": "manager", "card": "1"})
        self.crm.data["tasks"]["task2"] = {"id": "task2", "status": "TODO"}
        self.crm.update("opportunities", "project1", {"techDoors": True})  # перевод в Гладиум — для технических дверей
        pto.start("task2", [])
        with self.assertRaisesRegex(ValueError, "ещё переводит"):
            self.engine.answer("task2", 0, files_dir=files_dir)
        self.assertEqual(self.crm.get("tasks", "task2")["status"], "TODO")
        client.finish_conversion()
        pto.poll()
        self.engine.answer("task2", 0, files_dir=files_dir)
        self.assertEqual(self.store.docs("project1", "spec")[-1]["name"], "gladium.xlsx")
        self.assertEqual(len(pto.result_ids("project1")), 1)
        with self.assertRaisesRegex(ValueError, "уже закрыта"):
            self.store.db.execute("update task set done=1 where id='task2'")
            pto.start("task2", [])

    def test_yes_translate_starts_pto_itself_and_closes_task_when_file_is_ready(self):
        from engine import Pending
        files_dir = Path(self.temp.name) / "files"
        client = FakeLaunches()
        pto = Pto(self.engine, client, files_dir, "http://app")
        closed = []
        pto.on_auto = lambda task_id, idx: closed.append(self.engine.answer(task_id, idx, files_dir=files_dir))
        self.engine.save_files("project1", "", "spec", [("original.pdf", b"spec")], "manager", files_dir, "http://app")
        self.crm.update("opportunities", "project1", {"techDoors": True})
        row = self.start("1/2a", "SVERKA")
        with self.assertRaisesRegex(Pending, "Перевожу"):
            self.engine.answer(row[0], 0, files_dir=files_dir)
        self.assertEqual(client.calls, [("create", "original.pdf", None)])
        self.assertEqual(self.crm.get("tasks", row[0])["status"], "TODO")
        client.finish_conversion()
        pto.poll()
        self.assertEqual(closed[0]["reply"], "Версия Гладиум готова, лежит рядом с оригиналом. Следующий шаг: загрузить счёт и спецификацию завода — Юлия.")
        self.assertEqual(self.crm.get("tasks", row[0])["status"], "DONE")
        self.assertEqual(self.store.docs("project1", "spec")[-1]["name"], "gladium.xlsx")

    def test_flat_doors_are_not_translated(self):
        self.crm.update("opportunities", "project1", {"techDoors": False})
        row = self.start("1/2a", "SVERKA")
        res = self.engine.answer(row[0], 0)
        self.assertEqual(res["reply"], "Формат СТР пока не подключен, попросите администратора его разработать. Следующий шаг: загрузить счёт и спецификацию завода — Юлия.")

    def test_specflow_pair_and_report(self):
        import httpx
        from specflow_compare import Compare
        from zipfile import ZipFile
        folder = Path(self.temp.name) / "files"
        pto = Pto(self.engine, None, folder, "http://app")
        row = self.start("1/7", "SVERKA")
        def save(kind, name):
            self.engine.save_files("project1", "", kind, [(name, b"example")], "yulia", folder, "http://app")
        save("spec", "customer.pdf")
        ids = []
        states = iter(["PROGRESS", "SUCCESS", "FAILURE"])
        def handle(req):
            path = req.url.path
            if path.endswith("/compare"):
                ids.append(req.headers["Idempotency-Key"])
                self.assertIn(b'name="spec_file"; filename="customer.pdf"', req.content)
                self.assertIn(b'name="kp_file"; filename="factory', req.content)
                return httpx.Response(202, json={"task_id":ids[-1]})
            if "/status/" in path:
                return httpx.Response(200, json={"state":next(states)})
            if "/result/" in path:
                return httpx.Response(200, json={"summary":{"comparison_established":False,
                    "coverage":{"mismatch_groups":2}}})
            self.assertIn("/download/report/",path)
            stream = io.BytesIO()
            with ZipFile(stream,"w") as z:
                z.writestr("xl/workbook.xml","<workbook/>")
            return httpx.Response(200,content=stream.getvalue())
        with httpx.Client(base_url="http://specflow-api:8000/api/v1/",transport=httpx.MockTransport(handle)) as client:
            pto.compare = Compare(pto,client)
            def tick():
                pto.compare.lock.acquire()
                pto.compare.work()
                return pto.last(row[0])
            self.assertIsNone(tick())
            save("spec_final","factory.xlsx")
            self.assertIsNone(tick())
            pto.compare.queue(row, manual=True)
            self.assertEqual(tick()["status"],"running")
            self.assertEqual(tick()["status"],"running")
            result = tick()
            self.assertEqual(result["status"],"done")
            self.assertIn("Нет подтверждённых",result["note"])
            self.assertIn("расхождениями: 2",result["note"])
            self.assertEqual(pto.report_notes("project1")[result["files"][0]["id"]],result["note"])
            tick()
            self.assertEqual(len(ids),1)
            save("spec_final","factory2.pdf")
            self.assertEqual(tick()["status"],"done")
            self.assertEqual(len(ids),1)
            pto.compare.queue(row, manual=True)
            self.assertEqual(tick()["status"],"running")
            self.assertEqual(tick()["status"],"failed")
            self.assertEqual(len(set(ids)),2)
            self.assertIn(row[0],self.store.open_task_ids())

    def test_sverka_compares_factory_spec_already_in_deal(self):
        files_dir = Path(self.temp.name) / "files"
        client = FakeLaunches()
        pto = Pto(self.engine, client, files_dir, "http://app")
        self.engine.save_files("project1", "", "spec", [("spec.pdf", b"spec")], "manager", files_dir, "http://app")
        self.engine.save_files("project1", "t", "spec_final", [("kp.xlsx", b"kp")], "yulia", files_dir, "http://app")
        row = self.start("1/7", "SVERKA")
        pto.start(row[0], [])
        self.assertEqual(client.calls, [("create", "spec.pdf", "kp.xlsx")])
        self.assertEqual(len(self.store.docs("project1", "spec_final")), 1)  # файл завода не задвоился

    def test_manual_sverka_ignores_a_late_pto_result(self):
        pto = Pto(self.engine, None, Path(self.temp.name) / "files", "http://app")
        row = self.start("1/7", "SVERKA")
        self.store.db.execute("""INSERT INTO pto_run(id,task_id,deal_id,role,status,docs,kind)
            VALUES ('test-run',?,'project1','yulia','running','[]','compare')""", (row[0],))
        self.store.db.commit()
        pto.manual_compare(row)
        pto._finish("test-run", "done", "", note="Устаревший ответ")
        self.assertEqual(pto.last(row[0])["status"], "manual")
        self.assertEqual(self.store.db.execute("SELECT status FROM pto_run WHERE id='test-run'").fetchone()[0], "cancelled")
        from crm_ui import check_review
        check_review(self.store, row[0])

    def test_manual_return_stays_in_the_group_feed(self):
        self.store.log("project1", "group", "В группу: Сделка в «Сверке»")
        self.store.log("project1", "manual", "Сделку перевели вручную: «Сверка» → «Договор с заказчиком»")
        self.assertEqual([e["title"] for e in feed_of(self.views, self.deal)],
                         ["Сделка в «Сверке»", "Сделка в «Договор с заказчиком»"])

    def test_pto_button_is_shown_only_on_steps_that_need_the_service(self):
        row = ("task1", "project1", "SVERKA", 0, "yulia", "1", 0, None)
        step = {"id": "1/7", "title": "Сверить и загрузить спецификацию", "options": [{"label": "Загрузить"}]}
        card = card_of(self.views, step, self.deal, row)  # шаг из базы без `pto` — берётся из процесса
        self.assertEqual((card["service"]["kind"], card["service"]["url"], card["service"]["ready"]),
                         ("specification", PROCESS["pto_url"], False))
        other = card_of(self.views, {**step, "id": "1/1"}, self.deal, row)
        self.assertIsNone(other["service"])

    def answer(self, row, opt=0, overrides=None):
        step = step_of(row)
        fields = {}
        for f in step.get("fields", []):
            fields[f["key"]] = ("2000-01-01" if f.get("type") == "date" else "09:00" if f.get("type") == "time"
                                else "120" if f.get("type") == "number" else f["choices"][0] if f.get("choices")
                                else "СНТ-1" if f.get("pattern") else "Значение")
        if "trucksPlanned" in fields:
            fields["trucksPlanned"] = "1"
        if any(f.get("choices_from") == "carriers" for f in step.get("fields", [])):
            fields.update(carrierName="Добавить ТОО", newCarrierName="ТОО Тест", newCarrierBin="123456789012")
        fields.update(overrides or {})
        kinds = options_of(step)[opt].get("upload") or []
        kinds = [kinds] if isinstance(kinds, str) else kinds
        files = [(f"{k}.mp4" if k == "storage_video" else f"{k}.pdf", b"%PDF-test", k) for k in kinds]
        shown = self.engine.trucks.view(self.crm.get("opportunities", row[1]) or {}, step)  # что видно в карточке
        checks = checks_of(step, shown)  # человек отмечает все пункты
        result = self.engine.answer(row[0], opt, checks=checks, fields=fields, files=files,
                                    files_dir=Path(self.temp.name) / "files")
        if not result.get("kept"):
            self.engine.on_task_done(row[0])
        return result

    def start(self, screen, stage="IZGOTOVLENIE", wave=0):
        self.crm.update("opportunities", self.deal["id"], {"stage": stage})
        self.store.set_deal(self.deal["id"], stage, wave)
        self.engine.create_tasks(self.crm.get("opportunities", self.deal["id"]), STAGES[stage], wave, [STEP_CATALOG[screen]])
        return self.find(screen)

    def test_shared_v4_limit_and_legacy_bill(self):
        self.store.log("project1", "stage", "Сверка")
        since = datetime.fromisoformat(self.store.stage_since("project1"))
        row = self.start("1/6", "SVERKA")
        expected = since + timedelta(days=3)
        self.assertEqual(datetime.fromisoformat(self.crm.get("tasks",row[0])["dueAt"]), expected)
        legacy = step_of(row)
        legacy["fields"] = [dict(f, required=False) for f in legacy["fields"] if f["key"] != "invoiceNumber"]
        self.store.db.execute("UPDATE task SET spec=? WHERE id=?", (json.dumps(legacy),row[0]))
        fields = {f["key"]: f for f in step_of(self.store.task_row(row[0]))["fields"]}
        self.assertIn("invoiceNumber", fields)
        self.assertTrue(fields["factoryReadyDate"]["required"])
        with self.assertRaisesRegex(ValueError, "дату готовности"):
            self.engine.answer(row[0],0,files=[("bill.pdf",b"1","factory_bill"),("spec.pdf",b"2","spec_final")])
        self.assertEqual(self.crm.get("tasks",row[0])["status"], "TODO")
        next_row = self.start("1/7", "SVERKA")
        self.assertEqual(datetime.fromisoformat(self.crm.get("tasks",next_row[0])["dueAt"]), expected)

    def test_bill_prefill_separates_invoice_order_and_payment_date(self):
        text = "Счёт на оплату № 612-А от 09.12.2026\nОплатить до 14.12.2026\nСтоимость заказа: 120 000\nАванс 30%"
        values = doc_check.check(text, {}, "invoice", "factory_bill")["prefill"]
        self.assertEqual(values["invoiceNumber"], "612-А")
        self.assertEqual(values["factoryBillDate"], "2026-12-09")
        self.assertEqual(values["factoryBillSum"], "120000")
        self.assertEqual(values["factoryAdvanceSum"], "36000")
        self.assertNotIn("factoryReadyDate", values)
        self.assertNotIn("orderNumber", values)
        spec = "Спецификация № 77\nНомер заказа: А-15\nГотовность: 23.12.2026"
        values = doc_check.check(spec, {}, "spec", "spec_final")["prefill"]
        self.assertEqual(values["factoryReadyDate"], "2026-12-23")
        self.assertEqual(values["orderNumber"], "А-15")

    def test_upgrade_skips_deleted_deal_without_closing_or_creating_tasks(self):
        import json
        row = self.start("1/1", stage="DOGOVOR")
        legacy = dict(step_of(row))
        legacy.pop("title", None)
        legacy.pop("id", None)
        self.store.db.execute("UPDATE task SET spec=? WHERE id=?", (json.dumps(legacy), row[0]))
        self.store.db.commit()
        before = copy.deepcopy(self.crm.data["tasks"])
        del self.crm.data["opportunities"][self.deal["id"]]
        self.assertEqual(self.engine.upgrade(), 0)
        self.assertEqual(self.crm.data["tasks"], before)
        self.assertIn(row[0], self.store.open_task_ids())

    def test_create_task_rejects_missing_deal_before_crm_write(self):
        before = copy.deepcopy(self.crm.data)
        step = STEP_CATALOG["1/1"]
        with self.assertRaises(ValueError):
            self.engine._create_task({}, STAGES["DOGOVOR"], 0, step, Agents._template(step, {}))
        self.assertEqual(self.crm.data, before)

    def test_deal_name_in_the_chat_prefix_is_not_read_as_a_value(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        row = self.find("1/1")
        self.views.fill("manager", "По сделке «ТЕСТ 2.1»: двери технические, аванс нужен")
        self.assertNotIn("customerAdvanceDue", self.store.draft(row[0]))
        self.assertEqual(self.store.draft(row[0])["techDoors"], "Технические")

    def test_chat_text_fills_card_fields_and_closes_save_only_step(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        row = self.find("1/1")
        reply = self.views.fill("manager", "двери технические, аванс не нужен, оплата 20 дней")
        self.assertIn("Записал в карточку", reply)
        self.assertIn("в карточке выбраны файлы: Договор", reply)  # файлы из чата не передать — карточка ждёт их
        self.assertIn(row[0], self.store.open_task_ids())
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        values = {f["key"]: f["value"] for f in card["fields"]}
        self.assertEqual((values["techDoors"], values["needCustomerAdvance"], values["paymentDays"]),
                         ("Технические", "Не нужен", "20"))
        self.assertIsNone(self.views.fill("manager", "какие у меня задачи?"))  # вопрос — ассистенту
        # Форма прислала пустые поля (человек их не трогал) — берём написанное в чате.
        self.engine.answer(row[0], 0, fields={"techDoors": "", "needCustomerAdvance": "", "paymentDays": ""},
                           files=[("c.pdf", b"c", "contract"), ("s.pdf", b"s", "spec")],
                           files_dir=Path(self.temp.name) / "files")
        self.engine.on_task_done(row[0])
        deal = self.crm.get("opportunities", "project1")
        self.assertEqual((deal["techDoors"], deal["needCustomerAdvance"], deal["paymentDays"]), (True, False, "20"))
        self.assertEqual(self.store.draft(row[0]), {})
        # Карточка только из полей закрывается прямо из чата, когда все поля известны.
        card = self.find("1/3")
        reply = self.views.fill("manager", "адрес: Астана, Туран 55; начальник участка: Ерлан +7 701 1234567; "
                                           "наша ТОО Entryx https://2gis.kz/astana/geo/1")
        self.assertTrue(reply.startswith("Готово:"), reply)
        self.assertNotIn(card[0], self.store.open_task_ids())
        self.assertEqual(self.crm.get("opportunities", "project1")["objectAddress"], "Астана, Туран 55")

    def test_date_not_understood_is_not_passed_to_the_assistant(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        row = self.find("1/1")
        reply = self.views.fill("manager", "аванс на следующей неделе")
        self.assertIn("не понял и не записал", reply)
        self.assertIn("не изменилась", reply)
        self.assertEqual(self.store.draft(row[0]), {})
        reply = self.views.fill("manager", "двери технические, аванс до конца декабря")
        self.assertIn("Записал в карточку", reply)
        self.assertIn("не понял и не записал", reply)
        self.assertIsNone(self.views.fill("manager", "завтра позвоню заказчику"))

    def test_logistics_request_is_filled_from_the_deal(self):
        self.crm.update("opportunities", "project1", {"doorsCount": "200", "techDoors": True,
                                                      "objectAddress": "Астана, Туран 55", "borderDate": "", "readyDate": ""})
        texts = {"factory_invoice": "Счёт на оплату № 1656 от 01.12.2026", "spec_final": "Заказ № ENX-300"}
        self.engine.doc_text = lambda deal_id, kind: texts.get(kind, "")
        row = self.start("3/1", stage="PODGOTOVKA", wave=1)
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        values = {f["key"]: f["value"] for f in card["fields"]}
        self.assertEqual(values["pickupAddress"], "Завод Гладиум")
        self.assertEqual(values["cargoDescription"], "200 дверей, технические")
        self.assertEqual(values["truckCount"], "2 фуры 20 т, тент")
        self.assertEqual(values["invoiceNumber"], "1656")
        self.assertNotIn("orderNumber", values)  # «Заказ» из заявки Юли убран
        self.assertEqual(card["checks"], [])
        # Дата из чата меняет поле, но заявку отправляет человек.
        self.crm.update("opportunities", "project1", {"gisLink": "https://2gis.kz/a", "siteChief": "Ерлан",
                                                      "ourCompany": "Entryx"})
        reply = self.views.fill("zakupka", "готовность в следующую пятницу")
        self.assertIn("Записал в карточку", reply)
        self.assertIn(row[0], self.store.open_task_ids())
        self.assertIn("productionDue", self.store.draft(row[0]))
        # Отправка без ввода: пустые поля берутся из подсказок и записываются в сделку.
        self.engine.answer(row[0], 0, fields={})
        deal = self.crm.get("opportunities", "project1")
        self.assertEqual(deal["cargoDescription"], "200 дверей, технические")
        self.assertEqual(deal["invoiceNumber"], "1656")

    def test_truck_card_has_route_due_date_phone_and_money(self):
        self.crm.update("opportunities", "project1", {"productionDue": "2026-12-25", "pickupAddress": "Белгород",
                                                      "objectAddress": "Астана", "truckCount": "1 фура"})
        row = self.start("3/2", stage="PODGOTOVKA", wave=2)
        deal = self.crm.get("opportunities", "project1")
        info = {i["label"]: i["value"] for i in card_of(self.views, step_of(row), deal, row)["info"]}
        self.assertEqual(info["Маршрут"], "Белгород → Астана")
        self.assertEqual(info["Количество и тип машин"], "1 фура")
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith("2026-12-18"))
        keys = [f["key"] for f in step_of(row)["fields"]]
        self.assertNotIn("driverPhone", keys)  # водитель и машина — на следующем шаге, после документов
        card = card_of(self.views, step_of(row), deal, row)
        self.assertEqual([f for f in card["fields"] if f["key"] == "carrierName"][0]["choices"], ["Добавить ТОО"])
        with self.assertRaises(ValueError):  # новое ТОО без БИН не принимаем
            self.engine.answer(row[0], 0, fields={"carrierName": "Добавить ТОО", "newCarrierName": "Демо-Транс",
                                                  "transportCost": "2400000"})
        res = self.engine.answer(row[0], 0, fields={"carrierName": "Добавить ТОО", "newCarrierName": "Демо-Транс",
                                                    "newCarrierBin": "123 456 789 012", "transportCost": "2400000"})
        self.assertEqual(res["fields"]["transportCost"], "2 400 000")
        saved = self.crm.get("opportunities", "project1")
        self.assertEqual((saved["transportCost"], saved["carrierName"]), ("2400000", "Демо-Транс"))
        self.assertNotIn("newCarrierBin", saved)
        self.assertEqual(self.engine.store.carriers(), ["Демо-Транс"])  # в следующей заявке он уже в списке

    def test_truck_documents_need_both_photos_and_driver_data(self):
        row = self.start("3/5", stage="PODGOTOVKA", wave=2)
        step = step_of(row)
        self.assertEqual(step["options"][0]["upload"], ["truck_passport", "driver_license"])
        self.assertEqual([f["key"] for f in step["fields"]], ["driverName", "truckNumber", "driverPhone"])
        files_dir = Path(self.temp.name) / "files"
        with self.assertRaises(ValueError):
            self.engine.answer(row[0], 0, files=[("a.pdf", b"%PDF", "carrier_requisites")], files_dir=files_dir)

    def test_menu_is_not_accepted_as_truck_document(self):
        menu = "Меню кафе. Борщ 1200, плов 1800, чай 300"
        for slot in ("carrier_requisites", "truck_passport", "driver_license"):
            self.assertFalse(doc_check.check(menu, {}, slot, slot)["ok"], slot)
        good = {"carrier_requisites": "ИП Демо-Транс, ИИН 900101300123, IBAN KZ12345678901234567A",
                "truck_passport": "Свидетельство о регистрации транспортного средства, VIN X123",
                "driver_license": "Водительское удостоверение AB 123456"}
        for slot, text in good.items():
            self.assertTrue(doc_check.check(text, {}, slot, slot)["ok"], slot)

    def test_carrier_contract_card_reads_requisites_and_builds_draft(self):
        requisites = ("ИП «Демо-Транс»\nИИН: 900101300123\nБанк: АО «Народный Банк Казахстана»\n"
                      "ИИК: KZ12 3456 7890 1234 567A\nБИК: HSBKKZKX\n"
                      "Адрес: г. Астана, ул. Сыганак, 5, тел. +7 701 000 00 00")
        self.engine.doc_text = lambda deal_id, kind: requisites if kind == "carrier_requisites" else ""
        self.crm.update("opportunities", "project1", {"ourCompany": "Entryx", "carrierName": "ИП «Демо-Транс»",
                                                     "transportCost": "2400000", "driverName": "Ахметов Б.",
                                                     "truckNumber": "123 ABC", "productionDue": "2099-12-25",
                                                     "pickupAddress": "Белгород", "objectAddress": "Астана",
                                                     "readyDate": ""})
        row = self.start("4/1", stage="PODGOTOVKA", wave=3)
        step, deal = step_of(row), self.crm.get("opportunities", "project1")
        card = card_of(self.views, step, deal, row)
        info = {i["label"]: i["value"] for i in card["info"]}
        self.assertEqual(info["Наша ТОО"], "ТОО «ENTRYX»")
        self.assertEqual(info["БИН/ИИН перевозчика"], "900101300123")
        self.assertEqual(info["ИИК"], "KZ12 3456 7890 1234 567A")
        self.assertEqual(info["Банк"], "АО «Народный Банк Казахстана»")
        self.assertEqual(info["Адрес перевозчика"], "г. Астана, ул. Сыганак, 5")
        self.assertNotIn("Не нашёл в реквизитах", info)
        self.assertEqual(card["checks"], [])
        self.assertTrue(card["draft"])
        shown = {**deal, **self.engine.suggested(step, deal)}
        data = carrier.contract(lambda text: fill(text, shown) or "")
        doc = Document(io.BytesIO(data))
        text = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for c in t.rows[0].cells])
        for part in ("ЧЕРНОВИК", "ТОО «ENTRYX»", "2 400 000", "Белгород → Астана", "900101300123", "123 ABC"):
            self.assertIn(part, text)
        self.assertIn("Срок доставки: 1 января 2100.", text)  # погрузка + дорога
        early = {**shown, "readyDate": "2099-12-15"}  # доставка раньше погрузки — в договоре пустая строка
        self.assertEqual(fill("{haulDeliveryDate|—}", early), "—")
        self.assertEqual(fill("{haulDeliveryDate|—}", {**shown, "readyDate": "2099-12-28"}), "28 декабря 2099")
        self.assertEqual(carrier.facts("")["carrierMissing"],
                         "БИН/ИИН, счёт (ИИК), банк, БИК, адрес — сверьте с файлом реквизитов")
        # Своя редакция Светланы сохраняется, задача остаётся открытой.
        files_dir = Path(self.temp.name) / "files"
        res = self.engine.answer(row[0], 1, files=[("мой.docx", b"d", "carrier_draft")], files_dir=files_dir)
        self.assertTrue(res["kept"])
        self.assertIn("мой.docx", [d["name"] for d in card_of(self.views, step, deal, row)["docs"]])

    def test_truck_photos_are_told_apart_and_read_for_sveta(self):
        answers = {b"passport": {"doc_type": "truck_passport", "plates": ["123 ABC 01", "45 AAA 01"], "vin": "VIN123"},
                   b"license": {"doc_type": "driver_license", "driver_name": "Ахметов Болат",
                                "driver_iin": "900101300123", "license_number": "AB 123456", "driver_iin_extra": "x"},
                   b"requisites": {"doc_type": "carrier_requisites", "bin": "900101300123", "bank": "АО «Банк»"},
                   b"menu": {"doc_type": "other"}}
        model = type("M", (), {"check": lambda _, name, data: answers[data]})()
        checker = doc_check.Checker(self.store, None, None, model)
        out = checker.run("p.jpg", b"passport", "truck_passport")
        self.assertTrue(out["ok"])
        self.assertIn("123 ABC 01, 45 AAA 01", out["message"])
        wrong = checker.run("l.jpg", b"license", "truck_passport")
        self.assertFalse(wrong["ok"])
        self.assertIn("Похоже, это удостоверение водителя", wrong["message"])
        self.assertFalse(checker.run("m.jpg", b"menu", "driver_license")["ok"])
        self.assertNotIn("driverIin", carrier.read_model("driver_license", {"driver_iin": "123"}))
        checker.run("l.jpg", b"license", "driver_license")
        checker.run("r.jpg", b"requisites", "carrier_requisites")

        files_dir = Path(self.temp.name) / "files"

        def doc_model(deal_id, kind):
            for doc in reversed(self.store.docs(deal_id, kind)):
                path = next((files_dir / deal_id).glob(f"{doc['id']}_*"))
                if res := checker.truck(path.read_bytes()):
                    return res
            return {}

        self.engine.doc_model = doc_model
        row = self.start("3/5", stage="PODGOTOVKA", wave=2)
        self.engine.answer(row[0], 0, files=[("r.jpg", b"requisites", "carrier_requisites"),
                                             ("p.jpg", b"passport", "truck_passport"),
                                             ("l.jpg", b"license", "driver_license")], files_dir=files_dir,
                           fields={"driverName": "Ахметов Б.", "truckNumber": "123 ABC", "driverPhone": "+7 701 000 00 00"})
        doc = self.store.docs("project1", "truck_data")[-1]
        text = next((files_dir / "project1").glob(f"{doc['id']}_*")).read_bytes().decode("utf-8-sig")
        for part in ("123 ABC 01", "Ахметов Болат", "900101300123", "AB 123456", "АО «Банк»"):
            self.assertIn(part, text)
        for screen in ("4/1", "4/3"):
            row = self.start(screen, stage="PODGOTOVKA", wave=3)
            card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
            info = {i["label"]: i["value"] for i in card["info"]}
            self.assertEqual(info["ИИН водителя"], "900101300123")
            self.assertIn(doc["id"], [d["id"] for d in card["docs"]])
            if screen == "4/1":
                self.assertEqual(info["БИН/ИИН перевозчика"], "900101300123")

    def test_signed_carrier_contract_waits_until_loading_and_can_be_postponed(self):
        self.crm.update("opportunities", "project1", {"productionDue": "2099-12-25"})
        row = self.start("4/1", stage="PODGOTOVKA", wave=3)
        self.answer(row, 0)
        row = self.find("4/4")
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith("2099-12-24"))
        tomorrow = (datetime.now(BUSINESS_TZ).date() + timedelta(days=1)).isoformat()
        self.assertTrue(self.engine.answer(row[0], 2)["kept"])
        with self.assertRaisesRegex(ValueError, "Уже передано"):  # второе нажатие — не второе событие
            self.engine.answer(row[0], 2)
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        # дальний срок напоминание не сокращает
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith("2099-12-24"))
        self.assertEqual(step_of(self.store.task_row(row[0]))["_remind"], tomorrow)
        pushes = [r for r in self.open_rows() if step_of(r).get("branch") == "carrier_push"]
        self.assertEqual(len(pushes), 1)

    def test_remind_tomorrow_moves_a_deadline_that_is_already_close(self):
        today = datetime.now(BUSINESS_TZ).date()
        self.crm.update("opportunities", "project1", {"productionDue": today.isoformat()})
        row = self.start("4/4", stage="PODGOTOVKA", wave=3)
        self.engine.answer(row[0], 1)
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith((today + timedelta(days=1)).isoformat()))

    def test_loading_day_problems_have_their_own_buttons(self):
        row = self.start("5/8", stage="POGRUZKA", wave=1)
        today = datetime.now(BUSINESS_TZ).date().isoformat()
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith(today))
        with self.assertRaisesRegex(ValueError, "Почему не грузят"):
            self.press("5/8", "Не грузят / проблема")
        self.assertTrue(self.press("5/8", "Не грузят / проблема", reason="Нет фурнитуры")["kept"])
        [red] = [r for r in self.open_rows() if step_of(r).get("branch") == "loading_problem"]
        self.assertEqual(red[4], "zhenya")
        row = self.start("5/18", stage="POGRUZKA", wave=1)
        self.press("5/18", "Есть ошибка", reason="Фрамуг на 2 меньше")
        self.assertTrue(any(step_of(r).get("branch") == "vedomost_fix" for r in self.open_rows()))

    def test_driver_coming_at_another_time_reaches_the_buyer(self):
        self.crm.update("opportunities", "project1", {"pickupAddress": "г. Белгород, Заводская 1", "factory": "Гладиум"})
        row = self.start("5/2", stage="POGRUZKA")
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("Белгород", card["message"])
        self.press("5/2", "Сохранить адрес и контакт", fields={"factoryContact": "Олег, +7 900 000 00 00"})
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("Олег", card["message"])
        with self.assertRaisesRegex(ValueError, "Во сколько"):
            self.press("5/2", "Другое время")
        self.press("5/2", "Другое время", reason="Приедет в 11:00")
        [task] = [r for r in self.open_rows() if step_of(r).get("branch") == "driver_time"]
        self.assertEqual(task[4], "yulia")
        shown = NOISE.sub("", self.crm.get("tasks", task[0])["bodyV2"]["markdown"])  # то, что видно в приложении
        self.assertIn("11:00", shown)
        self.assertIsNotNone(self.find("5/5"))

    def test_late_driver_time_is_passed_even_if_the_buyer_already_chases_him(self):
        self.start("5/2", stage="POGRUZKA")
        self.press("5/2", "Не отвечает", reason="Не берёт трубку")
        self.press("5/2", "Будет в 8:00")
        self.press("5/5", "Опаздывает", reason="Будет в 14:00")
        [task] = [r for r in self.open_rows() if step_of(r).get("branch") == "driver_eta"]
        self.assertIn("14:00", self.crm.get("tasks", task[0])["bodyV2"]["markdown"])

    def test_loading_order_card_has_no_layout_file(self):
        row = self.start("5/1", stage="POGRUZKA")
        self.assertFalse(step_of(row).get("docs"))

    def test_carrier_requisites_with_a_loose_account_and_another_name(self):
        text = ("ТОО «Демо-Транс», БИН 990000000001, АО «Тест Банк», ИИК (IBAN): KZ00 ТЕСТ 0000 0001, БИК TESTKZKA\n"
                "Адрес: г. Алматы, ул. Тестовая, 1. Директор: Петров П.")
        facts = carrier.facts(text)
        self.assertEqual(facts["carrierAddress"], "г. Алматы, ул. Тестовая, 1")
        self.assertTrue(facts["carrierIik"].startswith("KZ00"))
        self.assertIn("не по форме", facts["carrierMissing"])
        self.assertEqual(facts["carrierFileName"], "Демо-Транс")
        self.assertIn("«Тест Транс»", carrier.name_conflict(facts["carrierFileName"], "ТОО «Тест Транс»"))
        self.assertEqual(carrier.name_conflict(facts["carrierFileName"], "ТОО Демо-Транс"), "")

    def test_contract_without_visible_signatures_needs_a_human_tick(self):
        bad = {"status": "done", "ok": False, "text": "Подписей не видно."}
        self.assertIn("отметьте", doc_check.seal_refusal(bad, ["Подпись перевозчика"]))
        self.assertIn("Ещё проверяю", doc_check.seal_refusal({"status": "running"}, ["Наша подпись"]))
        self.assertEqual(doc_check.seal_refusal(bad, []), "")
        self.assertEqual(doc_check.seal_refusal({"status": "done", "ok": True}, ["Наша подпись"]), "")
        for wrong in ("СЧЁТ НА ОПЛАТУ № 5. Итого к оплате: 100 000", "МЕНЮ КАФЕ. Суп 900, плов 1500."):
            self.assertFalse(doc_check.check(wrong, {}, None, "carrier_contract")["ok"], wrong)
        for right in ("ДОГОВОР-ЗАЯВКА № 15 на перевозку груза. Перевозчик: ТОО «Демо-Транс».",
                      "Договор перевозки груза № 5. Предмет договора: доставка."):
            self.assertTrue(doc_check.check(right, {}, None, "carrier_contract")["ok"], right)

    def test_factory_letter_carries_driver_data(self):
        self.crm.update("opportunities", "project1", {"driverName": "Ахметов Б.", "driverPhone": "+7 701 000 00 00",
                                                     "truckNumber": "123 ABC", "carrierName": "Демо-Транс"})
        row = self.start("4/7", stage="PODGOTOVKA", wave=3)
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        for part in ("Ахметов Б.", "+7 701 000 00 00", "123 ABC", "Демо-Транс"):
            self.assertIn(part, card["mail"]["body"])
        self.assertEqual({i["label"]: i["value"] for i in card["info"]}["Машина и номер"], "123 ABC")

    def test_carrier_contract_needs_both_signatures_only(self):
        res = {"customer_signature": "yes", "supplier_signature": "yes", "customer_stamp": "no", "both_only": True}
        self.assertEqual(doc_check.seal_text(res), ("Подписи обеих сторон есть", True))
        self.assertFalse(doc_check.seal_text({**res, "supplier_signature": "no"})[1])

    def test_contract_card_takes_both_files_and_sets_flags(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        row = self.find("1/1")
        files_dir = Path(self.temp.name) / "files"
        with self.assertRaisesRegex(ValueError, "Спецификация"):  # одного договора мало
            self.engine.answer(row[0], 0, fields={"techDoors": "Технические", "needCustomerAdvance": "Нужен", "paymentDays": "15"},
                               files=[("c.pdf", b"c", "contract")], files_dir=files_dir)
        with self.assertRaisesRegex(ValueError, "выберите вариант"):
            self.engine.answer(row[0], 0, fields={"techDoors": "Деревянные", "needCustomerAdvance": "Нужен", "paymentDays": "15"},
                               files=[("c.pdf", b"c", "contract"), ("s.pdf", b"s", "spec")], files_dir=files_dir)
        self.engine.answer(row[0], 0, fields={"techDoors": "Технические", "needCustomerAdvance": "Нужен", "paymentDays": "15"},
                           files=[("c.pdf", b"c", "contract"), ("s.pdf", b"s", "spec")], files_dir=files_dir)
        self.engine.on_task_done(row[0])
        deal = self.crm.get("opportunities", "project1")
        self.assertIs(deal["techDoors"], True)
        self.assertIs(deal["needCustomerAdvance"], True)
        self.assertEqual([d["kind"] for d in self.store.docs("project1")], ["contract", "spec"])
        self.assertTrue(any(step_of(r).get("card") == "1б" for r in self.open_rows()))  # аванс нужен — задача Данилу

    def test_supplier_comments_go_by_letter_and_do_not_stick_to_the_next_button(self):
        row = self.start("1/7", "SVERKA")
        files_dir = Path(self.temp.name) / "files"
        res = self.engine.answer(row[0], 1, reason="не тот размер", fields={"factoryEmail": "zavod@example.com"},
                                 files_dir=files_dir)
        self.assertIn("Комментарии ушли письмом на zavod@example.com", res["reply"])
        self.assertIn("не тот размер", self.mails[-1][2])
        self.engine.answer(row[0], 0, reason="не тот размер", files_dir=files_dir)  # «сходятся» — без причины
        self.assertNotIn("не тот размер", self.store.answers("project1", ["yulia"])[-1]["data"]["reason"])

    def test_supplier_comments_without_mail_say_so(self):
        self.engine.mailer = None
        row = self.start("1/7", "SVERKA")
        res = self.engine.answer(row[0], 1, reason="не тот цвет")
        self.assertIn("почта бота не подключена", res["reply"])
        self.assertTrue(res["kept"])

    def test_advance_sum_comes_from_the_bill_and_letter_names_order_and_sum(self):
        bill = "СЧЁТ НА ОПЛАТУ № 5500\nСумма: 12 000 000 тенге\nАванс 30%: 3 600 000 тенге\nГотовность: 12.12.2026"
        self.engine.doc_text = lambda deal_id, kind: bill if kind == "factory_bill" else ""
        row = self.start("1а/2", "AVANS_ZAVOD")
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertEqual({f["key"]: f["value"] for f in card["fields"]}["factoryAdvanceSum"], "3600000")
        mail = STEP_CATALOG["1а/7"]["mail"]["body"]
        text = fill(mail, {"name": "ЖК", "person": "Юлия", "orderNumber": "5500", "factoryAdvanceSum": "3600000"}).replace("\u00a0", " ")
        self.assertIn("заказ завода № 5500 аванс 3 600 000 ₸ оплачен", text)
        self.assertIn("По заказу ЖК аванс оплачен", fill(mail, {"name": "ЖК", "person": "Юлия"}))

    def test_postponed_advance_returns_to_madina_on_the_chosen_day(self):
        row = self.start("1а/3", "AVANS_ZAVOD", wave=1)
        with self.assertRaisesRegex(ValueError, "напомнить через"):
            self.engine.answer(row[0], 1, reason="нет денег")
        self.engine.answer(row[0], 1, reason="нет денег", fields={"fadvDays": "3"})
        self.engine.on_task_done(row[0])
        due = (datetime.now(BUSINESS_TZ).date() + timedelta(days=3)).isoformat()
        self.assertEqual(self.crm.get("opportunities", "project1")["factoryAdvanceRemindOn"], due)
        retry = next(r for r in self.open_rows() if r[4] == "madina")
        self.assertFalse(self.engine.available(step_of(retry), self.crm.get("opportunities", "project1")))

    def test_advance_payments_cannot_close_without_a_file(self):
        for screen in ("1/1б", "1/7б", "1а/6"):
            self.assertTrue(options_of(STEP_CATALOG[screen])[0]["slot"])
            self.assertTrue(options_of(STEP_CATALOG[screen])[0]["upload"])

    def test_chat_gives_links_to_deal_documents(self):
        files_dir = Path(self.temp.name) / "files"
        for kind in ("contract", "factory_bill", "factory_invoice"):
            self.engine.save_files("project1", "", kind, [(f"{kind}.pdf", b"%PDF")], "yulia", files_dir, "")
        ask = lambda q, scope="": chat_docs.answer(q, scope, self.crm.list("opportunities"), self.store.docs, "http://app")
        listed = ask("какие документы есть?", "project1")
        self.assertEqual(listed.count("](http://app/files/"), 3)
        bill = ask("дай мне счет завода по ЖК Атлант")
        self.assertIn("factory_bill.pdf", bill)
        self.assertNotIn("contract.pdf", bill)
        self.assertIn("такого документа нет", ask("скинь техпаспорт", "project1"))
        self.assertIn("По какой сделке", ask("какие документы есть?"))
        for question in ("о чем этот договор?", "какая дата подписания договора?", "какие документы нужны для монтажа?",
                         "дай черновик письма", "где груз?"):
            self.assertIsNone(ask(question, "project1"), question)

    def test_registry_date_is_stamped_for_madina(self):
        row = self.start("1а/2", "AVANS_ZAVOD")
        self.answer(row, 0, {"factoryAdvanceSum": "500000", "factoryAdvanceDue": "2099-01-05"})
        deal = self.crm.get("opportunities", "project1")
        self.assertRegex(deal["factoryInvoiceRegistered"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(self.rows[0]["amount"], "500000")
        self.assertEqual(self.rows[0]["supplier"], "Гладиум")
        self.assertEqual(deal["registryLink"], "https://sheet/#A2")
        self.assertIn("Реестр: https://sheet/#A2", group_text("Счёт на аванс заводу в реестре", deal))

    def test_registry_not_connected_leaves_manual_button(self):
        self.engine.registry = None
        row = self.start("1а/2", "AVANS_ZAVOD")
        with self.assertRaisesRegex(ValueError, "Уже в реестре"):
            self.answer(row, 0)
        self.answer(row, 1)
        self.assertIsNone(self.find("1а/2"))

    def test_ready_to_launch_letter_goes_with_both_signed_specs(self):
        files_dir = Path(self.temp.name) / "files"
        for kind in ("spec", "spec_final"):
            self.engine.save_files("project1", "", kind, [(f"{kind}.pdf", b"%PDF")], "manager", files_dir, "")
        row = self.start("1/16", "PODPIS", wave=2)
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("ЖК Атлант", card["mail"]["subject"])
        self.assertIn("Юлия, Entryx", card["mail"]["body"])
        self.assertEqual([f["name"] for f in card["mail"]["files"]], ["spec.pdf", "spec_final.pdf"])
        self.answer(row, 0, {"factoryEmail": "zakaz@zavod.kz"})
        to, subject, body, paths = self.mails[0]
        self.assertEqual(to, "zakaz@zavod.kz")
        self.assertEqual([p.name.split("_", 1)[1] for p in paths], ["spec.pdf", "spec_final.pdf"])
        self.assertIsNotNone(self.find("1/17"))

    def test_launch_not_confirmed_reminds_after_given_days(self):
        row = self.start("1а/8", "AVANS_ZAVOD", wave=3)
        with self.assertRaisesRegex(ValueError, "Напомнить через"):
            self.engine.answer(row[0], 1, fields={"launchRemindDays": ""}, reason="завод молчит")
        self.engine.answer(row[0], 1, fields={"launchRemindDays": "3"}, reason="завод молчит")
        deal = self.crm.get("opportunities", "project1")
        expected = (datetime.now(BUSINESS_TZ).date() + timedelta(days=3)).isoformat()
        self.assertEqual(deal["launchRemindOn"], expected)
        remind = self.find("launch_remind") or next(r for r in self.open_rows() if step_of(r).get("branch") == "launch_remind")
        self.assertFalse(self.engine.available(step_of(remind), deal))  # появится только через 3 дня

    def test_group_post_is_shown_under_the_answer_in_deal_chat(self):
        from appdata import answers_of
        row = self.start("1а/7", "AVANS_ZAVOD", wave=3)
        self.answer(row, 1)
        log = answers_of(self.views, self.deal, ["yulia"])
        self.assertEqual(log[-1]["posted"], ["Аванс заводу оплачен"])


    def test_payment_date_is_counted_from_signed_invoices(self):
        self.crm.update("opportunities", "project1", {"paymentDays": "15", "paymentDue": ""})
        row = self.start("12/1", "NAKLADNYE")
        self.answer(row)
        expected = add_bank_days(datetime.now(BUSINESS_TZ).date(), 15).isoformat()  # срок в договоре — банковские дни
        self.assertEqual(self.crm.get("opportunities", "project1")["paymentDue"], expected)

    def test_moved_date_moves_due_of_open_tasks(self):
        self.crm.update("opportunities", "project1", {"productionDue": "2099-01-10"})
        row = self.start("5/1", "POGRUZKA")
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith("2099-01-09T18:00"))
        self.crm.update("opportunities", "project1", {"productionDue": "2099-02-20"})
        self.engine.refresh_due(self.crm.get("opportunities", "project1"))
        self.assertTrue(self.crm.get("tasks", row[0])["dueAt"].startswith("2099-02-19T18:00"))

    def open_screen(self, screen):
        return [r for r in self.open_rows() if step_of(r).get("id") == screen]

    def start_production(self, due_in):
        due = "" if due_in is None else (datetime.now(BUSINESS_TZ).date() + timedelta(days=due_in)).isoformat()
        self.crm.update("opportunities", "project1", {"stage": "IZGOTOVLENIE", "productionDue": due, "readyDate": ""})
        self.engine.on_deal(self.crm.get("opportunities", "project1"))

    def test_factory_status_is_asked_every_wednesday_until_the_deal_moves_on(self):
        today = datetime.now(BUSINESS_TZ).date()
        self.start_production(60)
        deal = lambda: self.crm.get("opportunities", "project1")
        [row] = self.open_screen("2/1")
        first = self.engine.available_on(step_of(row), deal())
        self.assertEqual(first.weekday(), 2)
        self.assertTrue(today < first <= today + timedelta(days=7), "в день запуска не спрашиваем")
        self.assertFalse(self.engine.available(step_of(row), deal()))
        for _ in range(2):  # следующие опросы ничего не добавляют и этап не двигают
            self.engine.on_deal(deal())
        self.assertEqual(len(self.open_screen("2/1")), 1)
        self.assertEqual(deal()["stage"], "IZGOTOVLENIE")
        self.assertIn("завод делает двери", self.engine.crm_fields("project1", deal())["nowOn"])
        self.engine.open_today(row[0])
        self.answer(self.find("2/1"))
        result = self.answer(self.find("2/2"))
        self.assertIn("снова спросить завод", result["reply"])
        self.engine.on_deal(deal())
        self.assertEqual(len(self.open_screen("2/1")), 1)
        self.assertEqual(self.open_screen("2/2"), [])
        self.assertEqual(deal()["stage"], "IZGOTOVLENIE")
        # Подошёл срок: этап меняется, неотвеченный вопрос закрыт, монтаж идёт дальше.
        asked = self.open_screen("2/1")[0]
        self.crm.update("opportunities", "project1", {"productionDue": (today + timedelta(days=10)).isoformat()})
        for _ in range(2):
            self.engine.on_deal(deal())
        self.assertEqual(deal()["stage"], "PODGOTOVKA")
        self.assertEqual(self.open_screen("2/1"), [])
        self.assertEqual(self.crm.get("tasks", asked[0])["status"], "DONE")
        self.assertEqual(len(self.open_screen("2.2/1")), 1)
        self.assertEqual(len(self.open_screen("2.1/2")), 1)

    def test_restart_keeps_the_schedule_and_unblocks_old_status_tasks(self):
        self.start_production(60)
        [row] = self.open_screen("2/1")
        on = step_of(row)["_on"]
        old = {k: v for k, v in step_of(row).items() if k != "weekly"}
        self.store.db.execute("update task set blocking=1, spec=? where id=?", (json.dumps({**old, "blocking": True}), row[0]))
        self.engine.upgrade()
        [row] = self.open_screen("2/1")
        self.assertEqual((step_of(row)["_on"], row[6]), (on, 0))
        self.assertEqual(self.engine.upgrade(), 0)

    def test_doors_and_factory_are_read_from_pdf_text(self):
        # Так pypdfium2 (его использует Dify) отдаёт таблицу из pdf: строка таблицы — строка текста.
        priced = ("СПЕЦИФИКАЦИЯ № 1\r\n№ Наименование Размер, мм Открывание Кол-во, шт Цена, ₸ Сумма, ₸\r\n"
                  "1 Дверь техническая ДТ-1 900×2100 левое 80 360 000 28 800 000\r\n"
                  "2 Дверь техническая ДТ-1 900×2100 правое 60 360 000 21 600 000\r\n"
                  "3 Дверь противопожарная EI-60 1300×2100 левое 20 630 000 12 600 000\r\nИтого 160 63 000 000")
        plain = ("СПЕЦИФИКАЦИЯ ЗАВОДА\n№ Наименование Размер Открывание Кол-во\n"
                 "1 Дверь квартирная КД-1 960×2050 левое 90\n2 Дверь квартирная КД-1 960×2050 правое 70\nИтого 160")
        bill = ("СЧЁТ НА ОПЛАТУ № 1187 от 03.12.2026\nПоставщик: ООО «Завод Гладиум», г. Белгород. "
                "Покупатель: ТОО «ENTRYX».\nДвери квартирные, 160 шт. Сумма: 40 320 000 тенге.")
        for text in (priced, plain):
            self.assertEqual(doc_check.spec_quantity(text), 160)
            self.assertEqual(doc_check.check(text, {}, "spec", "spec")["prefill"]["doorsCount"], "160")
        self.assertIsNone(doc_check.spec_quantity(priced.replace("Итого 160", "Итого 170")), "итог не сходится")
        self.assertIsNone(doc_check.spec_quantity(bill))
        self.assertEqual(doc_check.supplier(bill), ("Завод Гладиум", "г. Белгород"))
        self.assertEqual(doc_check.supplier("Поставщик: ТОО «ENTRYX». Покупатель: ТОО «Объект»"), ("", ""))
        self.assertEqual(doc_check.check(bill, {}, "invoice", "factory_bill")["prefill"]["factory"], "Завод Гладиум")

        texts = {"spec": priced, "factory_bill": bill}
        self.engine.doc_text = lambda deal_id, kind: texts.get(kind, "")
        self.crm.update("opportunities", "project1", {"factory": "", "doorsCount": "", "pickupAddress": "",
                                                     "productionDue": "2099-12-01", "objectAddress": "Астана"})
        row = self.start("2.2/1", stage="PODGOTOVKA")
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        info = {i["label"]: i["value"] for i in card["info"]}
        self.assertIn("дверей — 160", card["ask"])
        self.assertEqual(info["Направление"], "Завод Гладиум, г. Белгород → Астана")
        # Идущая сделка: при запуске бот записывает найденное в пустые поля, вписанное человеком не трогает.
        self.crm.update("opportunities", "project1", {"doorsCount": "150"})
        self.engine.upgrade()
        deal = self.crm.get("opportunities", "project1")
        self.assertEqual((deal["factory"], deal["doorsCount"]), ("Завод Гладиум", "150"))
        self.assertEqual(self.engine.upgrade(), 0)

    def test_without_ready_date_the_deal_moves_after_the_first_status(self):
        self.start_production(None)
        [row] = self.open_screen("2/1")
        self.engine.open_today(row[0])
        self.answer(self.find("2/1"))
        self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "IZGOTOVLENIE")
        self.answer(self.find("2/2"))
        self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "PODGOTOVKA")
        self.assertEqual(self.open_screen("2/1"), [])

    def test_money_is_ready_only_when_every_point_is_checked(self):
        self.crm.update("opportunities", "project1", {"productionDue": "2099-12-01", "readyDate": ""})
        row = self.start("2.2/1", stage="PODGOTOVKA")
        points = checks_of(step_of(row), self.crm.get("opportunities", "project1"))
        for checks in ([], points[:-1]):
            with self.assertRaisesRegex(ValueError, "Отметьте все пункты"):
                self.engine.answer(row[0], 0, checks=checks)
        self.assertFalse(self.crm.get("opportunities", "project1").get("moneyReady"))
        self.engine.answer(row[0], 0, checks=points, fields={"doorsCount": "120"})
        self.assertTrue(self.crm.get("opportunities", "project1")["moneyReady"])

    def test_answer_that_keeps_the_task_is_shown_in_the_feed(self):
        self.start("2.1/9")
        self.press("2.1/9", "Ещё не пришла")
        [saved] = self.store.answers("project1", ["manager"])
        self.assertTrue(saved["data"]["kept"])
        self.assertIn("Напомню", saved["reply"])
        self.assertIsNotNone(self.find("2.1/9"))

    def test_shifted_term_takes_the_new_date_from_the_status_card(self):
        self.crm.update("opportunities", "project1", {"borderDate": "", "readyDate": ""})
        self.start("2/2")
        self.press("2/2", "Срок сдвигается", reason="нет металла", fields={"productionDue": "2099-05-20"})
        self.assertEqual(self.crm.get("opportunities", "project1")["productionDue"], "2099-05-20")

    def test_brigade_volume_comes_from_the_deal_doors(self):
        self.crm.update("opportunities", "project1", {"doorsCount": "120"})
        row = self.start("2.1/12")
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertEqual({f["key"]: f["value"] for f in card["fields"]}["brigadeVolume"], "120")
        self.crm.update("opportunities", "project1", {"doorsCount": ""})
        spec = ("СПЕЦИФИКАЦИЯ ЗАВОДА\n№ Наименование Размер Открывание Кол-во\n"
                "1 Дверь квартирная КД-1 960×2050 левое 80\n2 Дверь квартирная КД-1 960×2050 правое 60\nИтого 140")
        self.engine.doc_text = lambda deal_id, kind: spec if kind.startswith("spec") else ""
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertEqual({f["key"]: f["value"] for f in card["fields"]}["brigadeVolume"], "140")

    def test_expired_permits_stop_the_installation_track(self):
        self.start("2.1/20")
        for _ in range(2):  # повторное нажатие не плодит задачи Жене
            res = self.press("2.1/20", "Есть просроченные", reason="у двоих кончились удостоверения")
        self.assertIn("Подготовка монтажа ждёт", res["reply"])
        self.assertIsNotNone(self.find("2.1/20"))
        self.assertIsNone(self.find("2.1/22"))
        [red] = [r for r in self.open_rows() if step_of(r).get("branch") == "permits_expired"]
        self.assertEqual(red[4], "alex")
        with self.assertRaisesRegex(ValueError, "должен решить Александр"):
            self.press("2.1/20", "Всё в порядке")
        self.engine.answer(red[0], 0)
        self.engine.on_task_done(red[0])
        self.press("2.1/20", "Всё в порядке")
        self.assertIsNotNone(self.find("2.1/22"))

    def test_confirming_uploads_need_every_checkbox(self):
        for screen in ("2.1/9", "2.1/17", "2.1/22"):
            row = self.start(screen)
            kind = options_of(step_of(row))[0]["upload"]
            with self.assertRaisesRegex(ValueError, "Отметьте все пункты"):
                self.engine.answer(row[0], 0, files=[("d.pdf", b"d", kind)], files_dir=Path(self.temp.name) / "files")
            card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
            self.assertTrue(card["opts"][0]["all"], screen)

    def test_typed_prepayment_date_that_differs_from_the_contract_is_flagged(self):
        self.engine.doc_text = lambda deal_id, kind: (
            "ДОГОВОР подряда № 7. Предмет договора: монтаж дверей. Заказчик вносит предоплату 30% до 10.12.2099."
            + " Стороны обязуются исполнять обязательства надлежащим образом." * 40
            if kind == "mont_contract_signed" else "")
        row = self.start("2.1/7")
        self.assertEqual(self.engine.date_conflict(step_of(row), "project1", {"montPrepayDue": "2099-12-10"}), "")
        res = self.answer(row, overrides={"montPrepayDue": "2099-12-25"})
        self.assertIn("по договору срок предоплаты 10.12.2099, а вписано 25.12.2099", res["reply"])

    def test_installation_contract_is_summarised_for_the_approvers(self):
        text = ("ДОГОВОР ПОДРЯДА № 7\nТОО «Entryx», именуемое в дальнейшем Заказчик, и ТОО «Монтаж Плюс», "
                "именуемое в дальнейшем Подрядчик.\n1. Предмет договора\n1.1. Подрядчик выполняет монтаж дверей "
                "на объекте ЖК Элит 500.\n2. Стоимость работ составляет 4 500 000 тенге.\n"
                "3. Заказчик вносит предоплату 30% в течение 5 банковских дней.")
        self.engine.doc_text = lambda deal_id, kind: text if kind == "mont_contract" else ""
        for screen in ("2.1/3", "2.1/4", "2.1/5"):
            row = self.start(screen)
            card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
            shown = str(card)
            for part in ("Entryx", "Монтаж Плюс", "4 500 000", "30%", "монтаж дверей на объекте ЖК Элит 500"):
                self.assertIn(part, shown, screen)
        self.engine.doc_text = lambda deal_id, kind: ""
        self.assertIn("не прочитан", str(card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)))

    def test_layout_is_due_before_the_factory_ships(self):
        soon = datetime.now(BUSINESS_TZ).date() + timedelta(days=5)
        self.crm.update("opportunities", "project1", {"productionDue": soon.isoformat()})
        row = self.start("2.1/25")
        due = self.crm.get("tasks", row[0])["dueAt"]
        self.assertEqual(due[:10], (soon - timedelta(days=2)).isoformat())

    def test_old_per_door_rate_is_not_offered_as_the_price_of_the_job(self):
        past = [{"id": "old", "name": "ЖК Старый", "stage": "OPLACHENO", "brigadeName": "Бригада А",
                 "brigadeVolume": "150", "brigadeRate": "1"},
                {"id": "new", "name": "ЖК Новый", "stage": "OPLACHENO", "brigadeName": "Бригада Б",
                 "brigadeVolume": "150", "brigadeRate": "900000"}]
        rates = {c["name"]: c["rate"] for c in crew_options({**self.deal, "brigadeVolume": "150"}, past)}
        self.assertEqual(rates, {"Бригада А": "", "Бригада Б": "900000"})

    def test_site_not_ready_keeps_the_act_open(self):
        self.start("2.1/17")
        self.press("2.1/17", "Объект не готов", reason="лифт не работает")
        self.assertIsNotNone(self.find("2.1/17"))
        self.assertIsNone(self.find("2.1/19"))
        self.assertTrue(any(step_of(r).get("branch") == "site_not_ready" for r in self.open_rows()))

    def test_ready_for_installation_needs_the_layout(self):
        self.start("2.1/25")
        self.press("2.1/25", "Проект не совпадает", reason="два проёма уже")
        self.assertIsNotNone(self.find("2.1/25"))
        self.start("2.1/19")
        for step, name in (("2.1/19", "gpr.pdf"), ("2.1/25", "layout.pdf")):  # проблема открыта — не принять ничего
            with self.assertRaisesRegex(ValueError, "должен решить Данил"):
                self.press(step, "Загрузить", files=[(name, b"x")])
        [branch] = [r for r in self.open_rows() if step_of(r).get("branch") == "layout_mismatch"]
        self.engine.answer(branch[0], 0)
        self.engine.on_task_done(branch[0])
        with self.assertRaisesRegex(ValueError, "Раскладка по проёмам"):
            self.press("2.1/19", "Загрузить", files=[("gpr.pdf", b"g")])
        self.assertFalse(any("готов к монтажу" in text for _, _, text in self.store.events("project1")))
        self.press("2.1/25", "Загрузить", files=[("layout.pdf", b"l")])
        self.press("2.1/19", "Загрузить", files=[("gpr.pdf", b"g")])
        self.assertTrue(any("готов к монтажу" in text for _, _, text in self.store.events("project1")))

    def test_manager_sees_delivery_date_and_door_count(self):
        self.crm.update("opportunities", "project1", {"doorsCount": "120", "factory": "Белгород",
                                                     "productionDue": "2099-12-01", "readyDate": ""})
        row = self.start("2.2/1", stage="PODGOTOVKA")
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("Примут двери к 8 декабря 2099", card["checks"])
        self.assertIn("дверей — 120", card["ask"])
        info = {i["label"]: i["value"] for i in card["info"]}
        self.assertEqual(info["Срок поставки на объект (план)"], "8 декабря 2099")
        self.assertEqual(info["Дверей"], "120")
        self.assertIn("120 дверей", info["Груз"])
        self.assertNotIn("doorsCount", [f["key"] for f in card["fields"]])  # число известно — не спрашиваем
        self.crm.update("opportunities", "project1", {"readyDate": "2099-12-20"})
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("Примут двери к 20 декабря 2099", card["checks"])
        self.crm.update("opportunities", "project1", {"doorsCount": ""})
        card = card_of(self.views, step_of(row), self.crm.get("opportunities", "project1"), row)
        self.assertIn("doorsCount", [f["key"] for f in card["fields"]])  # нигде нет — спрашиваем

    def test_complete_flow_with_and_without_factory_advance(self):
        for advance in (False, True):
            with self.subTest(advance=advance):
                if advance:
                    self.tearDown()
                    self.setUp()
                self.engine.on_deal(self.crm.get("opportunities", self.deal["id"]))
                visited = []
                for _ in range(150):
                    rows = self.open_rows()
                    if not rows:
                        break
                    eligible=[r for r in rows if not self.engine.pending_before(step_of(r),self.crm.get('opportunities','project1'))]
                    self.assertTrue(eligible,'There must be a task that can release the preparation prerequisites')
                    row = eligible[0]
                    screen = step_of(row).get("id")
                    self.assertIsNotNone(screen, step_of(row))
                    self.assertNotIn(screen, visited, "a completed step was replayed")
                    visited.append(screen)
                    self.answer(row, int(advance) if screen == "1/17" else 0,
                                {"needCustomerAdvance": "Не нужен"} if screen == "1/1" else None)
                self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "OPLACHENO")
                self.assertEqual(len(visited), 81 if advance else 76)  # с «Заполнить фуру»
                self.assertEqual(len(self.open_rows()), 0)
                dropped = self.store.db.execute("select count(*) from task where done=2").fetchone()[0]
                self.assertEqual(dropped, 0, "the bot closed a task without an answer")
                self.assertTrue(self.crm.files)
                self.assertEqual(self.crm.get("opportunities", "project1")["sntNumber"], "СНТ-1")
                self.assertEqual(self.crm.get("opportunities", "project1")["order1c"], "Значение")
                self.assertNotIn("7/4", visited)
                for first, second in [("5/5", "5/8"), ("5/9", "5/10"), ("5/18", "5/19"), ("10/2", "10/6"), ("10/6", "10/8"), ("11/9", "11/4")]:
                    self.assertLess(visited.index(first), visited.index(second))

    def test_sverka_does_not_wait_for_customer_advance_invoice(self):
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        files = [("c.pdf", b"c", "contract"), ("s.pdf", b"s", "spec")]
        self.press("1/1", "Подтвердить", fields={"techDoors": "Технические", "needCustomerAdvance": "Нужен",
                                                 "paymentDays": "15"}, files=files)
        invoice = next(r for r in self.open_rows() if step_of(r).get("card") == "1б")
        self.assertFalse(invoice[6], "счёт на аванс не держит этап")
        # Задача, созданная до исправления, держала этап: upgrade делает её параллельной.
        old = {**step_of(invoice), "blocking": True}
        self.store.db.execute("update task set blocking=1, spec=? where id=?", (json.dumps(old), invoice[0]))
        self.engine.upgrade()
        self.assertFalse(self.store.task_row(invoice[0])[6])
        self.press("1/3", "Сохранить", fields={"objectAddress": "Астана", "gisLink": "https://2gis.kz/astana",
                                             "siteChiefName": "Ерлан", "siteChiefPhone": "+7 701 123 45 67",
                                             "ourCompany": "Entryx"})
        self.assertEqual(self.crm.get("opportunities", "project1")["siteChief"], "Ерлан, +7 701 123 45 67")
        self.press("1/4", "Подписать")
        self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "SVERKA")
        self.assertIsNotNone(self.find("1/2a"))
        self.assertIn(invoice[0], self.store.open_task_ids())

    def test_old_card_does_not_repeat_its_title_in_the_text(self):
        from appdata import without_title
        task = "Выставить счёт на аванс, вписать срок оплаты"
        self.assertEqual(without_title(task + ".\n\n**Правила**\n- раз", task), "**Правила**\n- раз")
        self.assertEqual(without_title(task + ". Потом позвонить.", task), "Потом позвонить.")
        self.assertEqual(without_title(task + " и позвонить", task), task + " и позвонить")
        self.assertEqual(without_title("Другой текст", task), "Другой текст")

    def screens(self):
        return sorted(step_of(r).get("id") or "" for r in self.open_rows() if (step_of(r).get("id") or "").startswith("2.1/"))

    def press(self, screen, label, **kw):
        row = self.find(screen)
        idx = next(i for i, o in enumerate(options_of(step_of(row))) if o["label"] == label)
        res = self.engine.answer(row[0], idx, files_dir=Path(self.temp.name) / "files", **kw)
        if not res.get("kept"):
            self.engine.on_task_done(row[0])
        return res

    def test_remarks_return_contract_to_author_and_approvals_start_over(self):
        self.start("2.1/2")
        self.press("2.1/2", "Загрузить", files=[("m.pdf", b"m")])
        self.press("2.1/3", "Согласовать")
        res = self.press("2.1/4", "Есть замечания", reason="Предоплата должна быть {50}%")
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        self.assertEqual(self.screens(), ["2.1/2"])  # Женя не получает отклонённый договор
        again = step_of(self.find("2.1/2"))
        self.assertEqual(again["title"], "Исправить договор на монтаж")
        self.assertIn("замечания (Мадина): «Предоплата должна быть 50%»", again["ask"])
        self.assertIn("вернул договор менеджеру", res["reply"])
        for screen, label, kw in (("2.1/2", "Загрузить", {"files": [("m2.pdf", b"m2")]}),
                                  ("2.1/3", "Согласовать", {}), ("2.1/4", "Согласовать", {}),
                                  ("2.1/5", "Согласовать", {})):
            self.press(screen, label, **kw)
        self.assertEqual(self.screens(), ["2.1/6"])

    def test_smr_contract_can_be_sent_back_and_goes_to_registry(self):
        self.start("2.1/13")
        self.press("2.1/13", "Загрузить", files=[("s.pdf", b"s")])
        self.press("2.1/14", "Загрузить другой", reason="Не та бригада")
        self.assertIsNotNone(self.find("2.1/13"))
        self.assertIsNone(self.find("2.1/15"))
        self.press("2.1/13", "Загрузить", files=[("s2.pdf", b"s2")])
        self.press("2.1/14", "Согласовать")
        self.press("2.1/15", "Согласовать")
        self.crm.update("opportunities", "project1", {"brigadeName": "Ерлан", "brigadeRate": "900000"})
        res = self.press("2.1/16", "Поставить в реестр")
        self.assertEqual((self.rows[-1]["supplier"], self.rows[-1]["amount"]), ("Ерлан", "900000"))
        self.assertIn("Следующий шаг: проверить допуски бригады — Игорь.", res["reply"])

    def test_montage_prepayment_is_checked_on_the_promised_day(self):
        today = datetime.now(BUSINESS_TZ).date()
        self.start("2.1/7")
        later = (today + timedelta(days=5)).isoformat()
        res = self.press("2.1/7", "Подтвердить", fields={"montPrepayDue": later},
                         files=[("z.pdf", b"z", "mont_contract_signed")])
        self.assertIn("Задача появится на «Сегодня»", res["reply"])
        row = self.find("2.1/9")
        with self.assertRaisesRegex(ValueError, "запланирована"):
            self.engine.answer(row[0], 0)
        self.crm.update("opportunities", "project1", {"montPrepayDue": today.isoformat()})
        res = self.press("2.1/9", "Ещё не пришла")
        self.assertTrue(res["kept"])
        self.assertEqual(self.crm.get("opportunities", "project1")["montPrepayDue"],
                         (today + timedelta(days=2)).isoformat())
        self.assertIn(row[0], self.store.open_task_ids())
        self.assertTrue(any(text == "В группу: Предоплата за монтаж не пришла"
                            for _, kind, text in self.store.events("project1")))

    def test_igor_receives_task_without_waiting_for_logistics(self):
        # Keep production status open while the installation branch runs independently.
        self.start("2/1")
        self.start("2.1/12")
        for screen in ("2.1/12", "2.1/13", "2.1/14", "2.1/15", "2.1/16"):
            self.answer(self.find(screen))
        self.assertIsNotNone(self.find("2.1/20"))
        self.assertEqual(self.find("2.1/20")[4], "igor")
        self.assertFalse(self.find("3/1"))

    def test_parallel_handoff_recovers_after_creation_failure(self):
        self.start("2/1")
        row = self.start("2.1/16")
        create = self.engine.create_tasks
        self.engine.create_tasks = lambda *args: (_ for _ in ()).throw(RuntimeError("Temporary CRM outage"))
        with self.assertRaises(RuntimeError):
            self.answer(row)
        self.engine.create_tasks = create
        self.assertIsNone(self.find("2.1/20"))
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        self.assertIsNotNone(self.find("2.1/20"))
        self.engine.on_deal(self.crm.get("opportunities", "project1"))
        self.assertEqual(sum(step_of(r).get("id") == "2.1/20" for r in self.open_rows()), 1)

    def test_invalid_dates_cannot_complete_task(self):
        row = self.start("1/17", stage="PODPIS", wave=2)
        for invalid in ("20 нобрября", "31 февраля", "2026-02-31", "2026-13-01"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.engine.answer(row[0], 0, fields={"productionDue": invalid})
        self.assertEqual(self.crm.get("tasks", row[0])["status"], "TODO")
        self.assertEqual(calendar_date("2028-02-29"), "2028-02-29")

    def test_upload_and_real_fields_are_required(self):
        row = self.start("5/9", stage="POGRUZKA", wave=1)
        with self.assertRaises(ValueError):
            self.engine.answer(row[0], 0)
        self.assertIsNotNone(self.find("5/9"))
        row = self.start("9/1", stage="GRANICA")
        with self.assertRaises(ValueError):
            self.engine.answer(row[0], 0)

    def test_payment_waits_for_originals(self):
        row = self.start("13/7", stage="OZHIDAET_OPLATU")
        self.answer(row)
        self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "OZHIDAET_OPLATU")
        self.start("12/4", stage="NAKLADNYE")
        self.store.set_deal("project1", "OZHIDAET_OPLATU", 2, "Ждём оригиналы")
        self.crm.update("opportunities", "project1", {"stage": "OZHIDAET_OPLATU"})
        self.answer(self.find("12/4"))
        self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "OPLACHENO")

    def test_payment_reminder_is_hidden_until_its_day(self):
        future = (datetime.now(BUSINESS_TZ).date() + timedelta(days=10)).isoformat()
        self.crm.update("opportunities", "project1", {"paymentDue": future})
        row = self.start("13/2", stage="OZHIDAET_OPLATU")
        self.assertFalse(self.views.live_items("manager"))
        with self.assertRaises(ValueError):
            self.engine.answer(row[0], 0)
        self.crm.update("opportunities", "project1", {"paymentDue": "2000-01-01"})
        self.assertEqual(len(self.views.live_items("manager")), 1)

    def test_waiting_task_shows_date_once(self):
        future = datetime.now(BUSINESS_TZ).date() + timedelta(days=10)
        self.crm.update("opportunities", "project1", {"paymentDue": future.isoformat()})
        self.start("13/2", stage="OZHIDAET_OPLATU")
        now_on = self.engine.crm_fields("project1", self.crm.get("opportunities", "project1"))["nowOn"]
        self.assertRegex(now_on, r"^Ждём до \d\d\.\d\d: дальше \S+ \(13\)$")

    def test_manual_stage_jump_closes_tasks_of_skipped_stage(self):
        row = self.start("5/2", stage="POGRUZKA")
        self.crm.update("opportunities", "project1", {"stage": "V_PUTI"})
        for _ in range(2):
            self.engine.on_deal(self.crm.get("opportunities", "project1"))
        self.assertIsNone(self.find("5/2"))
        self.assertIsNone(self.find("5/5"))  # цепочку закрытой задачи не продолжаем
        self.assertEqual(self.crm.get("tasks", row[0])["status"], "DONE")
        self.assertTrue(any(r[2] == "V_PUTI" for r in self.open_rows()))

    def test_only_real_crew_history_is_suggested(self):
        history = [dict(id=f"old{i}", name=f"Проект {i}", stage="OPLACHENO", brigadeName=f"Бригада {i}", brigadeVolume=str(v), brigadeRate="8000") for i,v in enumerate([120, 130, 90, 400])]
        history += [dict(id="empty", stage="OPLACHENO", brigadeName="Нет ставки"),dict(history[0], id="duplicate")]
        candidates = crew_options(self.deal, history)
        self.assertEqual([c["name"] for c in candidates], ["Бригада 0", "Бригада 1", "Бригада 2"])
        self.assertEqual(crew_options(self.deal, []), [])

    def test_upgrade_does_not_assign_other_roles_tasks(self):
        self.crm.update("opportunities", "project1", {"stage": "POGRUZKA"})
        self.store.set_deal("project1", "POGRUZKA", 0)
        old = dict(role="ruslan", card="5", task="Договориться с водителем")
        self.engine._create_task(self.crm.get("opportunities", "project1"), STAGES["POGRUZKA"], 0, old, Agents._template(old))
        self.engine.upgrade()
        self.assertEqual([step_of(r)["id"] for r in self.open_rows()], ["5/2"])
        self.assertEqual(self.engine.upgrade(), 0)


if __name__ == "__main__":
    unittest.main()
