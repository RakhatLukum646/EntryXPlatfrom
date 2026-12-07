import json
import unittest
from datetime import datetime
import test_target_flow as flow
from engine import BUSINESS_TZ, STEP_CATALOG, step_of, checks_of
from delivery_docs import Reviewer, contract_values
from test_delivery_docs import docx_bytes, POA


class SupplyCompletionTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)

    def test_snt_requires_number_and_sets_both_signature_and_gate(self):
        row = self.case.start("7/3", stage="POGRUZKA", wave=1)
        with self.assertRaisesRegex(ValueError, "все поля"):
            self.case.engine.answer(row[0], 0)
        self.case.engine.answer(row[0], 0, fields={"sntNumber": "SNT-152"})
        deal = self.case.crm.get("opportunities", "project1")
        self.assertTrue(deal["sntIssued"])
        self.assertEqual(deal["sntNumber"], "SNT-152")
        self.assertIn("anara", self.case.store.signed("project1", "snt"))
        self.assertNotIn("7/4", STEP_CATALOG)

    def test_open_old_snt_number_task_is_upgraded_without_losing_number_or_draft(self):
        row = self.case.start("7/3", stage="POGRUZKA", wave=1)
        old = {**step_of(row), "id": "7/4", "title": "Внести номер СНТ"}
        self.case.store.db.execute("update task set spec=? where id=?", (json.dumps(old), row[0]))
        self.case.store.set_draft(row[0], {"sntNumber": "OLD-152"})
        self.case.engine.upgrade()
        self.assertEqual(step_of(self.case.store.task_row(row[0]))["id"], "7/3")
        self.case.engine.answer(row[0], 0)
        self.assertEqual(self.case.crm.get("opportunities", "project1")["sntNumber"], "OLD-152")

    def test_two_old_snt_cards_leave_one_open_and_do_not_advance_stage(self):
        first = self.case.start("7/3", stage="POGRUZKA", wave=1)
        self.case.engine.create_tasks(self.case.crm.get("opportunities", "project1"), flow.STAGES["POGRUZKA"], 1,
                                      [{**STEP_CATALOG["7/3"], "id": "7/4"}])
        self.case.engine.upgrade()
        rows = [r for r in self.case.open_rows() if step_of(r).get("id") == "7/3"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], first[0])
        self.assertEqual(self.case.crm.get("opportunities", "project1")["stage"], "POGRUZKA")

    def test_poa_received_posts_to_group(self):
        self.case.engine.document_reviewer = Reviewer(self.case.store, self.case.temp.name)
        self.case.crm.update("opportunities", "project1", {"ourCompany": "Entryx", "shipmentCustomerInvoiceSum": "100000"})
        row = self.case.start("6.1/2", stage="V_PUTI")
        self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.case.crm.get("opportunities", "project1")),
                                files=[("poa.docx", docx_bytes(POA))], files_dir=flow.Path(self.case.temp.name))
        events = self.case.store.events("project1")
        self.assertEqual(sum(kind == "group" and "Доверенность заказчика получена" in text for _, kind, text in events), 1)

    def test_poa_waiting_does_not_close_and_reminder_is_not_after_delivery(self):
        today = datetime.now(BUSINESS_TZ).date()
        self.case.crm.update("opportunities", "project1", {"readyDate": today.isoformat()})
        row = self.case.start("6.1/2", stage="V_PUTI")
        result = self.case.press("6.1/2", "Не прислал")
        self.assertTrue(result["kept"])
        self.assertIn(row[0], self.case.store.open_task_ids())
        self.assertEqual(self.case.store.db.execute("select due from task where id=?", (row[0],)).fetchone()[0][:10], today.isoformat())

    def test_contract_values_are_shown_without_inventing_average_price(self):
        values = contract_values("Стоимость договора 1 500 000 тенге. Цена за дверь 15 000 тенге.")
        self.assertEqual(values, {"customerContractSum": "1500000", "customerContractPrice": "15000"})
        self.assertNotIn("customerContractPrice", contract_values("Стоимость договора 1500000 тенге."))
        row = self.case.start("6.1/1", stage="V_PUTI")
        self.case.engine.doc_text = lambda deal, kind: "Стоимость договора 1500000 тенге." if kind == "contract" else ""
        card = flow.card_of(self.case.views, step_of(row), self.case.crm.get("opportunities", "project1"), row)
        self.assertTrue(any(i["label"] == "Сумма договора" and "1" in i["value"] for i in card["info"]))


if __name__ == "__main__":
    unittest.main()
