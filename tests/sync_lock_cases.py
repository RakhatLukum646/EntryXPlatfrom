"""Обход CRM берёт замок на каждую сделку отдельно. Запускается из test_sync_lock.py отдельным процессом:
импорт app читает настройки из окружения, и в общий процесс тестов их тащить нельзя."""
import threading
import time
import unittest
from types import SimpleNamespace

import twenty

twenty.Twenty.list = lambda self, plural, params=None: []  # при импорте мост спрашивает у CRM сотрудников

import app  # noqa: E402

STEP = 0.15


class FakeCrm:
    def __init__(self, count):
        self.deals = {f"d{i}": {"id": f"d{i}", "name": "до"} for i in range(count)}

    def list(self, plural):
        return [dict(d) for d in self.deals.values()]

    def get(self, plural, record_id):
        return dict(self.deals.get(record_id) or {})

    def update(self, plural, record_id, body):
        pass


class FakeEngine:
    def __init__(self):
        self.seen, self.active, self.overlap = [], 0, False
        self.store = SimpleNamespace(open_task_ids=lambda: [], task_row=lambda i: None)

    def upgrade(self):
        pass

    def on_deal(self, deal):
        self.active += 1
        self.overlap |= self.active > 1
        time.sleep(STEP)
        self.seen.append((deal["id"], deal["name"]))
        self.active -= 1

    def crm_fields(self, deal_id, deal):
        return None


class SyncLockTest(unittest.TestCase):
    def setUp(self):
        app.crm, app.engine = FakeCrm(10), FakeEngine()
        app.assign_staff_tasks = lambda: None
        app.service_desk = SimpleNamespace(business=SimpleNamespace(sync_core=lambda deals: 0))

    def start(self):
        thread = threading.Thread(target=app.sync_once)
        thread.start()
        time.sleep(STEP * 2)  # обход в разгаре
        return thread

    def test_user_does_not_wait_for_the_whole_pass(self):
        thread = self.start()
        for _ in range(3):
            asked = time.monotonic()
            with app.lock:
                waited = time.monotonic() - asked
            self.assertLess(waited, STEP * 2, "ответ человека ждал дольше одной сделки")
        self.assertTrue(thread.is_alive())
        thread.join()
        self.assertEqual(len(app.engine.seen), 10)

    def test_deal_changed_or_deleted_during_the_pass(self):
        thread = self.start()
        with app.lock:
            app.crm.deals["d8"]["name"] = "после"
            del app.crm.deals["d9"]
        thread.join()
        self.assertIn(("d8", "после"), app.engine.seen)
        self.assertNotIn("d9", [i for i, _ in app.engine.seen])

    def test_two_passes_do_not_run_together(self):
        thread = self.start()
        app.sync_once()
        thread.join()
        self.assertFalse(app.engine.overlap)
        self.assertEqual(len(app.engine.seen), 20)


if __name__ == "__main__":
    unittest.main()
