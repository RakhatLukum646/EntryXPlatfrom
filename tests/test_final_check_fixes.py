"""Явные ошибки из проверки: пеня вместо предоплаты, сумма-количество, короткий договор, зависшая задача."""
import unittest

import test_target_flow as flow
from doc_check import classify, contract_facts, contract_summary
from engine import step_of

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


if __name__ == "__main__":
    unittest.main()
