import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from chat_fill import looks_like_question, parse  # noqa: E402

CONTRACT_CARD = [
    {"key": "techDoors", "label": "Двери", "type": "bool", "choices": ["Технические", "Квартирные"]},
    {"key": "needCustomerAdvance", "label": "Аванс по договору", "type": "bool", "choices": ["Нужен", "Не нужен"]},
    {"key": "customerAdvanceDue", "label": "Аванс оплатить до", "type": "date", "required": False},
    {"key": "paymentDays", "label": "Оплата, дней после поставки", "type": "number", "min": 0},
]
TODAY = date(2026, 12, 3)


class ChatFillTests(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(parse(text, CONTRACT_CARD, TODAY), expected, text)

    def test_short_phrase_from_the_boss(self):
        self.check("двери технические, аванс не нужен, 20 дней",
                   {"techDoors": "Технические", "needCustomerAdvance": "Не нужен", "paymentDays": "20"})

    def test_advance_with_date_and_bank_days(self):
        self.check("квартирные, аванс нужен до 15.12, оплата 15 банковских дней",
                   {"techDoors": "Квартирные", "needCustomerAdvance": "Нужен", "customerAdvanceDue": "2026-12-15",
                    "paymentDays": "15"})

    def test_sentences_and_month_names(self):
        self.check("Двери технические. Аванс нужен, оплатить до 20 декабря. Оплата 15 дней после поставки",
                   {"techDoors": "Технические", "needCustomerAdvance": "Нужен", "customerAdvanceDue": "2026-12-20",
                    "paymentDays": "15"})

    def test_advance_term_is_not_payment_days(self):
        self.check("аванс 5 дней с момента счёта, двери квартирные",
                   {"techDoors": "Квартирные", "needCustomerAdvance": "Нужен"})

    def test_without_advance(self):
        self.check("технические без аванса", {"techDoors": "Технические", "needCustomerAdvance": "Не нужен"})

    def test_date_without_year_in_the_past_means_next_year(self):
        self.check("аванс до 15.01", {"needCustomerAdvance": "Нужен", "customerAdvanceDue": "2027-01-15"})

    def test_unrelated_text_gives_nothing(self):
        self.check("привет, как дела", {})
        self.assertTrue(looks_like_question("когда отгрузка по Элит"))
        self.assertTrue(looks_like_question("двери уже приехали?"))
        self.assertFalse(looks_like_question("двери технические, 20 дней"))


if __name__ == "__main__":
    unittest.main()
