"""Задача «Новая сделка от менеджера»: дубли, типы дверей, любые форматы файлов."""
import io
import sys
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))

import doc_formats
from deal_names import similar_names
from sales import normalize_phone
from sales_intake import _fields, preview


def xlsx(rows):
    return doc_formats._workbook([("ТЗ", rows)])


def strict(data):
    """Тот же файл, как его сохраняет Excel на Mac: Strict Open XML."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            content = source.read(item)
            for purl, standard in doc_formats.NAMESPACES.items():
                content = content.replace(standard, purl)
            target.writestr(item.filename, content)
    return out.getvalue()


SPEC = [["ТЗ на квартирные двери ЖК ОТАУ — 107 шт"], ["Наименование", "Размер"],
        ["Дверь входная квартирная", "2050х960"], ["Цвет: муар черный RAL 9005"]]


class DuplicateNames(unittest.TestCase):
    def test_same_object_written_differently(self):
        for name in ("жк отау", "«ОАТУ»", "Otau", "ЖК Отауу"):
            self.assertTrue(similar_names(name, "ЖК Отау"), name)
        self.assertTrue(similar_names("Дарын", "Daryn"))

    def test_numbers_blocks_and_other_objects_stay_apart(self):
        for first, second in (("Отау 1", "Отау 2"), ("Отау, блок А", "Отау, блок Б"), ("Отау II", "Отау III"),
                              ("Отау", "Отау 2"), ("Атлант", "Highvill"), ("Отау", "Арман")):
            self.assertFalse(similar_names(first, second), (first, second))


class Phones(unittest.TestCase):
    def test_both_spellings_are_one_number(self):
        self.assertEqual(normalize_phone("8 701 123 45 67"), "+77011234567")
        self.assertEqual(normalize_phone("+7(701)123-45-67"), "+77011234567")
        self.assertEqual(normalize_phone("7011234567"), "+77011234567")
        with self.assertRaises(ValueError):
            normalize_phone("12345")


class Formats(unittest.TestCase):
    def check(self, result):
        self.assertEqual(result["fields"]["doorsCount"], "107")
        self.assertEqual(result["fields"]["doorType"], "Квартирные")
        self.assertIn("2050×960", result["summary"])
        self.assertIn("RAL 9005", result["summary"])
        self.assertNotIn("warning", result)
        self.assertNotIn("question", result)

    def test_xlsx_and_strict_xlsx_give_the_same_summary(self):
        self.check(preview("tz.xlsx", xlsx(SPEC), convert=False))
        self.assertIn(doc_formats.STRICT, zipfile.ZipFile(io.BytesIO(strict(xlsx(SPEC)))).read("xl/workbook.xml"))
        self.check(preview("tz.xlsx", strict(xlsx(SPEC)), convert=False))

    def test_old_xls_is_read_and_converted_copy_is_xlsx(self):
        data = (Path(__file__).resolve().parents[1] / "bridge" / "tests" / "fixtures" / "sales-spec.xls").read_bytes()
        name, copy = doc_formats.readable_copy("tz.xls", data)
        self.assertEqual(name, "tz.xlsx")
        self.assertTrue(copy.startswith(b"PK"))

    def test_csv_in_windows_encoding(self):
        data = "ТЗ;квартирные двери\nКоличество;107 шт\n".encode("cp1251")
        self.assertEqual(preview("tz.csv", data, convert=False)["fields"]["doorsCount"], "107")

    def test_invoice_in_tz_slot_is_a_question_not_a_refusal(self):
        result = preview("bill.xlsx", xlsx([["Счет на оплату № 15"], ["Двери", "10 шт"]]), convert=False)
        self.assertTrue(result["question"].startswith("Это ТЗ заказчика?"))

    def test_contract_prefills_buyer_and_doors(self):
        data = xlsx([["Договор поставки № 15"],
                     ["Поставщик: ТОО «Entryx», Покупатель: ТОО «Заказчик тест»"],
                     ["Объект: ЖК Элит 600"], ["120 технических дверей"]])
        result = preview("contract.xlsx", data, convert=False)
        self.assertEqual(result["documentKind"], "contract")
        self.assertEqual(result["fields"]["customerCompany"], "ТОО «Заказчик тест»")
        self.assertEqual(result["fields"]["doorType"], "Технические")
        self.assertNotIn("question", result)

    def test_password_and_damage_are_named(self):
        for name, data, reason in (("tz.xlsx", doc_formats.OLE + b"x" * 64, "паролем"),
                                   ("tz.pdf", b"%PDF-1.4 broken", "повреждён")):
            self.assertIn(reason, preview(name, data, convert=False)["warning"])

    def test_photos_of_one_upload_become_one_document_in_order(self):
        from PIL import Image
        import pymupdf
        photos = []
        for index, size in enumerate(((200, 100), (100, 200))):
            out = io.BytesIO()
            Image.new("RGB", size, "white").save(out, "JPEG")
            photos.append((f"{index}.jpg", out.getvalue()))
        name, data = doc_formats.merge_images(photos)
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            self.assertEqual([page.rect.width > page.rect.height for page in pdf], [True, False])
        self.assertIn("пустой", doc_formats.photo_problem(photos[0][1]))


class TableCount(unittest.TestCase):
    def test_row_number_is_not_the_door_count(self):
        book = openpyxl.Workbook()
        for row in (["Объект", "ЖК Проверка"], ["№", "Наименование", "Кол-во, шт"],
                    [1, "Дверь техническая 2100x900", 12], [2, "Техническая дверь 2100x1000", 8]):
            book.active.append(row)
        buffer = io.BytesIO()
        book.save(buffer)
        self.assertEqual(preview("tz.xlsx", buffer.getvalue(), convert=False)["fields"]["doorsCount"], "20")

    def test_row_numbers_in_plain_text_and_real_counts(self):
        self.assertNotIn("1", _fields("1 Дверь техническая 2100x900 12")[0].get("doorsCount", ""))
        for text in ("Нужно 312\nдверей", "ЖК Highvill — 312 технических дверей", "312 дверей, срок 30", "| Всего | 312 дверей |"):
            self.assertEqual(_fields(text)[0]["doorsCount"], "312", text)


class Converter(unittest.TestCase):
    def test_unreadable_file_is_not_sent_and_dead_converter_is_skipped(self):
        import httpx
        import sales_intake
        with patch.object(sales_intake, "_converter_down_until", 0.0), \
                patch.object(sales_intake, "converted_count", side_effect=httpx.ConnectTimeout("x")) as call:
            preview("tz.xlsx", doc_formats.OLE + b"x" * 64)
            call.assert_not_called()
            preview("tz.xlsx", xlsx(SPEC))
            self.assertEqual(preview("tz.xlsx", xlsx(SPEC))["fields"]["doorsCount"], "107")
            call.assert_called_once()


class NextStepName(unittest.TestCase):
    def test_next_step_names_the_assigned_manager(self):
        from engine import Engine
        engine = Engine.__new__(Engine)
        engine.accounts = SimpleNamespace(list=lambda: [{"login": "m@x.kz", "name": "Максим"}])
        step = {"role": "manager", "card": "П2/1", "task": "Подготовить ТЗ."}
        self.assertEqual(engine.who([step], {"managerLogin": "m@x.kz"}), "Максим — подготовить ТЗ")
        self.assertNotIn("Максим", engine.who([step], {}))


if __name__ == "__main__":
    unittest.main()
