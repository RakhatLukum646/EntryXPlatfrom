"""Шаги 7–9: позиции накладной, необязательные файлы, объединённая карточка накладных."""
import unittest
from pathlib import Path

import test_target_flow as flow
from delivery_docs import Reviewer
from engine import STEP_CATALOG, checks_of, step_of
from test_delivery_docs import PACKET, TABLE, docx_bytes


class SntAndOrderCardTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.files = Path(self.case.temp.name) / "files"
        self.reviewer = self.case.engine.document_reviewer = Reviewer(self.case.store, self.files)

    def load_packet(self, names=("packet.docx",), text=PACKET):
        row = self.case.start("5/9", stage="POGRUZKA", wave=1)
        self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.deal()),
                                files=[(name, docx_bytes(text), "factory_scans") for name in names],
                                files_dir=self.files)

    def deal(self):
        return self.case.crm.get("opportunities", "project1")

    def card(self, row):
        return flow.card_of(self.case.views, step_of(row), self.deal(), row)

    def info(self, card):
        return {i["label"]: i["value"] for i in card["info"]}

    def test_catalog_check_lists_waybill_positions(self):
        self.load_packet()
        card = self.card(self.case.start("7/1", stage="POGRUZKA", wave=1))
        self.assertEqual(card["positions"], {"mode": "mark", "rows": [{"name": "Дверь ДП-01 левая", "qty": "10"}]})
        self.assertIn("(1)", card["ask"])

    def test_catalog_card_without_readable_waybill_has_an_empty_list(self):
        card = self.card(self.case.start("7/1", stage="POGRUZKA", wave=1))
        self.assertEqual(card["positions"]["rows"], [])
        self.assertIn("(все)", card["ask"])

    def test_snt_signature_does_not_stamp_factory_scans(self):
        self.load_packet(("one.docx", "two.docx"))
        before = [d["id"] for d in self.case.store.docs("project1", "factory_scans")]
        row = self.case.start("7/3", stage="POGRUZKA", wave=1)
        card = self.card(row)
        self.assertEqual(card["signers"], [])
        self.assertEqual(len(card["docs"]), 2)
        self.case.engine.answer(row[0], 0, fields={"sntNumber": "KZ-SNT-0001"}, files_dir=self.files)
        self.assertEqual([d["id"] for d in self.case.store.docs("project1", "factory_scans")], before)

    def test_snt_number_needs_digits_and_file_is_optional(self):
        row = self.case.start("7/3", stage="POGRUZKA", wave=1)
        with self.assertRaisesRegex(ValueError, "с цифрами"):
            self.case.engine.answer(row[0], 0, fields={"sntNumber": "потом"})
        self.case.engine.answer(row[0], 0, fields={"sntNumber": "KZ-SNT-0001"},
                                files=[("snt.pdf", b"%PDF-test", "snt_file")], files_dir=self.files)
        self.assertEqual([d["name"] for d in self.case.store.docs("project1", "snt_file")], ["snt.pdf"])
        self.assertEqual(self.case.store.docs("project1", "other"), [])
        order = self.card(self.case.start("9/1", stage="GRANICA"))
        self.assertIn("snt.pdf", [d["name"] for d in order["docs"]])

    def test_queue_screenshot_is_saved_with_the_dates_and_not_required(self):
        row = self.case.start("8/1", stage="V_PUTI")
        card = self.card(row)
        self.assertEqual([a["kind"] for a in card["attach"]], ["border_queue"])
        self.assertEqual(self.info(card)["СНТ"], "ещё не выставлена")
        fields = {"borderDate": "2027-01-02", "borderPoint": "Алимбет", "readyDate": "2027-01-04"}
        self.case.engine.answer(row[0], 0, fields=fields, files=[("queue.png", b"png", "border_queue")],
                                files_dir=self.files)
        self.assertEqual([d["name"] for d in self.case.store.docs("project1", "border_queue")], ["queue.png"])

    def test_order_card_shows_waybill_positions_and_files(self):
        self.load_packet()
        card = self.card(self.case.start("9/1", stage="GRANICA"))
        self.assertEqual(card["positions"]["mode"], "list")
        self.assertEqual(self.info(card)["Позиций"], "1")
        self.assertIn("packet.docx", [d["name"] for d in card["docs"]])

    def test_sales_waybills_are_compared_by_quantity(self):
        self.load_packet()
        row = self.case.start("9/2", stage="GRANICA")
        short = "Накладная на отпуск №5\n" + TABLE.replace("| 10 |", "| 8 |").replace("1000", "800")
        with self.assertRaisesRegex(ValueError, "8 шт, в накладной завода 10 шт"):
            self.case.engine.answer(row[0], 0, files=[("sale.docx", docx_bytes(short))], files_dir=self.files)
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "TODO")
        # Частичная реализация: человек отмечает пункт и загружает.
        self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.deal()),
                                files=[("sale.docx", docx_bytes(short))], files_dir=self.files)
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "DONE")

    def test_matching_sales_waybills_in_two_files_need_no_manual_mark(self):
        self.load_packet()
        row = self.case.start("9/2", stage="GRANICA")
        half = "| 5 |", "500"
        files = [(f"{n}.docx", docx_bytes(f"Накладная на отпуск №{n}\n"
                                           + TABLE.replace("| 10 |", half[0]).replace("1000", half[1]))) for n in (5, 6)]
        self.case.engine.answer(row[0], 0, files=files, files_dir=self.files)
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "DONE")

    def test_old_upload_card_is_merged_into_the_sales_card(self):
        self.assertNotIn("9/3", STEP_CATALOG)
        first = self.case.start("9/2", stage="GRANICA")
        old = {**STEP_CATALOG["9/2"], "id": "9/3", "title": "Загрузить накладные"}
        self.case.engine.create_tasks(self.deal(), flow.STAGES["GRANICA"], 0, [old])
        self.case.engine.upgrade()
        rows = [r for r in self.case.open_rows() if step_of(r).get("id") in ("9/2", "9/3")]
        self.assertEqual([r[0] for r in rows], [first[0]])

    def test_old_upload_card_alone_becomes_the_merged_card(self):
        row = self.case.start("9/2", stage="GRANICA")
        old = {**step_of(row), "id": "9/3", "title": "Загрузить накладные"}
        self.case.store.db.execute("update task set spec=? where id=?", (flow.json.dumps(old), row[0]))
        self.case.engine.upgrade()
        self.assertEqual(step_of(self.case.store.task_row(row[0]))["id"], "9/2")


if __name__ == "__main__":
    unittest.main()
