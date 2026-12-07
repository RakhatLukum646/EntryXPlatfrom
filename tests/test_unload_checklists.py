"""Шаг 11: в чек-листах разгрузки нет чисел чужой сделки."""
import json
import re
import unittest
from pathlib import Path

import test_target_flow as flow
from delivery_docs import Reviewer
from engine import STEP_CATALOG, checks_of, step_of
from test_delivery_docs import PACKET, docx_bytes

COUNTED = ("11/2", "11/3", "11/9", "11/4")


class UnloadChecklistTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.files = Path(self.case.temp.name) / "files"
        self.case.engine.document_reviewer = Reviewer(self.case.store, self.files)

    def deal(self):
        return self.case.crm.get("opportunities", "project1")

    def card(self, row):
        return flow.card_of(self.case.views, step_of(row), self.deal(), row)

    def test_checklists_have_no_hardcoded_quantities(self):
        for screen in COUNTED:
            for check in checks_of(STEP_CATALOG[screen], {}):
                self.assertIsNone(re.search(r"\d", check), f"{screen}: {check}")

    def test_door_count_comes_from_the_deal(self):
        self.case.crm.update("opportunities", "project1", {"doorsCount": "150"})
        card = self.card(self.case.start("11/9", stage="RAZGRUZKA"))
        self.assertEqual(card["checks"][0], "Дверей — по накладной (в заказе 150)")

    def test_count_card_lists_the_factory_waybill(self):
        row = self.case.start("5/9", stage="POGRUZKA", wave=1)
        self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.deal()),
                                files=[("packet.docx", docx_bytes(PACKET), "factory_scans")], files_dir=self.files)
        card = self.card(self.case.start("11/9", stage="RAZGRUZKA"))
        self.assertEqual(card["positions"], {"mode": "list", "rows": [{"name": "Дверь ДП-01 левая", "qty": "10"}]})

    def test_open_card_loses_the_old_numbers_on_upgrade(self):
        row = self.case.start("11/2", stage="RAZGRUZKA")
        old = {**step_of(row), "checks": ["Доводчики — 120"]}
        self.case.store.db.execute("update task set spec=? where id=?", (json.dumps(old), row[0]))
        self.case.engine.upgrade()
        self.assertEqual(step_of(self.case.store.task_row(row[0]))["checks"], STEP_CATALOG["11/2"]["checks"])


if __name__ == "__main__":
    unittest.main()
