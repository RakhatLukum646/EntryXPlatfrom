"""Явные ошибки из проверки: пеня вместо предоплаты, сумма-количество, короткий договор, зависшая задача."""
import unittest

import test_target_flow as flow
from delivery_docs import Reviewer
from doc_check import classify, contract_facts, contract_summary
from engine import STEP_CATALOG, step_of

HEAD = ("ДОГОВОР ПОДРЯДА № 7 на монтаж дверей\n"
        "ТОО «Тест Строй», именуемое в дальнейшем «Заказчик», и ТОО «ENTRYX», именуемое в дальнейшем «Подрядчик».\n"
        "1. Предмет договора. Подрядчик выполняет монтаж дверей на объекте.\n")
PENALTY = "2. За просрочку предоплаты Заказчик уплачивает пеню 0,01% от суммы долга за каждый день.\n"
PAY = "3. Заказчик вносит предоплату 30% в течение 5 банковских дней.\n"


class ContractTests(unittest.TestCase):
    def test_penalty_percent_is_not_the_prepayment(self):
        self.assertEqual(contract_summary(HEAD + PENALTY + PAY)["montPrepay"], "30%")
        self.assertNotIn("montPrepay", contract_summary(HEAD + PENALTY))
        self.assertEqual(contract_facts(HEAD + PENALTY, None)["prefill"]["needCustomerAdvance"], "Не нужен")

    def test_prepayment_and_penalty_in_one_sentence(self):
        line = "2. Предоплата 30%, за её просрочку пеня 0,1% в день.\n"
        self.assertEqual(contract_summary(HEAD + line)["montPrepay"], "30%")

    def test_door_count_is_not_the_contract_sum(self):
        line = "2. Стоимость монтажа одной двери 10 000 тенге, всего 150 дверей.\n"
        self.assertNotIn("montSum", contract_summary(HEAD + line))
        self.assertEqual(contract_summary(HEAD + "2. Итого: 1 500 000 тенге.\n")["montSum"], "1 500 000")

    def test_one_page_contract_is_a_contract(self):
        self.assertEqual(classify(HEAD + PAY, {}), "contract")

    def test_short_specification_is_still_not_a_contract(self):
        text = "СПЕЦИФИКАЦИЯ\nДоговор № 7\nПриложение к настоящему договору."
        self.assertEqual(classify(text, {}), "spec")

    def test_works_contract_without_usual_phrases(self):
        text = "ДОГОВОР СМР № 3\nБригада выполняет монтаж дверей.\nРасчётный счёт № KZ000000000000000000\n"
        self.assertEqual(classify(text, {}), "contract")
        self.assertEqual(classify("Счёт на оплату № 5\nДоговор на монтаж № 3\nИтого: 100 000\n", {}), "invoice")

    def test_montage_price_is_the_sum_unless_it_is_per_door(self):
        total = "2. Стоимость монтажа составляет 1 500 000 тенге.\n"
        per_door = "2. Стоимость монтажа составляет 10 000 тенге за одну дверь.\n"
        self.assertEqual(contract_summary(HEAD + total)["montSum"], "1 500 000")
        self.assertNotIn("montSum", contract_summary(HEAD + per_door))


class SiteDecisionTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)

    def branches(self):
        return [r for r in self.case.open_rows() if step_of(r).get("branch") == "site_decide"]

    def test_ready_site_closes_the_decision_task(self):
        row = self.case.start("10/2", stage="V_PUTI")
        self.case.engine.answer(row[0], 1, reason="проезд закрыт")
        [branch] = self.branches()
        self.case.engine.answer(row[0], 0)
        self.assertEqual(self.branches(), [])
        self.assertEqual(self.case.crm.get("tasks", branch[0])["status"], "DONE")

    def blocked(self, task_id, **kw):
        with self.assertRaisesRegex(ValueError, "должен решить"):
            self.case.engine.answer(task_id, 0, **kw)

    def test_truck_is_not_loaded_while_the_project_does_not_match(self):
        layout = self.case.start("2.1/25", stage="POGRUZKA")
        self.case.engine.answer(layout[0], 1, reason="проёмы не те")
        row = self.case.start("5/8", stage="POGRUZKA")
        self.blocked(row[0])

    def test_departure_waits_for_the_waybill_check(self):
        self.assertTrue(STEP_CATALOG["5/10"].get("blocking", True))


class CustomerInvoiceTests(unittest.TestCase):
    def review(self, deal):
        read = {"text": "Счёт на оплату № 4\nИтого: 160 000", "summary": {"stated_sum": 160000}}
        return Reviewer.file_review(None, "shipment_customer_invoice", read, deal)

    def test_sum_unlike_the_contract_needs_a_manual_confirmation(self):
        report = self.review({"customerContractSum": "1500000"})
        self.assertTrue(report["soft"])
        self.assertIn("не равна сумме договора", report["problems"][0])
        self.assertEqual(self.review({"customerContractSum": "160000"})["problems"], [])
        self.assertEqual(self.review({})["problems"], [])


if __name__ == "__main__":
    unittest.main()
