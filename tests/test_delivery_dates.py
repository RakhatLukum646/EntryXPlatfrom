"""Dates must be consistent before any card, chat draft or CRM state is changed."""
import unittest
from datetime import datetime, timedelta

import test_target_flow as flow
from engine import BUSINESS_TZ, validate_schedule


class DeliveryDatesTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.crm.update("opportunities", "project1", {
            "productionDue": "2026-12-25", "borderDate": "", "readyDate": ""})

    def test_border_before_loading_does_not_save_or_finish(self):
        row = self.case.start("8/1", stage="V_PUTI")
        with self.assertRaisesRegex(ValueError, "раньше погрузки"):
            self.case.engine.answer(row[0], 0, fields={
                "borderDate": "2026-12-20", "readyDate": "2026-12-26", "borderPoint": "Кордай"})
        self.assertEqual(self.case.crm.get("opportunities", "project1")["borderDate"], "")
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "TODO")
        self.assertFalse(self.case.store.answers("project1", ["ruslan"]))

    def test_delivery_before_border_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "раньше прохода границы"):
            validate_schedule({"productionDue": "2026-12-25"}, {
                "borderDate": "2026-12-27", "readyDate": "2026-12-26"})

    def test_equal_days_and_joint_postponement_are_allowed(self):
        validate_schedule({}, {"productionDue": "2026-12-25", "borderDate": "2026-12-25", "readyDate": "2026-12-25"})
        validate_schedule({"productionDue": "2026-12-25", "borderDate": "2026-12-26", "readyDate": "2026-12-27"}, {
            "productionDue": "2026-12-28", "borderDate": "2026-12-29", "readyDate": "2026-12-30"})

    def test_changing_loading_also_checks_already_planned_border(self):
        with self.assertRaisesRegex(ValueError, "раньше погрузки"):
            validate_schedule({"borderDate": "2026-12-26"}, {"productionDue": "2026-12-27"})

    def test_missing_historical_dates_do_not_block_unrelated_work(self):
        validate_schedule({"productionDue": "позже", "borderDate": "2026-12-20"}, {"readyDate": "2026-12-21"})
        validate_schedule({"productionDue": "2026-12-25", "borderDate": "2026-12-20"}, {"driverName": "Иванов"})

    def test_early_loading_allows_the_real_border_date(self):
        self.case.crm.update("opportunities", "project1", {"productionDue": "2099-12-25"})
        loading = self.case.start("5/8", stage="POGRUZKA")
        self.assertEqual(self.case.store.loaded_on("project1"), "")
        self.case.engine.answer(loading[0], 0)
        self.case.engine.on_task_done(loading[0])
        today = datetime.now(BUSINESS_TZ).date()
        self.assertEqual(self.case.store.loaded_on("project1"), today.isoformat())
        row = self.case.start("8/1", stage="V_PUTI")
        with self.assertRaisesRegex(ValueError, "раньше погрузки"):
            self.case.engine.answer(row[0], 0, fields={
                "borderDate": (today - timedelta(days=1)).isoformat(), "readyDate": today.isoformat(),
                "borderPoint": "Кордай"})
        border, ready = (today + timedelta(days=1)).isoformat(), (today + timedelta(days=2)).isoformat()
        self.case.engine.answer(row[0], 0, fields={"borderDate": border, "readyDate": ready, "borderPoint": "Кордай"})
        self.assertEqual(self.case.crm.get("opportunities", "project1")["borderDate"], border)

    def test_late_confirmation_does_not_raise_the_loading_date(self):
        validate_schedule({"productionDue": "2026-12-10"}, {"borderDate": "2026-12-11"}, "2026-12-15")

    def test_chat_rejects_inconsistent_partial_draft(self):
        row = self.case.start("8/1", stage="V_PUTI")
        reply = self.case.views.fill("logistika", "Граница 20.12.2026, доставка 26.12.2026")
        self.assertIn("Не записал даты", reply)
        self.assertEqual(self.case.store.draft(row[0]), {})


if __name__ == "__main__":
    unittest.main()
