"""Бот-ассистент: фразы и критерии приёмки из ТЗ «Бот Entryx AI» (35 функций)."""
import json
import re
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import test_target_flow as flow
import bot_rules
from bot import Bot
from chat_views import ChatViews
from engine import BUSINESS_TZ, STEP_CATALOG

NAMES = {"a": "ЖК «Атлант» · ENX-152", "s": "ЖК Северный · ENX-139", "d": "ЖК Достык Плаза · ENX-131",
         "q": "ЖК «Қайнар» · ENX-149", "p1": "ДЕМО ЖК-1", "p10": "ДЕМО ЖК-10"}
TODAY = date(2026, 12, 11)  # пятница

# (фраза из ТЗ, номер функции, что бот должен понять)
SPEC = [
    ("Статус Атлант", 1, "status"), ("Как дела по Северному?", 1, "status"), ("Какой этап у Северного?", 1, "status"),
    ("Где груз?", 2, "where"), ("Где груз по Северному?", 2, "where"), ("Где машина?", 2, "where"),
    ("Кто отвечает за Атлант?", 3, "team"), ("Менеджер Северного?", 3, "team"), ("Кто ведёт Атлант?", 3, "team"),
    ("Чей сейчас шаг?", 4, "turn"), ("Кто должен ответить?", 4, "turn"), ("На ком сейчас Северный?", 4, "turn"),
    ("Что от меня нужно?", 5, "mine"), ("Что мне делать?", 5, "mine"), ("Что дальше?", 5, "mine"),
    ("Что на этой неделе?", 6, "week"),
    ("Какие документы есть?", 7, "docs"),
    ("Какие документы есть по Достык Плаза?", 8, "docs"), ("Какие документы есть по Атланту?", 8, "docs"),
    ("Какие документы по Северному?", 8, "docs"),
    ("Найди спецификацию по Достык Плаза", 9, "doc_find"), ("Найди спецификацию по Атланту", 9, "doc_find"),
    ("Покажи договор по Северному", 9, "doc_find"), ("Найди доверенность по Атланту", 9, "doc_find"),
    ("Сводка", 10, "summary"),
    ("Мои проекты", 11, "projects"), ("Покажи проекты", 11, "projects"),
    ("Спроси у Юлии, подписала ли она договор?", 12, "ask"),
    ("Скажи Жене, что документы готовы", 13, "tell"),
    ("Тегни Мадину, проверить счёт", 14, "mention"),
    ("Поставь Мадине задачу проверить счёт до пятницы", 15, "task"),
    ("Напиши заводу, что ждём отгрузку", 16, "letter"),
    ("Статус ENX-149", 17, "order"),
    ("Что горит?", 18, "hot"), ("Какие проблемы?", 18, "hot"), ("Что стоит?", 18, "hot"),
    ("Что просрочено?", 18, "hot"), ("Кто отстаёт?", 18, "hot"), ("Что горит в CRM?", 18, "hot"),
    ("Сколько заказов в работе?", 19, "overview"), ("Статус сделок", 19, "overview"), ("Что в CRM?", 19, "overview"),
    ("Заказы Данила", 20, "manager_orders"), ("Что у Максима?", 20, "manager_orders"),
    ("Загрузка Гульбану", 20, "manager_orders"),
    ("Заказы по менеджерам", 21, "managers"),
    ("Заказы завода Гладиум", 22, "factory_orders"), ("Что у Лидера?", 22, "factory_orders"),
    ("Заказы по заводам", 23, "factories"),
    ("Что на погрузке?", 24, "stage_orders"), ("Сколько заказов на изготовлении?", 24, "stage_orders"),
    ("Что ожидает оплату?", 24, "stage_orders"),
    ("Что отложено?", 25, "deferred"), ("Какие заказы отменены?", 25, "cancelled"),
    ("На какую сумму заказы?", 26, "money"), ("Какие самые крупные заказы?", 26, "money"),
    ("Сколько в среднем идёт заказ?", 27, "analytics"), ("Что сделал бот?", 27, "analytics"),
    ("Аналитика", 27, "analytics"),
    ("Загрузка по людям", 28, "people_load"), ("У кого зависли заказы?", 28, "people_load"),
    ("Кто держит заказы?", 28, "people_load"),
    ("Что нового?", 29, "news"), ("Какие новости?", 29, "news"), ("Открой ленту", 29, "news"),
    ("Последние события", 30, "journal"), ("Что сегодня произошло?", 30, "journal"), ("Журнал", 30, "journal"),
    ("Ближайшие поставки", 31, "upcoming"), ("Когда привезут?", 31, "upcoming"),
    ("Закрытые заказы", 32, "closed"),
    ("Что ты можешь?", 33, "capabilities"), ("Что ты умеешь?", 33, "capabilities"),
    ("Чем ты можешь помочь?", 33, "capabilities"),
    ("Привет", 34, "hello"), ("Спасибо", 34, "thanks"),
    ("Расскажи анекдот", 35, None),
]


def understand(query: str, **kw):
    options = {"names": NAMES, "managers": ["Данил", "Максим", "Гульбану"],
               "factories": ["Гладиум", "Лидер", "Арсенал"], "me": {"manager"}, "today": TODAY, **kw}
    return bot_rules.recognize(query, **options)


class RuleTests(unittest.TestCase):
    def test_every_phrase_from_the_spec(self):
        for phrase, function, kind in SPEC:
            with self.subTest(f"{function}: {phrase}"):
                found = understand(phrase)
                self.assertEqual(found and found.kind, kind)
        self.assertEqual({n for _, n, _ in SPEC}, set(range(1, 36)))

    def test_project_names_in_any_form(self):
        for phrase, expected in (("Статус Атлант", ["a"]), ("как дела по северному", ["s"]),
                                 ("статус достык плазы", ["d"]), ("Как дела по Кайнару?", ["q"]),
                                 ("статус жк-1", ["p1"]), ("статус жк 10", ["p10"]), ("СТАТУС АТЛАНТА", ["a"])):
            with self.subTest(phrase):
                self.assertEqual(understand(phrase).deals, expected)

    def test_parts_of_one_order_are_all_found(self):
        names = {"x": "ЖК-7 · 200 из 500", "y": "ЖК-7 · 300 из 500"}
        self.assertEqual(understand("статус жк-7", names=names).deals, ["x", "y"])

    def test_typos_in_endings_and_case(self):
        for phrase, kind in (("ЧТО ГОРИТ", "hot"), ("какие докумнты по Атланту", None),
                             ("где грузы", "where"), ("мои проэкты", None), ("сколько заказов на изготовление", "stage_orders")):
            with self.subTest(phrase):
                found = understand(phrase)
                if kind:
                    self.assertEqual(found.kind, kind)

    def test_errand_comes_before_everything_else(self):
        found = understand("Спроси у Юлии, где груз по Атланту?")
        self.assertEqual((found.kind, found.role, found.deals), ("ask", "yulia", ["a"]))

    def test_task_text_and_due_date(self):
        found = understand("Поставь Мадине задачу проверить счёт до пятницы")
        self.assertEqual((found.role, found.text, found.due), ("madina", "проверить счёт", date(2026, 12, 18)))
        self.assertEqual(understand("поставь Юлии задачу позвонить на завод завтра").due, date(2026, 12, 12))
        self.assertEqual(understand("поручи Руслану найти машину до 20 декабря").due, date(2026, 12, 20))
        self.assertEqual(understand("поручи Руслану найти машину до 15.01").due, date(2027, 1, 15))

    def test_message_text_keeps_only_the_message(self):
        self.assertEqual(understand("Скажи Жене, что документы готовы").text, "документы готовы")
        self.assertEqual(understand("Напиши заводу, что ждём отгрузку").text, "ждём отгрузку")

    def test_project_chat_implies_the_project(self):
        found = understand("По сделке «ЖК Северный»: где груз?", scope=["s"])
        self.assertEqual((found.kind, found.deals), ("where", ["s"]))

    def test_questions_about_the_content_go_to_the_model(self):
        for phrase in ("О чём договор по Атланту?", "Расскажи условия оплаты в договоре", "Составь письмо с извинениями"):
            with self.subTest(phrase):
                self.assertIsNone(understand(phrase))


class BotCase(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.crm, self.engine, self.store = self.case.crm, self.case.engine, self.case.store
        self.crm.data["opportunities"].clear()
        self.crm.data["tasks"].clear()
        self.store.db.execute("delete from task")
        self.store.db.execute("delete from event")
        yesterday = (datetime.now(BUSINESS_TZ) - timedelta(days=1)).replace(hour=18).isoformat()
        for deal_id, name, stage, factory, doors, total in (
                ("atlant00", "ЖК Атлант · ENX-152", "IZGOTOVLENIE", "Гладиум", "120", "46800000"),
                ("severn00", "ЖК Северный · ENX-139", "PODGOTOVKA", "Гладиум", "86", "30000000"),
                ("tumar000", "ЖК Тұмар · ENX-153", "GRANICA", "Лидер", "130", "50700000"),
                ("dostyk00", "ЖК Достык Плаза · ENX-131", "OPLACHENO", "Лидер", "96", "37400000"),
                ("otlozh00", "ЖК Алатау · ENX-136", "OTLOZHENA", "Арсенал", "40", "")):
            self.crm.data["opportunities"][deal_id] = {
                "id": deal_id, "name": name, "stage": stage, "factory": factory, "doorsCount": doors,
                "customerContractSum": total, "readyDate": "2027-01-20" if stage != "OPLACHENO" else "",
                "productionDue": "2026-12-30", "carrierName": "ИП «Степь-Транс»", "truckNumber": "305 BNM 07"}
            self.store.set_deal(deal_id, stage, 0)
        self.task("t-manager1", "atlant00", "IZGOTOVLENIE", "manager", "Старт подготовки монтажа", yesterday)
        self.task("t-yulia001", "severn00", "PODGOTOVKA", "yulia", "Загрузить счёт завода", None)
        self.task("t-ruslan01", "tumar000", "GRANICA", "ruslan", "Отметить прибытие", None)
        self.task("t-manager2", "tumar000", "GRANICA", "manager", "Проверить заказ в 1С", None, blocking=False)
        self.task("t-manager3", "severn00", "PODGOTOVKA", "manager", "Подтвердить деньги", None, blocking=False)
        self.store.add_doc("doc00001", "atlant00", "t-manager1", "contract", "Договор_Атлант.pdf", 10, "manager")
        self.store.add_doc("doc00002", "atlant00", "t-manager1", "spec", "Спецификация_Атлант.pdf", 10, "manager")
        self.engine.mailer = None
        self.views = ChatViews(self.crm, self.engine, lambda: None, lambda agent: 0)
        self.bot = Bot(self.crm, self.engine, self.views)

    def task(self, task_id, deal_id, stage, role, title, due, blocking=True):
        self.crm.data["tasks"][task_id] = {"id": task_id, "title": title, "dueAt": due, "status": "TODO"}
        self.store.add_task(task_id, deal_id, stage, 0, {"id": task_id, "role": role, "card": "1", "title": title,
                                                         "blocking": blocking}, due)

    def ask(self, query, agent="manager", scope="", login="danil"):
        return self.bot.answer(agent, login, query, scope)

    @staticmethod
    def blocks(answer, kind):
        return [b for b in answer["blocks"] if b["t"] == kind]

    @staticmethod
    def flat(answer):
        return json.dumps(answer, ensure_ascii=False)


class AnswerTests(BotCase):
    def test_every_spec_phrase_gets_an_answer(self):
        for phrase, function, kind in SPEC:
            if kind is None:
                continue
            for agent in ("manager", "rukovoditel", "logistika"):
                if kind in ("ask", "tell", "mention", "task") and agent != "manager":
                    continue
                with self.subTest(f"{function}: {phrase} ({agent})"):
                    answer = self.ask(phrase, agent=agent)
                    # Менеджеров из прототипа в тестовой базе нет, а чужой проект логист не видит —
                    # тогда фраза уходит модели.
                    if answer is None:
                        self.assertTrue(re.search("Максим|Гульбану", phrase) or (agent == "logistika" and function == 3),
                                        phrase)
                    else:
                        self.assertTrue(answer["blocks"])

    def test_status_card_has_phases_and_turn(self):
        card = self.blocks(self.ask("Статус Атлант"), "project")[0]
        self.assertEqual(card["phases"][card["phase"]], "Завод")
        self.assertIn("Гладиум", card["text"])
        self.assertIn("Данила", card["turn"])
        self.assertEqual(card["task_id"], "t-manager1")

    def test_overview_counts_only_orders_in_work(self):
        head = self.ask("Сколько заказов в работе?", agent="rukovoditel")["blocks"][0]["text"]
        self.assertIn("3 заказа в работе на 127,5 млн ₸ (336 дверей)", head)
        self.assertIn("оплачено — 1, отложено — 1", head)

    def test_overdue_order_is_hot(self):
        answer = self.ask("Что горит?")
        rows = self.blocks(answer, "orders")[0]["rows"]
        self.assertEqual([(r["name"], r["pill"]) for r in rows], [("ЖК Атлант", "Просрочено")])

    def test_cycle_shorter_than_a_day_is_not_zero(self):
        for days, expected, tile in ((0.1, "в среднем меньше дня", "<1"), (3, "в среднем 3 дня", 3)):
            with self.subTest(days):
                self.store.db.execute("delete from event")
                for at in (datetime(2026, 12, 1, 9), datetime(2026, 12, 1, 9) + timedelta(days=days)):
                    self.store.db.execute("insert into event (deal_id, kind, text, at) values (?,?,?,?)",
                                          ("dostyk00", "stage", "этап", at.isoformat()))
                answer = self.ask("Аналитика", agent="rukovoditel")
                self.assertIn(expected, answer["blocks"][0]["text"])
                self.assertEqual(self.blocks(answer, "tiles")[0]["items"][0]["v"], tile)

    def test_money_does_not_invent_missing_sums(self):
        self.crm.data["opportunities"]["severn00"]["customerContractSum"] = ""
        self.assertIn("Сумма договора не вписана в 1 заказе", self.flat(self.ask("На какую сумму заказы?", agent="rukovoditel")))

    def test_role_sees_only_its_projects(self):
        for phrase in ("Мои проекты", "Чей сейчас шаг?", "Сколько заказов в работе?", "Где груз?", "Что нового?",
                       "Какие документы есть по Атланту?", "Статус ENX-152"):
            with self.subTest(phrase):
                seen = self.flat(self.ask(phrase, agent="logistika", login="ruslan"))
                self.assertNotIn("ЖК Атлант", seen)
                self.assertNotIn("Договор_Атлант", seen)
        self.assertIn("ENX-152", self.flat(self.ask("Статус ENX-152", agent="rukovoditel")))

    def test_documents(self):
        files = self.blocks(self.ask("Какие документы есть по Атланту?"), "files")[0]["rows"]
        self.assertEqual({f["name"] for f in files}, {"Договор_Атлант.pdf", "Спецификация_Атлант.pdf"})
        found = self.blocks(self.ask("Найди спецификацию по Атланту"), "found")[0]
        self.assertEqual(found["file"]["id"], "doc00002")
        self.assertIn("ещё не загружали", self.flat(self.ask("Найди доверенность по Атланту")))

    def test_documents_without_a_project_ask_which(self):
        self.store.add_doc("doc00003", "severn00", "t-yulia001", "contract", "Договор_Северный.pdf", 10, "yulia")
        answer = self.ask("Какие документы есть?")
        self.assertIn("По какому проекту", answer["blocks"][0]["text"])
        self.assertEqual(len(self.blocks(answer, "chips")[0]["items"]), 2)

    def test_project_chat_answers_about_that_project(self):
        cards = self.blocks(self.ask("Где груз?", scope="tumar000"), "project")
        self.assertEqual([c["name"] for c in cards], ["ЖК Тұмар"])
        self.assertEqual(cards[0]["facts"][0], ["Перевозчик", "ИП «Степь-Транс»"])

    def test_cargo_on_the_way_asks_the_logistician_once(self):
        self.ask("Где груз?")
        self.ask("Где груз?")
        asked = [e for e in self.bot.inbox("logistika", "ruslan") if e["kind"] == "where"]
        self.assertEqual(len(asked), 1)
        self.assertIn("ЖК Тұмар", asked[0]["text"])

    def test_history_keeps_the_conversation(self):
        self.ask("Привет")
        history = self.bot.history("manager", "danil")
        self.assertEqual(history[0]["query"], "Привет")
        self.assertEqual(self.bot.history("manager", "someone-else"), [])
        self.bot.clear("manager", "danil")
        self.assertEqual(self.bot.history("manager", "danil"), [])


class ErrandTests(BotCase):
    def test_question_and_answer_come_back(self):
        self.assertIn("Спросил Юлию", self.flat(self.ask("Спроси у Юлии, подписала ли она договор?")))
        question = self.bot.inbox("zakupka", "yulia")[0]
        self.assertEqual((question["kind"], question["from"], question["open"]), ("ask", "Данил", True))
        self.assertEqual(question["text"], "Подписала ли она договор?")
        with self.assertRaises(ValueError):
            self.bot.reply_errand("zakupka", question["id"], "  ")
        with self.assertRaises(LookupError):
            self.bot.reply_errand("logistika", question["id"], "не моё")
        self.bot.reply_errand("zakupka", question["id"], "Да, вчера")
        back = [e for e in self.bot.inbox("manager", "danil") if e["mine"]]
        self.assertEqual(back[0]["reply"], "Да, вчера")
        with self.assertRaises(ValueError):
            self.bot.reply_errand("zakupka", question["id"], "ещё раз")

    def test_task_appears_for_the_colleague_with_a_due_date(self):
        answer = self.ask("Поставь Мадине задачу проверить счёт до пятницы")
        card = self.blocks(answer, "taskcard")[0]
        self.assertEqual((card["to"], card["title"]), ("Мадина", "Проверить счёт"))
        self.assertTrue(card["due"])
        mine = self.ask("Что от меня нужно?", agent="finance", login="madina")
        self.assertIn("Проверить счёт", self.flat(mine))

    def test_create_task_opens_an_editable_card_for_several_people_or_self(self):
        card = self.blocks(self.ask("Создай задачу проверить счёт до пятницы"), "taskdraft")[0]
        self.assertEqual((card["text"], card["roles"]), ("Проверить счёт", ["manager"]))  # без имён — себе
        self.assertTrue(card["due"])
        many = self.blocks(self.ask("Создай задачу Мадине и Юлии позвонить на завод"), "taskdraft")[0]
        self.assertEqual((many["text"], sorted(many["roles"])), ("Позвонить на завод", ["madina", "yulia"]))
        both = self.blocks(self.ask("Создай задачу себе и Жене сверить договор"), "taskdraft")[0]
        self.assertEqual(sorted(both["roles"]), ["manager", "zhenya"])
        self.assertEqual(self.bot.inbox("manager", "danil"), [])  # пока не сохранили — никому ничего не ушло
        self.assertTrue(self.blocks(self.ask("Поставь Мадине задачу проверить счёт"), "taskcard"))  # одному — как раньше

    def test_saving_the_card_creates_one_task_per_person_with_the_file(self):
        saved = self.bot.create_tasks("manager", "danil", "проверить счёт", "2026-12-15", ["manager", "madina", "madina", "zzz"],
                                      "", ("act.pdf", "files/errands/act.pdf"))
        self.assertEqual(saved["count"], 2)
        mine = [e for e in self.bot.inbox("manager", "danil") if e["kind"] == "task"]
        self.assertEqual((mine[0]["text"], mine[0]["file"]), ("Проверить счёт", "act.pdf"))
        theirs = [e for e in self.bot.inbox("finance", "madina") if e["kind"] == "task"]
        self.assertEqual(len(theirs), 1)
        with self.assertRaises(ValueError):
            self.bot.create_tasks("manager", "danil", "  ", "", ["madina"])
        with self.assertRaises(ValueError):
            self.bot.create_tasks("manager", "danil", "текст", "", [])
        with self.assertRaises(LookupError):
            self.bot.errand_file("logistika", "someone", mine[0]["id"])

    def test_mention_writes_to_the_project_group(self):
        self.ask("Тегни Мадину, проверить счёт по Атланту")
        texts = [t for _, kind, t in self.store.events("atlant00") if kind == "group"]
        self.assertIn("@Мадина, проверить счёт", texts[0])

    def test_message_is_delivered(self):
        self.ask("Скажи Жене, что документы готовы")
        got = self.bot.inbox("rukovoditel", "zhenya")[0]
        self.assertEqual((got["kind"], got["text"]), ("tell", "Документы готовы."))

    def test_errand_creates_a_push_record_for_that_person_only(self):
        from push_events import EventSource
        from engine import PROCESS
        source = EventSource(self.store, PROCESS)
        self.ask("Скажи Жене, что документы готовы")
        event = source.pending()[-1]
        self.assertEqual(source.recipients(event), {"rukovoditel": "errand"})


class LetterTests(BotCase):
    def draft(self):
        return self.blocks(self.ask("Напиши заводу по Атланту, что ждём отгрузку"), "letter")[0]

    def test_nothing_is_sent_until_the_button(self):
        self.engine.mailer = Mock()
        letter = self.draft()
        self.engine.mailer.send.assert_not_called()
        self.assertEqual(letter["to"], "Завод Гладиум")
        self.assertIn("Ждём отгрузку.", letter["body"])
        self.bot.send_letter("danil", letter["id"], "zavod@example.kz", "")
        self.assertEqual(self.engine.mailer.send.call_args[0][0], "zavod@example.kz")
        with self.assertRaises(ValueError):
            self.bot.send_letter("danil", letter["id"], "zavod@example.kz", "")
        self.engine.mailer.send.assert_called_once()
        self.assertTrue(self.bot.history("manager", "danil")[-1]["widget"]["blocks"][0]["sent"])

    def test_bad_address_and_someone_elses_draft_are_refused(self):
        self.engine.mailer = Mock()
        letter = self.draft()
        with self.assertRaises(ValueError):
            self.bot.send_letter("danil", letter["id"], "не почта", "")
        with self.assertRaises(LookupError):
            self.bot.send_letter("yulia", letter["id"], "zavod@example.kz", "")
        self.engine.mailer.send.assert_not_called()

    def test_without_mail_it_says_so(self):
        with self.assertRaisesRegex(ValueError, "не подключена"):
            self.bot.send_letter("danil", self.draft()["id"], "zavod@example.kz", "")


if __name__ == "__main__":
    unittest.main()
