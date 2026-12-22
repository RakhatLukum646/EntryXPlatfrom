import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import Store
from core_context import task_actor
from crm_ui import set_creator


class CreatorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "bridge.db")
        self.addCleanup(self.store.db.close)
        self.step = {"role": "manager", "card": "test"}
        self.store.add_task("task", "deal", "SALES_NEW", 0, self.step)
        self.admin = NS(state=NS(user="admin", agents=None))
        self.auth = NS(users={"admin": {}, "other": {}}, accounts=NS(list=lambda: [
            dict(login="other", name="Влад", active=True, archived=False),
            dict(login="off", name="Архив", active=False, archived=True)]))
        self.payload = dict(task="task", creator="other", revision=self.store.task_creators("deal")["task"][0])

    def test_employee_and_system(self):
        self.assertEqual(self.store.task_creators("deal")["task"][2], "Система")
        token = task_actor.set(("employee", "Данил"))
        try:
            self.store.add_task("manual", "deal", "SALES_NEW", 0, self.step)
        finally:
            task_actor.reset(token)
        self.assertEqual(self.store.task_creators("deal")["manual"][1:], ("employee", "Данил"))

    def test_history_and_conflict(self):
        before = self.store.task_row("task")
        set_creator(self.admin, self.auth, self.store, "deal", self.payload)
        self.assertEqual(self.store.task_row("task"), before)
        self.assertEqual(self.store.task_creators("deal")["task"][1:], ("other", "Влад"))
        with self.assertRaises(HTTPException) as exc:
            set_creator(self.admin, self.auth, self.store, "deal", self.payload)
        self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(self.store.db.execute("SELECT creator,changed_by FROM task_creator_history ORDER BY revision").fetchall(),
                         [(None, None), ("other", "admin")])

    def test_legacy(self):
        self.store.db.execute("DELETE FROM task_creator_history")
        self.store.db.commit()
        self.assertFalse(self.store.task_creators("deal"))
        set_creator(self.admin, self.auth, self.store, "deal", dict(self.payload, revision=0))
        self.assertEqual(self.store.task_creators("deal")["task"][2], "Влад")

    def test_access(self):
        employee = NS(state=NS(user="other", agents=["manager"]))
        for actor, did, creator, code in [(employee, "deal", "other", 403), (self.admin, "foreign", "other", 409),
                                          (self.admin, "deal", "off", 422), (self.admin, "deal", "unknown", 422)]:
            with self.assertRaises(HTTPException) as exc:
                set_creator(actor, self.auth, self.store, did, dict(self.payload, creator=creator))
            self.assertEqual(exc.exception.status_code, code)
        self.assertEqual(self.store.task_creators("deal")["task"][2], "Система")
