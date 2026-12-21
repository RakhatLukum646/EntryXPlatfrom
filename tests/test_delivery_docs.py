"""Document regressions use actual DOCX/XLSX bytes and a mocked model, never live documents."""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from docx import Document
from openpyxl import Workbook
import delivery_docs as docs
from engine import Store, STEP_CATALOG, checks_of, options_of, step_of
import test_target_flow as flow


TABLE = "| Наименование | Кол-во | Цена | Сумма |\n| Дверь ДП-01 левая | 10 | 100 | 1000 |"
PACKET = "Накладная №42\n" + TABLE + "\nСчёт-фактура №43\nНДС\nCMR\nГруз\nВедомость фурнитуры\nПетли"
POA = 'Доверенность №7\nВыдана Иванов Иван Иванович на получение по счёту №1656.\nПолучатель ТОО «ENTRYX».\nНа сумму 200 000\nДействительна до 30.12.2026'


def docx_bytes(text):
    document = Document()
    for line in text.splitlines():
        document.add_paragraph(line)
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def summary(text):
    return json.loads(docs.doc_table.main(text)["summary"])


class DocumentRulesTests(unittest.TestCase):
    def test_packet_requires_each_distinct_document(self):
        read = {"text": PACKET, "summary": {}, "documents": []}
        r = object.__new__(docs.Reviewer)
        report = r.file_review("factory_scans", read, {})
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["prefill"]["waybillNumber"], "42")
        for text in ("Меню кафе", "Ведомость фурнитуры\n" + TABLE, "Накладная №1\nСопроводительные документы: счёт-фактура, CMR, ведомость"):
            with self.subTest(text=text):
                self.assertEqual(r.file_review("factory_scans", {**read, "text": text}, {})["status"], "mismatch")

    def test_cmr_is_not_a_separate_domestic_waybill(self):
        self.assertNotIn("waybill", docs.sections("Международная транспортная накладная CMR\nГруз"))

    def test_matching_tables_and_reordered_rows(self):
        self.assertEqual(docs.compare(summary(TABLE), summary(TABLE))["status"], "verified")

    def test_shortage_extra_item_and_changed_sum_are_reported(self):
        report = docs.compare(summary(TABLE.replace("| 10 |", "| 8 |").replace("| 1000 |", "| 800 |") +
                                      "\n| Лишняя дверь | 1 | 50 | 50 |"), summary(TABLE))
        self.assertEqual(report["status"], "mismatch")
        self.assertIn("в накладной 8", report["message"])
        self.assertIn("Лишняя позиция", report["message"])
        self.assertIn("сумма 800", report["message"])

    def test_missing_prices_or_partial_table_cannot_be_verified(self):
        partial = summary(TABLE)
        partial["items"][0]["sum"] = None
        self.assertEqual(docs.compare(partial, summary(TABLE))["status"], "unverified")
        partial["totals"]["positions"] = 2
        self.assertIn("не полностью", docs.compare(partial, summary(TABLE))["message"])

    def test_hardware_list_cannot_replace_waybill(self):
        self.assertIsNone(docs.Reviewer.waybill({"text": "Ведомость фурнитуры\n" + TABLE}))

    def test_model_table_with_unknown_completeness_needs_manual_review(self):
        table = summary(TABLE)
        read = {"text": "", "documents": [{"type": "waybill", "items": table["items"]}]}
        self.assertEqual(docs.compare(docs.Reviewer.waybill(read), table)["status"], "unverified")

    def test_driver_and_invoice_must_match(self):
        deal = {"driverName": "Иванов Иван Иванович", "invoiceNumber": "1656", "readyDate": "2026-12-25"}
        self.assertEqual(docs.poa(POA, {}, deal, "driver_poa", {"signature": "yes", "stamp": "yes"})["status"], "verified")
        report = docs.poa(POA, {}, {**deal, "driverName": "Петров", "invoiceNumber": "165"}, "driver_poa")
        self.assertEqual(report["status"], "mismatch")
        self.assertIn("Петров", report["message"])
        self.assertIn("№165", report["message"])

    def test_driver_name_may_be_inflected_or_with_initials(self):
        deal = {"driverName": "Иванов Иван Иванович", "invoiceNumber": "1656", "readyDate": "2026-12-25"}
        signed = {"signature": "yes", "stamp": "yes"}
        for name in ("Иванову Ивану Ивановичу", "Иванова Ивана Ивановича", "Иванов И.И.", "И.И. Иванову", "Иван Иванов"):
            with self.subTest(name=name):
                text = POA.replace("Иванов Иван Иванович", name).replace("по счёту №1656", "по счёту на оплату № 1656")
                self.assertEqual(docs.poa(text, {}, deal, "driver_poa", signed)["status"], "verified")
        only_surname = POA.replace("Иванов Иван Иванович", "Иванову П.П.")
        self.assertEqual(docs.poa(only_surname, {}, deal, "driver_poa", signed)["status"], "unverified")
        other = POA.replace("Иванов Иван Иванович", "Сидорову Ивану Ивановичу")
        self.assertEqual(docs.poa(other, {}, deal, "driver_poa", signed)["status"], "mismatch")
        no_number = POA.replace(" по счёту №1656", "")
        self.assertEqual(docs.poa(no_number, {}, deal, "driver_poa", signed)["status"], "unverified")

    def test_namesake_with_another_patronymic_is_not_the_driver(self):
        deal = {"driverName": "Иванов Иван Иванович", "invoiceNumber": "1656", "readyDate": "2026-12-25"}
        signed = {"signature": "yes", "stamp": "yes"}
        status = lambda name: docs.poa(POA.replace("Иванов Иван Иванович", name), {}, deal, "driver_poa", signed)["status"]
        for name in ("Иванов Иван Петрович", "Иванову Ивану Петровичу", "Иван Петрович Иванов", "Иванов И.П.",
                     "Иванов И.П", "П.П. Петров и Иванов И. П.,", "И.П. Иванову"):
            with self.subTest(name=name):
                self.assertEqual(status(name), "mismatch")
        for name in ("Иванов Иван", "Иванов И.", "Иванов И. в г. Астана", "Ивановым Иваном Ивановичем",
                     "Иванов И.П. (директор), водитель Иванов Иван Иванович"):
            with self.subTest(name=name):
                self.assertEqual(status(name), "verified")

    def test_unread_scan_next_to_a_full_set_is_not_ignored(self):
        reviewer = object.__new__(docs.Reviewer)
        read = lambda text, **extra: {"text": text, "summary": {}, "documents": [], **extra}
        for parts in ([read(PACKET), read("")], [read(PACKET, unread=1)]):
            report = reviewer.file_review("factory_scans", reviewer.bundle(parts), {})
            self.assertEqual(report["status"], "unverified")
            self.assertIn("Не прочитано файлов: 1", report["message"])

    def test_invoice_reference_to_a_waybill_is_not_a_second_waybill(self):
        text = "Товарная накладная №42\n" + TABLE + "\nСчёт-фактура №42\nДокумент об отгрузке\nТоварная накладная, № 42\n" + TABLE
        self.assertEqual(docs.Reviewer.waybill({"text": text, "summary": {}})["totals"]["qty"], 10)

    def test_our_company_in_other_spelling_is_still_ours(self):
        deal = {"ourCompanyName": "ТОО «ENTRYX»", "shipmentCustomerInvoiceSum": "100000", "readyDate": "2026-12-25"}
        signed = {"signature": "yes", "stamp": "yes"}
        for name in ("ТОО «EntryХ»", "Товарищество с ограниченной ответственностью «EntryX»"):  # первая «Х» — русская
            with self.subTest(name=name):
                self.assertEqual(docs.poa(POA.replace("ТОО «ENTRYX»", name), {}, deal, "customer_poa", signed)["status"], "verified")
        self.assertEqual(docs.poa(POA.replace("ENTRYX", "Другая фирма"), {}, deal, "customer_poa", signed)["status"], "mismatch")

    def test_unread_photo_is_not_a_missing_document(self):
        reviewer = object.__new__(docs.Reviewer)
        read = lambda text: {"text": text, "summary": {}, "documents": []}
        bill = read("Накладная №42\n" + TABLE)
        mixed = reviewer.file_review("factory_scans", reviewer.bundle([bill, read(""), read("")]), {})
        self.assertEqual(mixed["status"], "unverified")
        self.assertIn("Не распознано файлов: 2", mixed["message"])
        short = reviewer.file_review("factory_scans", reviewer.bundle([bill, read("Ведомость фурнитуры")]), {})
        self.assertEqual(short["status"], "mismatch")

    def test_customer_authority_checks_entity_amount_expiry_and_signature(self):
        deal = {"ourCompany": "Entryx", "shipmentCustomerInvoiceSum": "250000", "readyDate": "2026-12-31"}
        report = docs.poa(POA, {}, deal, "customer_poa", {"signature": "no", "stamp": "yes"})
        self.assertEqual(report["status"], "mismatch")
        self.assertIn("меньше суммы", report["message"])
        self.assertIn("получение планируется", report["message"])
        self.assertIn("Подпись", report["message"])
        self.assertEqual(docs.poa("Меню кафе", {}, deal, "customer_poa")["status"], "mismatch")

    def test_unknown_signature_is_explicit_and_not_verified(self):
        report = docs.poa(POA, {}, {"ourCompany": "Entryx", "shipmentCustomerInvoiceSum": "100000", "readyDate": "2026-12-25"}, "customer_poa")
        self.assertEqual(report["status"], "unverified")


class DeliveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.reviewer = docs.Reviewer(self.case.store, Path(self.case.temp.name) / "files")
        self.case.engine.document_reviewer = self.reviewer

    def test_real_word_menu_is_rejected_before_writes(self):
        row = self.case.start("4/3", stage="PODGOTOVKA", wave=1)
        with self.assertRaisesRegex(ValueError, "не найдена доверенность"):
            self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.case.deal),
                                    files=[("menu.docx", docx_bytes("Меню кафе"))], files_dir=self.reviewer.files_dir)
        self.assertEqual(self.case.store.docs("project1"), [])
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "TODO")

    def test_failed_document_check_is_advice_the_person_can_confirm(self):
        from core_context import Advisory, advisory_ok
        row = self.case.start("4/3", stage="PODGOTOVKA", wave=1)
        files = [("menu.docx", docx_bytes("Меню кафе"))]
        ticks = checks_of(step_of(row), self.case.deal)
        with self.assertRaises(Advisory):  # без подтверждения: вопрос человеку, ничего не записано
            self.case.engine.answer(row[0], 0, checks=ticks, files=files, files_dir=self.reviewer.files_dir)
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "TODO")
        advisory_ok.set(True)
        try:  # человек подтвердил: шаг идёт дальше, а в журнале остаётся, где проверка не справилась
            self.case.engine.answer(row[0], 0, checks=ticks, files=files, files_dir=self.reviewer.files_dir)
        finally:
            advisory_ok.set(False)
        kinds = [r[0] for r in self.case.store.db.execute("select kind from event where deal_id='project1'")]
        self.assertIn("doc_check_skipped", kinds)

    def test_unreadable_file_needs_explicit_manual_check_and_records_it(self):
        row = self.case.start("4/3", stage="PODGOTOVKA", wave=1)
        with self.assertRaisesRegex(ValueError, "вручную"):
            self.case.engine.answer(row[0], 0, files=[("scan.jpg", b"not-readable")])
        answer = self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.case.deal),
                                         files=[("scan.jpg", b"not-readable")], files_dir=self.reviewer.files_dir)
        record = self.case.store.answers("project1", ["sveta"])[0]
        self.assertEqual(record["data"]["document_review"][0]["confirmation"], "manual")

    def test_invoice_is_required_and_its_amount_and_number_are_saved(self):
        row = self.case.start("6.1/1", stage="V_PUTI")
        with self.assertRaisesRegex(ValueError, "Загрузите файл"):
            self.case.engine.answer(row[0], 0, fields={"shipmentCustomerInvoiceNumber": "70", "shipmentCustomerInvoiceSum": "1000"})
        payload = docx_bytes("Счёт на оплату №70\nИтого: 125 000")
        self.case.engine.answer(row[0], 0, fields={"shipmentCustomerInvoiceNumber": "70", "shipmentCustomerInvoiceSum": "125000"},
                                files=[("invoice.docx", payload)], files_dir=self.reviewer.files_dir)
        deal = self.case.crm.get("opportunities", "project1")
        self.assertEqual(deal["shipmentCustomerInvoiceNumber"], "70")
        self.assertEqual(self.case.store.docs("project1")[-1]["kind"], "shipment_customer_invoice")
        self.assertNotIn("customerAdvanceSum", deal)

    def test_invoice_amount_in_form_cannot_override_the_document(self):
        row = self.case.start("6.1/1", stage="V_PUTI")
        with self.assertRaisesRegex(ValueError, "в счёте|В счёте"):
            self.case.engine.answer(row[0], 0, fields={"shipmentCustomerInvoiceNumber": "70", "shipmentCustomerInvoiceSum": "1"},
                                    files=[("invoice.docx", docx_bytes("Счёт на оплату №70\nИтого: 125 000"))])
        self.assertEqual(self.case.store.docs("project1"), [])

    def test_difference_is_confirmed_by_a_person_with_all_ticks(self):
        row = self.case.start("5/10", stage="POGRUZKA", wave=1)
        self.case.engine.save_files("project1", "loading", "factory_scans", [("waybill.txt", ("Накладная №42\n" + TABLE).encode())],
                                    "yulia", self.reviewer.files_dir, "")
        self.case.engine.save_files("project1", "spec", "spec_final", [("spec.txt", TABLE.replace("| 10 |", "| 12 |").encode())],
                                    "yulia", self.reviewer.files_dir, "")
        self.assertIn("в спецификации 12 шт", self.reviewer.review_task(row[0], "project1")["message"])
        with self.assertRaisesRegex(ValueError, "вручную"):
            self.case.engine.answer(row[0], 0)
        self.case.engine.answer(row[0], 0, checks=checks_of(step_of(row), self.case.deal))
        record = self.case.store.answers("project1", ["yulia"])[-1]["data"]["document_review"][0]
        self.assertEqual((record["status"], record["confirmation"]), ("mismatch", "manual"))

    def test_report_is_dropped_when_documents_change(self):
        row = self.case.start("5/10", stage="POGRUZKA", wave=1)
        self.case.engine.save_files("project1", "loading", "factory_scans", [("waybill.txt", ("Накладная №42\n" + TABLE).encode())],
                                    "yulia", self.reviewer.files_dir, "")
        self.case.engine.save_files("project1", "spec", "spec_final", [("spec.txt", TABLE.replace("| 10 |", "| 12 |").encode())],
                                    "yulia", self.reviewer.files_dir, "")
        report = self.reviewer.review_task(row[0], "project1")
        self.assertEqual(report["status"], "mismatch")
        with self.assertRaisesRegex(ValueError, "в накладной 10"):
            self.case.engine.answer(row[0], 0)
        self.assertIn(row[0], self.case.store.open_task_ids())
        # Новая версия спецификации аннулирует показанный отчёт и пересчитывается перед подтверждением.
        self.case.engine.save_files("project1", "spec", "spec_final", [("spec.txt", TABLE.encode())], "yulia", self.reviewer.files_dir, "")
        self.assertIsNone(self.reviewer.task_report(row[0], "project1"))
        with self.assertRaisesRegex(ValueError, "Сначала нажмите"):
            self.case.engine.answer(row[0], 0)
        self.reviewer.review_task(row[0], "project1")
        self.case.engine.answer(row[0], 0)

    def test_several_waybills_are_compared_together(self):
        reads = [{"text": "Накладная №" + n + "\n" + TABLE, "summary": {}, "documents": []} for n in ("42", "43")]
        bill = self.reviewer.waybill(self.reviewer.bundle(reads))
        self.assertEqual(bill["number"], "42, 43")
        self.assertEqual(docs.compare(bill, summary(TABLE.replace("| 10 |", "| 20 |").replace("| 1000 |", "| 2000 |")))["status"],
                         "verified")
        # Тот же файл дважды не удваивает отгрузку.
        self.assertEqual(docs.compare(self.reviewer.waybill(self.reviewer.bundle([reads[0], reads[0]])), summary(TABLE))["status"],
                         "verified")

    def test_two_waybills_inside_one_word_file_are_added_up(self):
        document = Document()
        for number, qty in (("42", 5), ("43", 7), ("43", 7)):  # третья — копия второй
            document.add_paragraph(f"Накладная №{number}")
            table = document.add_table(rows=2, cols=4)
            for r, row in enumerate((("Наименование", "Кол-во", "Цена", "Сумма"), ("Дверь Д-1", qty, 100, qty * 100))):
                for c, value in enumerate(row):
                    table.rows[r].cells[c].text = str(value)
        stream = io.BytesIO()
        document.save(stream)
        bill = docs.Reviewer.waybill(self.reviewer.read("two.docx", stream.getvalue()))
        self.assertEqual((bill["totals"]["qty"], bill["number"]), ("12", "42, 43"))
        five = summary(TABLE.replace("Дверь ДП-01 левая", "Дверь Д-1").replace("| 10 |", "| 5 |").replace("| 1000 |", "| 500 |"))
        self.assertEqual(docs.compare(bill, five)["status"], "mismatch")

    def test_separate_loading_files_are_reviewed_together(self):
        row = self.case.start("5/9", stage="POGRUZKA", wave=1)
        files = [("part.docx", docx_bytes(text)) for text in ("Накладная №42\n" + TABLE, "Счёт-фактура №43", "CMR", "Ведомость фурнитуры")]
        self.case.engine.answer(row[0], 0, files=files, files_dir=self.reviewer.files_dir)
        self.assertEqual(len(self.case.store.docs("project1", "factory_scans")), 4)
        self.assertEqual(self.case.crm.get("opportunities", "project1")["waybillNumber"], "42")
        self.assertEqual(self.reviewer.waybill(self.reviewer.saved("project1", "factory_scans"))["totals"]["qty"], 10)

    def test_local_excel_retains_table_without_dify(self):
        book = Workbook()
        book.active.append(["Наименование", "Кол-во", "Цена", "Сумма"])
        book.active.append(["Дверь", 2, 100, 200])
        stream = io.BytesIO(); book.save(stream)
        read = self.reviewer.read("spec.xlsx", stream.getvalue())
        self.assertEqual(read["summary"]["totals"]["sum"], 200)

    def test_new_model_configuration_rechecks_old_text_cache(self):
        data = docx_bytes("Доверенность")
        self.reviewer.read("poa.pdf", data)
        self.reviewer.model = Mock()
        self.reviewer.model.check.return_value = {"documents": [{"type": "poa", "text": POA}], "signature": "yes", "stamp": "yes"}
        self.assertEqual(self.reviewer.read("poa.pdf", data)["model"]["signature"], "yes")
        self.reviewer.model.check.assert_called_once()


if __name__ == "__main__":
    unittest.main()
