"""Шаг 10: подготовка к разгрузке — обязательные пункты, дата готовности участка, сводка перед приёмкой."""
import unittest
from datetime import datetime, timedelta

import test_target_flow as flow
from engine import BUSINESS_TZ, checks_of, options_of, step_of


class UnloadPreparationTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        today = datetime.now(BUSINESS_TZ).date()
        self.ready = (today + timedelta(days=5)).isoformat()
        self.later = (today + timedelta(days=9)).isoformat()
        self.update(readyDate=self.ready, borderDate=today.isoformat(), productionDue=today.isoformat(),
                    doorsCount="150", driverName="Иванов Иван", driverPhone="+7 701 111 22 33")

    def update(self, **values):
        self.case.crm.update("opportunities", "project1", values)

    def deal(self):
        return self.case.crm.get("opportunities", "project1")

    def start(self, screen):
        return self.case.start(screen, stage="GRANICA" if screen in ("10/8", "10/10", "10/12") else "V_PUTI")

    def card(self, row):
        return flow.card_of(self.case.views, step_of(row), self.deal(), row)

    def info(self, row):
        return {i["label"]: i["value"] for i in self.card(row)["info"]}

    def press(self, row, label, **kwargs):
        idx = [o["label"] for o in options_of(step_of(row))].index(label)
        out = self.case.engine.answer(row[0], idx, **kwargs)
        if not out.get("kept"):
            self.case.engine.on_task_done(row[0])
        return out

    def test_checklist_is_required_and_message_has_date_and_volume(self):
        row = self.start("10/1")
        card = self.card(row)
        self.assertIn("150", card["message"])
        self.assertNotIn("дату уточним", card["message"])
        self.assertIn("время сообщим накануне", card["message"])
        self.assertEqual(self.info(row)["Дверей"], "150")
        with self.assertRaisesRegex(ValueError, "Отметьте все пункты") as error:
            self.press(row, "Отправлено", checks=["Поддоны"])
        self.assertNotIn("другую кнопку", str(error.exception))
        self.press(row, "Отправлено", checks=checks_of(step_of(row), self.deal()))
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "DONE")

    def test_driver_question_waits_for_site_and_loaders_and_not_ready_notifies_owners(self):
        site=self.start('10/2');arrival=self.start('10/8')
        self.update(readyDate=datetime.now(BUSINESS_TZ).date().isoformat())
        self.assertFalse(self.case.engine.available(step_of(arrival),self.deal()))
        with self.assertRaisesRegex(ValueError,'готовность участка'):
            self.press(arrival,'Записать время',fields={'arrivalTime':'09:00'})
        self.press(site,'Не готово',reason='Закрыт проезд',fields={'siteReadyDate':self.later})
        branches=[step_of(r).get('branch') for r in self.case.open_rows()]
        self.assertIn('site_customer',branches);self.assertIn('site_transport',branches)
        self.press(site,'Всё готово')
        self.assertFalse(self.case.engine.available(step_of(arrival),self.deal()))
        loaders=next(r for r in self.case.open_rows() if step_of(r).get('id')=='10/6')
        self.press(loaders,'Подтвердили',fields={'loadersCost':'150000'})
        self.assertTrue(self.case.engine.available(step_of(arrival),self.deal()))
        self.assertFalse(any(step_of(r).get('branch') in {'site_customer','site_transport'} for r in self.case.open_rows()))

    def test_not_ready_site_passes_the_date_to_the_manager_who_moves_delivery(self):
        arrival = self.start("10/8")
        site = self.start("10/2")
        self.press(site, "Не готово", reason="Проезд перекопан", fields={"siteReadyDate": self.later})
        problem = next(r for r in self.case.open_rows() if step_of(r).get("branch") == "site_decide")
        body = self.case.crm.get("tasks", problem[0])["bodyV2"]["markdown"]
        self.assertIn("Проезд перекопан", body)
        self.assertIn("Участок будет готов", body)
        self.assertEqual(self.deal()["readyDate"], self.ready)  # дату меняет только решение руководителя
        before = self.case.store.db.execute("select due from task where id=?", (arrival[0],)).fetchone()[0]
        self.press(problem, "Перенести разгрузку")
        self.assertEqual(self.deal()["readyDate"], self.later)
        after = self.case.store.db.execute("select due from task where id=?", (arrival[0],)).fetchone()[0]
        self.assertGreater(after[:10], before[:10])

    def test_site_date_in_the_past_is_rejected_and_empty_date_keeps_delivery(self):
        site = self.start("10/2")
        with self.assertRaisesRegex(ValueError, "уже прошла"):
            self.press(site, "Не готово", reason="Нет места", fields={"siteReadyDate": "2000-01-01"})
        self.press(site, "Не готово", reason="Нет места")
        problem = next(r for r in self.case.open_rows() if step_of(r).get("branch") == "site_decide")
        self.press(problem, "Перенести разгрузку")
        self.assertEqual(self.deal()["readyDate"], self.ready)

    def test_reception_is_blocked_until_the_site_is_ready_and_shows_a_summary(self):
        site, loaders = self.start("10/2"), self.start("10/6")
        self.press(site, "Не готово", reason="Нет места")
        self.press(loaders, "Подтвердили", fields={"loadersCost": "150000"})
        self.update(arrivalTime="09:00")
        reception = self.start("10/10")
        summary = self.info(reception)
        self.assertEqual(summary["Участок"], "не готов")
        self.assertIn("подтвердили", summary["Грузчики"])
        self.assertEqual(summary["Водитель"], "Иванов Иван")
        self.assertEqual(summary["Телефон водителя"], "+7 701 111 22 33")
        self.assertEqual(summary["Время прибытия"], "09:00")
        self.assertEqual(self.card(reception)["checks"], [])
        with self.assertRaisesRegex(ValueError, "Участок не готов"):
            self.press(reception, "Отправил водителю ссылку")
        self.press(site, "Всё готово")
        self.assertEqual(self.info(reception)["Участок"], "готов")
        self.press(reception, "Отправил водителю ссылку")
        self.assertEqual(self.case.crm.get("tasks", reception[0])["status"], "DONE")

    def test_problem_on_unload_day_goes_to_the_manager_and_keeps_the_task(self):
        self.update(readyDate=datetime.now(BUSINESS_TZ).date().isoformat())  # карточка открыта только в день разгрузки
        row = self.start("10/12")
        out = self.press(row, "Есть проблема", reason="Кран не приехал")
        self.assertTrue(out["kept"])
        self.assertTrue(any(step_of(r).get("branch") == "site_decide" for r in self.case.open_rows()))
        self.assertEqual(self.case.crm.get("tasks", row[0])["status"], "TODO")

    def test_loaders_card_shows_unload_data_and_previous_price(self):
        self.case.crm.data["opportunities"]["old"] = {"id": "old", "name": "ЖК Старый", "loadersCost": "140000",
                                                      "doorsCount": "120"}
        info = self.info(self.start("10/6"))
        self.assertEqual(info["Дверей"], "150")
        self.assertIn("120 дверей", info["Платили на другой сделке"])
        self.assertIn("ЖК Старый", info["Платили на другой сделке"])

    def test_chat_buttons_work_and_explain_a_refusal(self):
        site = self.start("10/2")
        reply = self.case.views.apply("priemka", site, 1, reason="Нет места")
        self.assertIn("Записал", reply)
        reception = self.start("10/10")
        self.assertIn("Участок не готов", self.case.views.apply("priemka", reception, 0))
        problem = next(r for r in self.case.open_rows() if step_of(r).get("branch") == "site_decide")
        self.update(siteReadyDate=self.later)
        self.assertIn("Готово", self.case.views.apply("rukovoditel", problem, 0))
        self.assertEqual(self.deal()["readyDate"], self.later)

    def test_old_site_date_is_not_offered_again(self):
        self.update(siteReadyDate="2000-01-01")
        site = self.start("10/2")
        self.assertEqual(self.card(site)["fields"][0]["value"], "")
        self.press(site, "Не готово", reason="Нет места")

    def test_driver_phone_is_on_the_arrival_card(self):
        self.assertEqual(self.info(self.start("10/8"))["Телефон водителя"], "+7 701 111 22 33")


if __name__ == "__main__":
    unittest.main()
