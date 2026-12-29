import os, sys, json, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p7 import report

CONTRACT = """Договор поставки № Т-1/2026 от 14.12.2026
Поставщик ТОО ENTRYX, БИН 123456789012, Банк А, ИИК KZ123456789012345678
Заказчик ТОО Тест, БИН 234567890123, Банк Б, ИИК KZ234567890123456789
Предмет договора: поставка дверей по спецификации (приложение 1).
Сумма договора: 20 380 544,64 тенге. НДС 16%
4.1 Срок поставки 45 дней. Начало 30.09.2026
5.1 Аванс 30%. Остаток через 15 дней
6.2 Пеня 0,5% в день от стоимости недопоставленного товара, не более 10%."""
SPEC = """Спецификация № 1. Приложение 1
Блок 8. Начало 30.09.2026
1. Двери ДТ-1 120 шт.
Итого 20 380 544,64"""


def sample(n):
    c, s = CONTRACT, SPEC
    entered = "Т-1/2026"
    if n == 2:
        s = s.replace("20 380 544,64", "19 320 000")
    if n == 3:
        s = s.replace("30.09", "29.09")
    if n == 4:
        s += "\n7. Установка каркаса окон и балконных пар из ПВХ"
    if n == 5:
        c = c.split(", не более")[0]
    if n == 6:
        c += "\nСм. приложение 2"
    if n == 7:
        entered = "Т-99/2026"
    if n == 8:
        c = c.replace("45 дней", "60 дней")
    if n == 12:
        s = s.replace("120 шт", "110 шт")
    with patch.dict(
        os.environ,
        P7_COMPANIES=json.dumps({"Entryx": {"bin": "123456789012", "bank": "Банк А"}}),
    ):
        result = report(
            c,
            s,
            dict(ourCompany="Entryx", salesFactoryLeadDays=30, deliveryDays=7),
            dict(
                contract="20380544.64",
                rows=[dict(name="ДТ-1", quantity=120, factory_kzt="118000")],
            ),
            dict(total="20380544.64"),
            "П7/6" if n == 8 else "П7/5" if n == 7 else "П7/1",
            dict(salesContractRegistry=entered),
            CONTRACT if n == 8 else "",
            signatures=True,
        )
    return result


class P7(unittest.TestCase):
    def test_signed_penalty_and_clause(self):
        for old, new in [("0,5%", "0,6%"), ("недопоставленного", "отгруженного")]:
            result = report(
                CONTRACT.replace(old, new),
                SPEC,
                {},
                {},
                {},
                "П7/6",
                {},
                CONTRACT,
                signatures=True,
            )
            self.assertEqual(result["rows"][-1]["n"], 11)
            self.assertIn("6.2", result["rows"][-1]["reason"])

    def test_supplier_name_ends_before_buyer(self):
        from p7 import facts

        self.assertEqual(
            facts("Поставщик ТОО ENTRYX и Покупатель ТОО Тест.")["supplier"],
            "ТОО ENTRYX",
        )

    def test_clean(self):
        data = sample(1)
        self.assertEqual([x for x in data["rows"] if x["state"] != "green"], [])
        self.assertIn("2 038 054,46", data["rows"][3]["reason"])

    def test_contract_date_is_not_taken_from_delivery_clause(self):
        from p7 import facts

        contract = "Поставка до 26 февраля 2027 года.\nДоговор поставки № 1 от 28 декабря 2026 года."
        self.assertEqual(facts(contract)["date"], "28.12.2026")
        result = report(contract, "", {}, {}, {}, "П7/1", {})
        self.assertIn("26.02.2027", result["rows"][0]["reason"])

    def test_spec_total_and_legacy_names_without_footer(self):
        contract = "Договор поставки № 1. Стоимость договора 120 000 тенге."
        spec = "| Наименование | Количество | Цена |\n| Дверь А | 2 | 60 000 |"
        calc = {"contract": "120000", "rows": [{"name":"Дверь А · Просчёт", "quantity":2, "unit_price":"60000"}]}
        result = report(contract, spec, {}, calc, {"total":"120000"}, "П7/1", {})
        self.assertEqual(result["rows"][6]["state"], "green", result["rows"][6])
        self.assertEqual(result["rows"][7]["state"], "green", result["rows"][7])

    def test_finance_prefers_explicit_contract_advance_to_calculated_value(self):
        contract = "Договор поставки № 1. Стоимость договора 120 000 тенге. Аванс (25 %) составляет 28 000,50 ₸."
        result = report(contract, "", {"customerAdvanceSum": "31000"}, {"contract": "130000"}, {}, "П7/2", {})
        finance = result["facts"]["finance"]
        self.assertIn("28 000,50 ₸", finance)
        self.assertNotIn("31 000", finance)

    def test_differences(self):
        for n, k in [(2, 7), (3, 1), (4, 3), (5, 4), (6, 5), (7, 10), (8, 11), (12, 8)]:
            with self.subTest(case=n):
                r = sample(n)["rows"][k - 1]
                self.assertEqual(r["state"], "yellow" if n == 7 else "red", r)
                if n == 5:
                    self.assertIn("101 902,72", r["reason"])
                if n == 8:
                    self.assertIn("4.1", str(r["quotes"]))
