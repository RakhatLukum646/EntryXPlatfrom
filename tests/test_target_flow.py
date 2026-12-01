"""Behavioral regression tests for the customer success flow. No live CRM writes."""
import copy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from engine import Agents, BUSINESS_TZ, Engine, PROCESS, STEP_CATALOG, STAGES, Store, calendar_date, options_of, step_of
from appdata import card_of, crew_options
from chat_views import ChatViews
from tracker import all_tasks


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

    def attach(self, name, data, deal_id):
        self.files.append((name, data, deal_id))

    def open_tasks(self):
        return [t for t in self.list("tasks") if t.get("status") != "DONE"]


class TargetFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.deal = {"id": "project1", "name": "ЖК Атлант · ENX-152", "stage": "DOGOVOR", "doorsCount": "120",
                     "productionDue": "2000-01-01", "borderDate": "2000-01-02", "readyDate": "2000-01-03",
                     "factory": "Гладиум", "paymentDue": "2000-01-04", "originalsReceived": False}
        self.crm = MemoryCRM(self.deal)
        self.store = Store(Path(self.temp.name) / "test.db")
        self.engine = Engine(self.crm, None, self.store)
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

    def answer(self, row, opt=0, overrides=None):
        step = step_of(row)
        fields = {}
        for f in step.get("fields", []):
            fields[f["key"]] = "2000-01-01" if f.get("type") == "date" else "09:00" if f.get("type") == "time" else "120" if f.get("type") == "number" else "Значение"
        fields.update(overrides or {})
        files = [("document.pdf", b"%PDF-test")] if options_of(step)[opt].get("upload") else []
        result = self.engine.answer(row[0], opt, fields=fields, files=files, files_dir=Path(self.temp.name) / "files")
        if not result.get("kept"):
            self.engine.on_task_done(row[0])
        return result

    def start(self, screen, stage="IZGOTOVLENIE", wave=0):
        self.crm.update("opportunities", self.deal["id"], {"stage": stage})
        self.store.set_deal(self.deal["id"], stage, wave)
        self.engine.create_tasks(self.crm.get("opportunities", self.deal["id"]), STAGES[stage], wave, [STEP_CATALOG[screen]])
        return self.find(screen)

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
                    row = rows[0]
                    screen = step_of(row).get("id")
                    self.assertIsNotNone(screen, step_of(row))
                    self.assertNotIn(screen, visited, "a completed step was replayed")
                    visited.append(screen)
                    self.answer(row, int(advance) if screen == "1/17" else 0)
                self.assertEqual(self.crm.get("opportunities", "project1")["stage"], "OPLACHENO")
                self.assertEqual(len(visited), 88 if advance else 83)
                self.assertEqual(len(self.open_rows()), 0)
                self.assertTrue(self.crm.files)
                self.assertEqual(self.crm.get("opportunities", "project1")["sntNumber"], "Значение")
                self.assertEqual(self.crm.get("opportunities", "project1")["order1c"], "Значение")
                for first, second in [("5/5", "5/8"), ("5/9", "5/10"), ("5/18", "5/19"), ("7/3", "7/4"), ("11/9", "11/4")]:
                    self.assertLess(visited.index(first), visited.index(second))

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
        row = self.start("1/20", stage="SVERKA")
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
