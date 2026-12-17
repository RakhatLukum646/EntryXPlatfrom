"""Явные ошибки из проверки: пеня вместо предоплаты, сумма-количество, короткий договор, зависшая задача."""
import unittest

import test_target_flow as flow
from delivery_docs import Reviewer
from doc_check import (check, classify, contract_facts, contract_summary, invoice_facts,
                       mont_invoice_note, seal_refusal)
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


class CommentedChecksTests(unittest.TestCase):
    SUPPLY = """ДОГОВОР ПОСТАВКИ № 12
ТОО «Тест», именуемое в дальнейшем «Покупатель», и ТОО «ENTRYX», именуемое в дальнейшем «Поставщик».
1. Предмет договора. Поставка дверей по спецификации, приложение 1.
"""

    def test_supply_contract_naming_the_specification_is_a_contract(self):
        self.assertEqual(classify(self.SUPPLY, {}), "contract")
        self.assertEqual(classify(self.SUPPLY + "п. " * 1200, {"totals": {"positions": 3}}), "contract")

    def test_supply_contract_with_short_sections_is_not_a_specification(self):
        text = ("ДОГОВОР ПОСТАВКИ Т-1/2026\n"
                "Покупатель: ТОО Заказчик. Поставщик: ТОО ENTRYX.\n"
                "1. Предмет: двери по спецификации (приложение 1).\n"
                "2. Цена: 20 380 544,64 тенге.\n"
                "3. Оплата: в течение 15 дней.\n")
        self.assertEqual(classify(text, {}), "contract")
        self.assertEqual(classify("СПЕЦИФИКАЦИЯ от 14.12.2026\nПриложение к договору поставки Т-1/2026", {}), "spec")

    def test_supply_contract_is_not_an_installation_contract(self):
        for slot in ("mont_contract", "mont_contract_signed", "smr_contract"):
            result = check(self.SUPPLY, {}, None, slot)
            self.assertFalse(result["ok"], slot)
            self.assertIn("договор поставки", result["message"])
        both = self.SUPPLY.replace("ДОГОВОР ПОСТАВКИ № 12", "ДОГОВОР ПОСТАВКИ И МОНТАЖА № 12")
        self.assertTrue(check(both, {}, None, "mont_contract")["ok"])

    def test_advance_invoice_total_is_not_cut_by_the_percent_again(self):
        text = """Счёт на оплату № 7
Аванс 30% по договору поставки № 12
Итого: 5 400 000
"""
        self.assertEqual(invoice_facts(text, {}, "customer_invoice")["prefill"], {"customerAdvanceSum": "5400000"})
        whole = """Счёт на оплату № 8
Двери
Итого: 18 000 000
Предоплата 30%
"""
        self.assertEqual(invoice_facts(whole, {}, "customer_invoice")["prefill"], {"customerAdvanceSum": "5400000"})

    def test_installation_invoice_is_compared_with_the_contract(self):
        contract = HEAD + "2. Стоимость работ составляет 1 200 000 тенге. " + PAY
        self.assertTrue(mont_invoice_note("Счёт № 1. Итого: 360 000", contract)[1])
        note, same = mont_invoice_note("Счёт № 1. Итого: 999 999", contract)
        self.assertFalse(same)
        self.assertIn("360 000", note)
        self.assertEqual(mont_invoice_note("Счёт № 1. Итого: 5", ""), ("", True))

    def test_ticks_do_not_replace_a_missing_customer_signature(self):
        missing = {"status": "done", "ok": False, "absent": ["подписи", "печати"], "text": "Проверьте"}
        self.assertIn("Нет подписи и печати", seal_refusal(missing, [], strict=True))
        self.assertEqual(seal_refusal(missing, []), "")
        self.assertIn("Ещё проверяю", seal_refusal({"status": "running"}, [], strict=True))
        self.assertEqual(seal_refusal({"status": "failed"}, [], strict=True), "")
        self.assertTrue(STEP_CATALOG["12/1"]["options"][0]["seal_strict"])


class ShortSupplyContractTests(unittest.TestCase):
    TEXT = """ДОГОВОР ПОСТАВКИ № 600/12-26
г. Астана, 8 декабря 2026 г.
ТОО «ENTRYX» (Поставщик) и ТОО «Элит Строй» (Покупатель) заключили настоящий договор о нижеследующем.
1. Предмет. Поставщик поставляет, а Покупатель принимает и оплачивает квартирные
входные двери для объекта ЖК «Элит 600», г. Астана, пр. Туран, 30, в количестве 120 шт. и
ассортименте согласно Спецификации № 1 (Приложение 1).
3. Порядок оплаты. Аванс не предусмотрен. Покупатель оплачивает 100% стоимости в
течение 15 (пятнадцати) календарных дней после поставки.
"""

    def test_number_customer_address_and_door_type(self):
        result = check(self.TEXT, {}, "contract", "contract")
        self.assertIn("№ 600/12-26", result["message"])
        self.assertEqual(result["prefill"]["customerCompany"], "ТОО «Элит Строй»")
        self.assertEqual(result["prefill"]["objectAddress"], "г. Астана, пр. Туран, 30")
        self.assertEqual(result["doors"], "Квартирные")
        self.assertEqual(result["ask"], [])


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
