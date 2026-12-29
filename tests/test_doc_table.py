import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))
from doc_table import main, number  # noqa: E402

# Так Document Extractor Dify отдаёт лист xlsx: шапка не в первой строке, пустые ячейки — nan, внизу итог.
SPEC = """| Unnamed: 0 | Unnamed: 1 | Unnamed: 2 | Unnamed: 3 | Unnamed: 4 | Unnamed: 5 | Unnamed: 6 | Unnamed: 7 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| nan | nan | ООО "Гладиум-Сервис", ИНН 3100038557 | nan | nan | nan | nan | nan |
| nan | nan | БИК 044525593 АО "АЛЬФА-БАНК" | nan | nan | nan | nan | nan |
| nan | nan | Спецификация № 60/2 от 04.09.2026 | nan | nan | nan | nan | nan |
| nan | № | Наименование | Кол-во, ед. | Высота двери по коробке, мм | Ширина двери по коробке, мм | цена за шт | стоимость |
| nan | 1 | Дверь ДП-01(EI60) | 1 | 2080 | 960 | 16 180 | 16180 |
| nan | 2 | Дверь ДМ  Техническая | 5 | 2080 | 860 | 10380.0 | 51900 |
| nan | nan | nan | 6 | nan | nan | nan | 68080 |
| nan | 1. | Срок изготовления 15-20 рабочих дней | nan | nan | nan | nan | nan |
"""


def summary(text, ext="xlsx"):
    return json.loads(main(text, ext)["summary"])


class DocTableTests(unittest.TestCase):
    def test_spec_table_is_counted_without_model(self):
        s = summary(SPEC)
        self.assertEqual(s["method"], "table")
        self.assertEqual(s["totals"], {"positions": 2, "qty": 6, "sum": 68080, "currency": None})
        self.assertEqual(s["items"][1], {"name": "Дверь ДМ Техническая", "size": "2080х860", "qty": 5, "unit": None,
                                         "price": 10380, "sum": 51900})
        self.assertEqual(s["number"], "60/2")
        self.assertEqual(s["date"], "04.09.2026")
        self.assertEqual(s["parties"], ['ООО "Гладиум-Сервис"'])  # банк из реквизитов не сторона
        self.assertEqual(s["notes"], [])

    def test_totals_row_disagreeing_with_rows_is_reported(self):
        s = summary(SPEC.replace("| nan | nan | nan | 6 |", "| nan | nan | nan | 7 |"))
        self.assertEqual(s["totals"]["qty"], 6)
        self.assertEqual(s["notes"], ["в строке итогов 7 шт, по строкам 6 шт"])

    def test_labeled_totals_in_name_or_other_column_are_not_positions(self):
        for label in ("ИТОГО", "Всего"):
            for cell in (f"| nan | nan | {label} | 6 |", f"| {label} | nan | nan | 6 |"):
                with self.subTest(cell=cell):
                    s = summary(SPEC.replace("| nan | nan | nan | 6 |", cell))
                    self.assertEqual(s["totals"], {"positions": 2, "qty": 6, "sum": 68080, "currency": None})

    def test_text_without_table_gives_preview(self):
        s = summary("ДОГОВОР № 94/25/KZ\nг. Белгород «17» марта 2025 г.\nТОО «EntryX» и ООО «Гладиум»", "pdf")
        self.assertEqual(s["method"], "text")
        self.assertEqual(s["items"], [])
        self.assertEqual(s["number"], "94/25/KZ")
        self.assertEqual(s["date"], "17.03.2025")
        self.assertIn("ДОГОВОР", s["preview"])

    def test_empty_text_is_unreadable(self):
        out = main("", "pdf")
        self.assertEqual(out["chars"], 0)
        self.assertFalse(json.loads(out["summary"])["readable"])

    def test_scan_pdf_asks_for_ocr_but_xlsx_does_not(self):
        self.assertTrue(json.loads(main("  12 ", "pdf")["summary"])["need_ocr"])
        self.assertFalse(json.loads(main("", "xlsx")["summary"])["need_ocr"])
        self.assertFalse(json.loads(main(SPEC, "pdf")["summary"])["need_ocr"])
        self.assertEqual(main(SPEC)["positions"], 2)

    def test_numbers(self):
        self.assertEqual(number("14 400 ₽"), 14400)
        self.assertEqual(number("1,2"), 1.2)
        self.assertEqual(number("16180.0"), 16180)
        self.assertIsNone(number("Правое"))
        self.assertIsNone(number("nan"))


if __name__ == "__main__":
    unittest.main()
