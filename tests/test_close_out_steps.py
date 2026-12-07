"""Шаги 11–13 по макетам: подсчёт по факту, рекламация, оригиналы, долг и подтверждение оплаты."""
import unittest
from datetime import date
from pathlib import Path

import test_target_flow as flow
from delivery_docs import Reviewer
from doc_check import payment_problem
from engine import add_bank_days, checks_of, options_of, payment_rest, step_of
from test_delivery_docs import PACKET, docx_bytes


class CloseOutTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.files = Path(self.case.temp.name) / "files"
        self.case.engine.document_reviewer = Reviewer(self.case.store, self.files)

    def deal(self):
        return self.case.crm.get("opportunities", "project1")

    def press(self, row, label, **kw):
        idx = next(i for i, o in enumerate(options_of(step_of(row))) if o["label"] == label)
        kw.setdefault("checks", checks_of(step_of(row), self.deal()))
        res = self.case.engine.answer(row[0], idx, files_dir=self.files, **kw)
        if not res.get("kept"):
            self.case.engine.on_task_done(row[0])
        return res

    def branch(self, name):
        return next((r for r in self.case.open_rows() if step_of(r).get("branch") == name), None)

    def count_card(self):
        row = self.case.start("5/9", stage="POGRUZKA", wave=1)
        self.press(row, "Полный комплект", files=[("packet.docx", docx_bytes(PACKET), "factory_scans")])
        return self.case.start("11/9", stage="RAZGRUZKA")

    def test_match_is_refused_when_the_count_differs(self):
        row = self.count_card()
        with self.assertRaisesRegex(ValueError, "Впишите"):
            self.press(row, "Сходится")
        with self.assertRaisesRegex(ValueError, "по накладной 10, по факту 8"):
            self.press(row, "Сходится", fields={"fact:0": "8"})
        res = self.press(row, "Расхождение", reason="недостача", fields={"fact:0": "8"})
        self.assertIn("передал Юлии", res["reply"])
        self.assertIsNotNone(self.branch("claim"))

    def test_replacement_needs_the_factory_answer_and_stays_tracked(self):
        self.press(self.case.start("11/2", stage="RAZGRUZKA"), "Недостача", reason="6 ручек")
        claim = self.branch("claim")
        with self.assertRaisesRegex(ValueError, "Загрузите файл"):
            self.press(claim, "Замена за счёт завода")
        self.press(claim, "Замена за счёт завода", files=[("answer.pdf", b"%PDF", "claim_reply")])
        self.assertIsNotNone(self.branch("claim_delivery"))

    def test_storage_video_must_be_a_video(self):
        row = self.case.start("11/5", stage="RAZGRUZKA")
        with self.assertRaisesRegex(ValueError, "Нужно видео"):
            self.press(row, "Загрузить", files=[("menu.pdf", b"%PDF", "storage_video")])

    def test_act_does_not_offer_no_remarks_after_a_shortage(self):
        row = self.case.start("11/4", stage="RAZGRUZKA")
        self.assertIn("Двери приняты без замечаний", checks_of(step_of(row), {}))
        self.assertNotIn("Двери приняты без замечаний", checks_of(step_of(row), {"hasDefect": True}))

    def test_debt_and_bank_days_are_counted_by_code(self):
        deal = {"shipmentCustomerInvoiceSum": "18000000", "customerAdvanceSum": "5400000", "customerAdvancePaid": True}
        self.assertEqual(payment_rest(deal), "12600000")
        self.assertEqual(payment_rest({**deal, "customerPaidSum": "600000"}), "12000000")
        self.assertEqual(add_bank_days(date(2026, 12, 4), 1), date(2026, 12, 7))  # пятница → понедельник

    def test_our_payment_to_the_factory_is_not_the_customer_payment(self):
        ours = "Платёжное поручение\nОтправитель: ТОО «ENTRYX»\nБенефициар: Завод Гладиум\n"
        theirs = "Платёжное поручение\nОтправитель: ТОО «Заказчик»\nБенефициар: ТОО «ENTRYX»\n"
        self.assertIn("не оплата нам", payment_problem(ours, "customer_payment", {}))
        self.assertEqual(payment_problem(theirs, "customer_payment", {}), "")

    def test_deal_is_not_closed_over_an_open_problem(self):
        layout = self.case.start("2.1/25", stage="OZHIDAET_OPLATU")
        self.press(layout, "Проект не совпадает", reason="проёмы")
        row = self.case.start("13/8", stage="OZHIDAET_OPLATU")
        with self.assertRaisesRegex(ValueError, "открыты проблемы"):
            self.press(row, "Пришла вся сумма")


if __name__ == "__main__":
    unittest.main()
