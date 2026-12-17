import re
import io
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))
import doc_check  # noqa: E402
import doc_table  # noqa: E402
from doc_check import check, classify, payment_problem  # noqa: E402
from stamp import stamp, stamped_name  # noqa: E402

FILLER = " Стороны обязуются исполнять обязательства надлежащим образом." * 40

CONTRACT = f"""ДОГОВОР ПОСТАВКИ № 15/26
г. Астана «04» сентября 2026 г.
ТОО «Строй Инвест», именуемое в дальнейшем Покупатель, и ТОО «Entryx», именуемое в дальнейшем Поставщик.
1. Предмет договора
1.1. Поставщик поставляет двери металлические технические противопожарные EI-60 согласно спецификации.
1.2. Адрес объекта: г. Астана, пр. Туран, 55, блок 2; доставка силами Поставщика.
3. Порядок расчётов
3.1. Покупатель вносит предоплату 30% от суммы договора в течение 5 (пяти) банковских дней с даты подписания договора.
3.2. Оставшаяся сумма оплачивается в течение 15 (пятнадцати) календарных дней после поставки товара.
{FILLER}"""

SPEC = """Приложение № 1 к договору № 15/26
Спецификация № 1 от 04.09.2026
| № | Наименование | Кол-во | Цена | Сумма |
| 1 | Дверь ДПМ-01 2080х960 | 10 | 100000 | 1000000 |
| 2 | Дверь ДПМ-02 2080х1260 | 5 | 150000 | 750000 |
"""

INVOICE = """Счёт на оплату № 77 от 10.10.2026
Поставщик: ТОО «Гладиум»
Аванс за двери по спецификации.
Итого к оплате: 525 000,00
Оплатить до 15.10.2026
"""


def summary(text):
    import json
    return json.loads(doc_table.main(text)["summary"])


class DocCheckTests(unittest.TestCase):
    def test_contract_is_recognised_and_terms_are_prefilled(self):
        res = check(CONTRACT, summary(CONTRACT), "contract")
        self.assertTrue(res["ok"])
        p = res["prefill"]
        self.assertEqual(p["techDoors"], "Технические")
        self.assertEqual(p["needCustomerAdvance"], "Нужен")
        self.assertEqual(p["customerAdvanceDue"], "2026-09-11")  # 5 банковских дней от пятницы 04.09
        self.assertEqual(p["paymentDays"], "15")
        self.assertEqual(p["objectAddress"], "г. Астана, пр. Туран, 55, блок 2")
        self.assertEqual(p["ourCompany"], "Entryx")
        self.assertIn("Аванс 30%, оплатить до 11.09.2026", res["facts"])
        self.assertEqual(res["ask"], [])

    def test_spec_reports_door_kind_and_conflict_with_contract_is_worded(self):
        from doc_check import doors_conflict
        flat_contract = CONTRACT.replace("двери металлические технические противопожарные EI-60",
                                         "квартирные двери металлические")
        c = check(flat_contract, summary(flat_contract), "contract")
        s = check(SPEC, summary(SPEC), "spec")
        self.assertEqual(c["doors"], "Квартирные")
        self.assertEqual(s["doors"], "Технические")  # ДПМ — противопожарные
        self.assertIn("Двери: технические", s["facts"])
        self.assertEqual(doors_conflict(c["doors"], s["doors"]),
                         "В договоре квартирные двери, а в спецификации технические. Проверьте, те ли это документы.")
        self.assertEqual(doors_conflict("Технические", s["doors"]), "")
        self.assertEqual(doors_conflict(None, s["doors"]), "")

    def test_montage_contract_gives_prepayment_date_or_asks(self):
        montage = re.sub(r"(?i)договор\s+поставки", "ДОГОВОР НА МОНТАЖ", CONTRACT)
        res = check(montage, summary(montage), None, "mont_contract_signed")
        self.assertEqual(res["prefill"], {"montPrepayDue": "2026-09-11"})
        silent = montage.replace("в течение 5 (пяти) банковских дней с даты подписания договора", "по отдельному счёту")
        res = check(silent, summary(silent), None, "mont_contract_signed")
        self.assertEqual(res["prefill"], {})
        self.assertIn("когда заказчик обещал оплатить", res["ask"][0])

    def test_parties_come_from_preamble_not_from_other_clauses(self):
        text = ("Договор поставки № 1 от 15.06.2026\nUlyDala Miras ТОО, именуемое в дальнейшем «Покупатель», с одной "
                "стороны, и \nENTRYX ТОО, именуемое в дальнейшем «Поставщик», с другой стороны.\n1. Предмет договора\n"
                "6.1.2. Покупатель вправе передать ТОО \"Гарант Сервис НС\" либо ТОО \"Guarantee Services\" суммы.\n"
                "10.3. Договор считается заключенным с момента обмена Сторонами электронными документами, подписанными "
                "посредством Электронных цифровых подписей (ЭЦП) Сторон на портале.\n") + "Прочие условия. " * 200
        res = check(text, {}, "contract")
        self.assertIn("Стороны: UlyDala Miras ТОО, ENTRYX ТОО", res["facts"])
        self.assertNotIn("Гарант", res["message"])
        self.assertIn("Подписывается ЭЦП на портале", res["facts"])

    def test_address_of_the_object_described_in_the_subject_clause(self):
        text = CONTRACT.replace("1. Предмет договора", "1. Предмет договора\n1.0. Поставщик поставляет товар на объект: "
                                "жилой комплекс (проектное наименование UIA.BIRLIK B), расположенный по адресу: "
                                "г.Астана, р-н Нура, пр.Ұлы Дала, участок 20 (далее по тексту - «Объект»), в количестве.")
        res = check(text, summary(text), "contract")
        self.assertEqual(res["prefill"]["objectAddress"], "г.Астана, р-н Нура, пр.Ұлы Дала, участок 20")

    def test_advance_counted_from_invoice_gets_no_invented_date(self):
        text = CONTRACT.replace("с даты подписания договора", "с момента предоставления счета на оплату")
        res = check(text, summary(text), "contract")
        self.assertNotIn("customerAdvanceDue", res["prefill"])
        self.assertIn("с момента предоставления счета на оплату", res["message"])

    def test_spec_in_contract_slot_is_rejected(self):
        res = check(SPEC, summary(SPEC), "contract")
        self.assertFalse(res["ok"])
        self.assertTrue(res["message"].startswith("Это не договор: похоже, это спецификация"))

    def test_contract_in_spec_slot_is_rejected_and_spec_counts_doors(self):
        self.assertTrue(check(CONTRACT, summary(CONTRACT), "spec")["message"].startswith("Не вижу спецификацию"))
        res = check(SPEC, summary(SPEC), "spec")
        self.assertTrue(res["ok"])
        self.assertEqual(res["prefill"]["doorsCount"], "15")

    def test_no_advance_and_unknown_door_type_are_said_plainly(self):
        text = CONTRACT.replace("двери металлические технические противопожарные EI-60", "двери") \
            .replace("3.1. Покупатель вносит предоплату 30% от суммы договора в течение 5 (пяти) банковских дней с даты подписания договора.",
                     "3.1. Предоплата не предусмотрена.")
        res = check(text, summary(text), "contract")
        self.assertEqual(res["prefill"]["needCustomerAdvance"], "Не нужен")
        self.assertIn("Аванс по договору не вижу", res["facts"])
        self.assertNotIn("techDoors", res["prefill"])
        self.assertTrue(res["ask"][0].startswith("Это что за двери?"))

    def test_invoice_sum_and_due(self):
        self.assertEqual(classify(INVOICE, {}), "invoice")
        res = check(INVOICE, summary(INVOICE), "invoice")
        self.assertEqual(res["prefill"], {"factoryAdvanceSum": "525000", "factoryAdvanceDue": "2026-10-15"})
        self.assertFalse(check(INVOICE, summary(INVOICE), "payment")["ok"])

    def test_advance_invoice_with_vat_and_relative_factory_deadline(self):
        bill = ("СЧЁТ НА АВАНС № 612-А от 9.12.2026\nАванс 30% по счёту № 612\n"
                "Итого к оплате (с НДС) 8 250 000\nОплатить до 14.12.2026")
        values = check(bill, {}, "invoice", "factory_bill")["prefill"]
        self.assertEqual(values["invoiceNumber"], "612-А")
        self.assertEqual(values["factoryBillSum"], "8250000")
        self.assertEqual(values["factoryAdvanceSum"], "8250000")
        self.assertNotIn("factoryReadyDate", values)
        spec = ("СПЕЦИФИКАЦИЯ ЗАВОДА № 612 от 9.12.2026\n"
                "Срок изготовления — 30 календарных дней после получения аванса.")
        result = check(spec, {}, "spec", "spec_final")
        self.assertEqual(result["prefill"]["orderNumber"], "612")
        self.assertIn("30 дн.", result["message"])
        self.assertNotIn("factoryReadyDate", result["prefill"])

    def test_factory_bill_keeps_order_total_and_advance_apart(self):
        text = ("СЧЁТ НА ОПЛАТУ № 5500\nЗаказ завода № 5500\nСумма: 12 000 000 тенге\n"
                "Итого: 12 000 000\nАванс 30%: 3 600 000 тенге\nГотовность: 12.12.2026")
        res = check(text, {}, "invoice", "factory_bill")
        self.assertEqual(res["prefill"], {"factoryBillSum": "12000000", "factoryAdvanceSum": "3600000",
                                          "invoiceNumber": "5500", "orderNumber": "5500", "factoryReadyDate": "2026-12-12"})
        self.assertNotIn("от 12.12.2026", res["message"])  # срок готовности — не дата счёта
        self.assertEqual(check(text, {}, "invoice", "factory_invoice")["prefill"]["factoryAdvanceSum"], "3600000")
        self.assertEqual(check(text, {}, "invoice", "customer_invoice")["prefill"], {"customerAdvanceSum": "3600000"})

    def test_invoice_total_without_a_total_row(self):
        text = "СЧЁТ НА ОПЛАТУ № 7700\nСумма НДС: 1 285 714\nСумма: 12 000 000 тенге\nАванс 30%: 3 600 000 тенге"
        res = check(text, {}, "invoice", "factory_bill")
        self.assertEqual(res["prefill"]["factoryBillSum"], "12000000")
        self.assertEqual(res["prefill"]["factoryAdvanceSum"], "3600000")
        self.assertIn("Сумма: 12 000 000", res["message"].replace("\u00a0", " "))
        only_vat = check("СЧЁТ НА ОПЛАТУ № 1\nСумма НДС: 100 000", {}, "invoice", "factory_bill")
        self.assertNotIn("factoryBillSum", only_vat["prefill"])

    def test_payment_must_match_advance_sum_and_receiver(self):
        text = "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 7\nПолучатель: ООО «Завод Гладиум»\nСумма: 3 600 000,00"
        deal = {"factory": "Завод Гладиум", "factoryAdvanceSum": "3600000"}
        self.assertEqual(payment_problem(text, "factory_payment", deal), "")
        self.assertIn("нет суммы", payment_problem(text.replace("3 600 000", "13 600 000"), "factory_payment", deal))
        self.assertIn("получателя", payment_problem(text.replace("Гладиум", "Стальдор"), "factory_payment", deal))
        self.assertIn("нашу компанию", payment_problem(text, "customer_advance_payment", {}))
        self.assertEqual(payment_problem("Плательщик: ТОО «Заказчик»\n" + text.replace("ООО «Завод Гладиум»", "ТОО «ENTRYX»"),
                                         "customer_advance_payment", {"customerAdvanceSum": "3600000", "customerCompany": "Заказчик"}), "")
        self.assertFalse(check("Меню кафе. Суп 1200", {}, "payment", "customer_advance_payment")["ok"])

    def test_installation_documents_reject_a_cafe_menu(self):
        menu = "МЕНЮ КАФЕ\nСуп дня 1200 тенге\nАктуальные цены"
        for slot in ("mont_contract", "mont_contract_signed", "smr_contract", "mont_invoice", "mont_prepay",
                     "biot_docs", "site_act", "layout", "gpr"):
            self.assertFalse(check(menu, {}, None, slot)["ok"], slot)
        good = {"biot_docs": "Журнал инструктажа по технике безопасности", "site_act": "АКТ готовности объекта",
                "layout": "Раскладка дверей по этажам", "gpr": "График производства работ",
                "mont_invoice": "СЧЁТ НА ОПЛАТУ № 5\nАванс 30%: 900 000", "mont_prepay": "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ № 3",
                "smr_contract": "ДОГОВОР подряда. Предмет договора: монтаж дверей. " + "Условия. " * 300}
        for slot, text in good.items():
            res = check(text, {}, None, slot)
            self.assertTrue(res["ok"], slot)
            self.assertEqual(res["prefill"], {}, slot)  # счёт на монтаж не пишет сумму аванса заводу

    def test_doors_named_in_lines_without_a_table(self):
        self.assertEqual(doc_check.spec_quantity("СПЕЦИФИКАЦИЯ\nДвери квартирные — 150 шт"), 150)
        self.assertEqual(doc_check.spec_quantity("СПЕЦИФИКАЦИЯ\nДвери квартирные — 150 шт\nДвери тамбурные — 10 шт"), 160)
        self.assertEqual(doc_check.spec_quantity("СПЕЦИФИКАЦИЯ\nДвери квартирные — 150 шт\nДвери тамбурные — 10 шт\n"
                                                 "Всего дверей: 160 шт"), 160)
        self.assertEqual(doc_check.spec_quantity("Спецификация: 150 дверей квартирных"), 150)
        self.assertIsNone(doc_check.spec_quantity("Спецификация: 150 дверей квартирных и 12 дверей тамбурных"))
        self.assertIsNone(doc_check.spec_quantity("Договор на 150 дверей"))

    def test_scan_is_not_blocked(self):
        res = check("", {}, "contract")
        self.assertTrue(res["ok"])
        self.assertIn("скан", res["message"])


@unittest.skipUnless(any(f.exists() for f in __import__("stamp").FONTS), "нет шрифта с кириллицей")
class StampTests(unittest.TestCase):
    TEXT = "Подписал Менеджер Данил, 22.10.2026 в 9:38"

    def test_pdf_gets_signature_line_and_signatures_stack(self):
        import fitz
        doc = fitz.open()
        doc.new_page().insert_text((50, 72), "Specification")
        once = stamp("spec.pdf", doc.tobytes(), self.TEXT)
        twice = stamp("spec.pdf", once, "Подписал Закупщик Юлия, 22.10.2026 в 10:01")
        text = " ".join(fitz.open(stream=twice, filetype="pdf")[0].get_text().split())
        self.assertIn(self.TEXT, text)
        self.assertIn("Подписал Закупщик Юлия", text)

    def test_xlsx_gets_signature_row(self):
        from openpyxl import Workbook, load_workbook
        wb = Workbook()
        wb.active.append(["Дверь", 2])
        buf = io.BytesIO()
        wb.save(buf)
        out = stamp("spec.xlsx", buf.getvalue(), self.TEXT)
        values = [c.value for row in load_workbook(io.BytesIO(out)).active.iter_rows() for c in row]
        self.assertIn(self.TEXT, values)

    def test_unknown_or_broken_file_is_left_alone(self):
        self.assertIsNone(stamp("spec.docx", b"x", self.TEXT))
        self.assertIsNone(stamp("spec.pdf", b"not a pdf", self.TEXT))
        self.assertEqual(stamped_name("spec (подписано).pdf"), "spec (подписано).pdf")


if __name__ == "__main__":
    unittest.main()


class SealTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from engine import Store
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "t.db")

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def test_seal_runs_in_background_only_for_contract(self):
        from doc_check import Checker, sha

        class Reader:
            def read(self, name, data, kind):
                return {"text": CONTRACT, "summary": doc_table.main(CONTRACT)["summary"]}

        release = threading.Event()  # модель «отвечает», пока тест не увидел состояние running

        class Seal:
            calls = []

            def check(self, name, data):
                release.wait(5)
                self.calls.append(name)
                return {"customer_signature": "yes", "supplier_signature": "no", "customer_stamp": "yes",
                        "supplier_stamp": "no", "comment": "нет подписи поставщика"}

        seal = Seal()
        c = Checker(self.store, Reader(), seal)
        res = c.run("contract.pdf", b"%PDF-1", "contract")
        self.assertEqual(res["seal"]["status"], "running")
        release.set()
        c.pool.shutdown(wait=True)
        state = c.seal(sha(b"%PDF-1"))
        self.assertEqual(state["status"], "done")
        self.assertFalse(state["ok"])
        self.assertEqual(state["text"], "Проверьте: подпись нашей стороны: нет. нет подписи поставщика")
        c.pool = type(c.pool)(max_workers=1)
        self.assertEqual(c.run("contract.pdf", b"%PDF-1", "contract")["seal"]["status"], "done")  # повторно не зовём
        self.assertNotIn("seal", c.run("spec.pdf", b"%PDF-2", "spec"))
        self.assertEqual(seal.calls, ["contract.pdf"])

    def test_wait_seal_completes_both_signed_files_without_a_second_attempt(self):
        from doc_check import Checker

        class Seal:
            def check(self, name, data):
                return {"customer_signature": "yes", "supplier_signature": "yes", "customer_stamp": "yes"}

        checker = Checker(self.store, None, Seal())
        try:
            digests = [checker.start_seal(name, data, True)["sha"] for name, data in
                       (("contract.pdf", b"signed-contract"), ("spec.pdf", b"signed-spec"))]
            self.assertTrue(all(checker.wait_seal(digest, 5)["status"] == "done" for digest in digests))
            self.assertTrue(all(checker.seal(digest)["ok"] for digest in digests))
        finally:
            checker.pool.shutdown(wait=True)

    def test_wait_seal_reports_failed_signature_service(self):
        from doc_check import Checker

        class Seal:
            def check(self, name, data):
                raise RuntimeError('signature service unavailable')

        checker = Checker(self.store, None, Seal())
        try:
            digest = checker.start_seal('contract.pdf', b'signed-contract', True)['sha']
            self.assertEqual(checker.wait_seal(digest, 5)['status'], 'failed')
        finally:
            checker.pool.shutdown(wait=True)

    def test_all_signed_text(self):
        from doc_check import seal_text
        text, ok = seal_text({"customer_signature": "yes", "supplier_signature": "yes", "customer_stamp": "yes"})
        self.assertTrue(ok)
        self.assertEqual(text, "Подписи обеих сторон и печать заказчика есть")
        text, ok = seal_text({"customer_signature": "unclear", "supplier_signature": "yes", "customer_stamp": "no"})
        self.assertEqual(text, "Проверьте: подпись заказчика: не разобрать, печать заказчика: нет")
