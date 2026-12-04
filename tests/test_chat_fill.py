import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from chat_fill import looks_like_question, parse, unread_dates  # noqa: E402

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

    def test_field_label_with_several_words_before_the_colon(self):
        trucks = [{"key": "truckCount", "label": "Количество и тип машин", "type": "text"}]
        self.assertEqual(parse("Количество и тип машин: 2 фуры 20 т", trucks, TODAY), {"truckCount": "2 фуры 20 т"})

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

    def test_iso_date(self):
        self.check("аванс до 2026-12-20", {"needCustomerAdvance": "Нужен", "customerAdvanceDue": "2026-12-20"})

    def test_tomorrow_and_weekdays(self):  # 3 декабря 2026 — четверг
        for text, day in [("аванс оплатить завтра", "04"), ("аванс до пятницы", "04"), ("аванс в среду", "09"),
                          ("аванс до четверга", "10"), ("аванс до понедельника.", "07"),
                          ("аванс послезавтра", "05")]:
            self.check(text, {"needCustomerAdvance": "Нужен", "customerAdvanceDue": f"2026-12-{day}"})
        self.check("оплатить до пятницы", {"customerAdvanceDue": "2026-12-04"})

    def test_next_week_day(self):  # 3 декабря 2026 — четверг: «следующая пятница» — на следующей неделе
        for text, day in [("аванс в следующую пятницу", "11"), ("аванс до следующего понедельника", "07"),
                          ("аванс в следующую среду", "09")]:
            self.check(text, {"needCustomerAdvance": "Нужен", "customerAdvanceDue": f"2026-12-{day}"})
        self.check("оплатить в следующую пятницу", {"customerAdvanceDue": "2026-12-11"})

    def test_casual_words_do_not_become_a_date(self):
        for text in ["завтра позвоню заказчику", "приеду к вам завтра", "оплатить не завтра",
                     "в следующий раз оплатить", "по средам не работаем"]:
            self.assertNotIn("customerAdvanceDue", parse(text, CONTRACT_CARD, TODAY), text)

    def test_date_that_was_not_understood_is_reported(self):
        def unread(text):
            return [f["key"] for f in unread_dates(text, CONTRACT_CARD, parse(text, CONTRACT_CARD, TODAY), TODAY)]

        for text in ["аванс в следующий раз до среды утром", "аванс до конца декабря", "аванс на следующей неделе",
                     "аванс оплатить 15-го", "аванс до 32.13"]:
            self.assertEqual(unread(text), ["customerAdvanceDue"], text)
        for text in ["аванс до пятницы", "аванс до 15.12", "аванс 5 дней с момента счёта", "оплата 20 дней",
                     "завтра позвоню заказчику", "напомни про аванс на следующей неделе", "аванс не нужен"]:
            self.assertEqual(unread(text), [], text)

    def test_unrelated_text_gives_nothing(self):
        self.check("привет, как дела", {})
        self.assertTrue(looks_like_question("когда отгрузка по Элит"))
        self.assertTrue(looks_like_question("двери уже приехали?"))
        self.assertFalse(looks_like_question("двери технические, 20 дней"))


if __name__ == "__main__":
    unittest.main()
