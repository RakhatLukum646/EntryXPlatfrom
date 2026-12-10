"""Сборный рейс: два заказа разных менеджеров в одной фуре."""
import json
import unittest
from pathlib import Path

import test_target_flow as flow
from appdata import card_of, me
from core_accounts import CoreAccounts
from engine import PROCESS, STEP_CATALOG, checks_of, options_of, step_of, upload_kinds
from tracker import all_tasks

A, B = "project1", "project2"


class TripTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.crm, self.engine, self.store = self.case.crm, self.case.engine, self.case.store
        self.trips = self.engine.trips
        self.files = Path(self.case.temp.name) / "files"
        base = {"stage": "PODGOTOVKA", "factory": "Гладиум", "ourCompany": "Entryx", "invoiceNumber": "1656",
                "productionDue": "2000-01-01", "borderDate": "", "readyDate": ""}
        self.crm.update("opportunities", A, {**base, "name": "ЖК Атлант · ENX-1", "doorsCount": "90",
                                             "objectAddress": "Астана, 1"})
        self.crm.data["opportunities"][B] = {**base, "id": B, "name": "ЖК Бриз · ENX-2", "doorsCount": "30",
                                             "objectAddress": "Астана, 2"}

    # --- помощники -----------------------------------------------------------
    def deal(self, deal_id):
        return self.crm.get("opportunities", deal_id)

    def rows(self, deal_id, screen=None):
        return [r for r in self.case.open_rows()
                if r[1] == deal_id and (screen is None or step_of(r).get("id") == screen)]

    def row(self, deal_id, screen):
        found = self.rows(deal_id, screen)
        self.assertTrue(found, f"{screen} не открыт у {deal_id}: {self.screens(deal_id)}")
        return found[0]

    def screens(self, deal_id):
        return sorted(step_of(r).get("id") or step_of(r).get("branch") for r in self.rows(deal_id))

    def start(self, deal_id, screen, stage, wave):
        """Поставить сделку сразу на нужный шаг."""
        self.crm.update("opportunities", deal_id, {"stage": stage})
        self.store.set_deal(deal_id, stage, wave)
        self.store.log(deal_id, "stage", "тест")
        self.engine.create_tasks(self.deal(deal_id), {"key": stage, "label": stage}, wave, [STEP_CATALOG[screen]])
        return self.row(deal_id, screen)

    def press(self, row, label, **kw):
        step = step_of(row)
        idx = next(i for i, o in enumerate(options_of(step)) if o["label"] == label)
        kw.setdefault("checks", checks_of(step, self.deal(row[1])))
        res = self.engine.answer(row[0], idx, files_dir=self.files, **kw)
        if not res.get("kept"):
            self.engine.on_task_done(row[0])
        return res

    def both_at_truck_search(self):
        self.start(A, "3/2", "PODGOTOVKA", 2)
        self.trips.join(A, B)
        self.start(B, "3/2", "PODGOTOVKA", 2)

    def truck(self, row, **extra):
        return self.press(row, "Машина найдена", fields={
            "carrierName": "Добавить ТОО", "newCarrierName": "ТОО Тест-Транс", "newCarrierBin": "123456789012",
            "transportCost": "800000", **extra})

    def visible(self, agent):
        return [(t["deal_id"], t["title"]) for t in me(self.case.views, agent)["tasks"]]

    # --- объединить и разъединить ---------------------------------------------
    def test_only_orders_from_the_same_factory_can_be_joined(self):
        self.crm.update("opportunities", B, {"factory": "СТР"})
        self.assertEqual(self.trips.candidates(self.deal(A)), [])
        with self.assertRaisesRegex(ValueError, "тот же завод"):
            self.trips.join(A, B)
        self.crm.update("opportunities", B, {"factory": "Гладиум"})
        self.assertEqual([c["id"] for c in self.trips.candidates(self.deal(A))], [B])
        self.assertIn("первым разгружаем «ЖК Бриз»", self.trips.join(A, B, B))
        self.assertIn("ЖК Бриз", self.deal(A)["tripInfo"])
        self.assertIn("ЖК Атлант", self.deal(B)["tripInfo"])
        with self.assertRaisesRegex(ValueError, "уже в сборном рейсе"):
            self.trips.join(A, B)

    def test_split_is_allowed_only_before_the_truck_is_found(self):
        self.both_at_truck_search()
        self.trips.split(A)
        self.assertIsNone(self.trips.of(B))
        self.assertEqual(len(self.visible("logistika")), 2)
        self.trips.join(A, B)
        self.truck(self.row(A, "3/2"))
        with self.assertRaisesRegex(ValueError, "разъединить рейс нельзя"):
            self.trips.split(A)

    # --- общие шаги ------------------------------------------------------------
    def test_shared_step_is_shown_once_and_done_for_both_orders(self):
        self.both_at_truck_search()
        self.assertEqual([d for d, _ in self.visible("logistika")], [A])
        self.assertEqual([t["deal_id"] for t in all_tasks(self.crm, self.engine)["tasks"]], [A])
        self.truck(self.row(A, "3/2"))
        self.assertEqual(self.screens(A), ["3/5"])
        self.assertEqual(self.screens(B), ["3/5"])
        for deal_id in (A, B):
            self.assertEqual(self.deal(deal_id)["carrierName"], "ТОО Тест-Транс")
        # 800 000 делится по дверям: 90 и 30.
        self.assertEqual((self.deal(A)["transportCost"], self.deal(B)["transportCost"]), ("600000", "200000"))

    def test_logist_can_set_the_share_by_hand(self):
        self.both_at_truck_search()
        with self.assertRaisesRegex(ValueError, "Доля заказа"):
            self.truck(self.row(A, "3/2"), tripShare="900000")
        self.truck(self.row(A, "3/2"), tripShare="500000")
        self.assertEqual((self.deal(A)["transportCost"], self.deal(B)["transportCost"]), ("500000", "300000"))

    def test_card_shows_the_whole_truck(self):
        self.both_at_truck_search()
        self.truck(self.row(A, "3/2"))
        row = self.row(A, "3/5")
        card = card_of(self.case.views, step_of(row), self.deal(A), row)
        info = {i["label"]: i["value"] for i in card["info"]}
        self.assertEqual(info["Сборный рейс"], "«ЖК Атлант» и «ЖК Бриз»")
        self.assertEqual(info["Стоимость перевозки"], "800 000")
        self.assertIn("ЖК Атлант + ЖК Бриз", card["ask"])

    def test_files_of_a_shared_step_are_copied_to_the_second_order(self):
        self.both_at_truck_search()
        self.truck(self.row(A, "3/2"))
        self.press(self.row(A, "3/5"), "Подтвердить",
                   fields={"driverName": "Иванов", "truckNumber": "718 KZA 01", "driverPhone": "+7 700"},
                   files=[("passport.pdf", b"%PDF-1", "truck_passport"), ("license.pdf", b"%PDF-2", "driver_license")])
        for deal_id in (A, B):
            self.assertEqual(self.deal(deal_id)["truckNumber"], "718 KZA 01")
            self.assertTrue(self.store.docs(deal_id, "truck_passport"))
            self.assertTrue(self.store.docs(deal_id, "driver_license"))
            self.assertEqual(self.screens(deal_id), ["4/1"])
        self.assertEqual([a["label"] for a in self.store.answers(B, ["ruslan"])], ["Машина найдена", "Подтвердить"])

    def test_shared_step_waits_for_the_second_order(self):
        self.start(A, "3/2", "PODGOTOVKA", 2)
        self.crm.update("opportunities", B, {"stage": "IZGOTOVLENIE"})
        self.trips.join(A, B)
        with self.assertRaisesRegex(ValueError, "«ЖК Бриз» до него ещё не дошёл"):
            self.truck(self.row(A, "3/2"))
        self.start(B, "3/2", "PODGOTOVKA", 2)
        self.truck(self.row(A, "3/2"))
        self.assertEqual(self.screens(B), ["3/5"])

    def test_task_closed_in_crm_closes_the_twin_too(self):
        self.both_at_truck_search()
        row = self.row(A, "3/2")
        self.crm.update("tasks", row[0], {"status": "DONE"})
        self.engine.on_task_done(row[0])
        self.assertEqual(self.screens(B), ["3/5"])
        self.assertEqual([t for t in self.crm.open_tasks() if "3 · Найти машину" in t["title"]], [])

    def test_border_step_asks_a_delivery_date_for_each_object(self):
        self.start(A, "8/1", "V_PUTI", 0)
        self.crm.update("opportunities", A, {"productionDue": "2030-01-01"})
        self.crm.update("opportunities", B, {"productionDue": "2030-01-01", "stage": "V_PUTI"})
        with self.store.lock:
            self.store.db.execute("insert into trip values (?,?,?,?,?)", (A, B, A, "", ""))
        self.start(B, "8/1", "V_PUTI", 0)
        dates = {"borderDate": "2030-01-03", "readyDate": "2030-01-05"}
        with self.assertRaisesRegex(ValueError, "на объекте «ЖК Бриз»"):
            self.press(self.row(A, "8/1"), "Записать дату", fields=dates)
        with self.assertRaisesRegex(ValueError, "разгружаем первым"):
            self.press(self.row(A, "8/1"), "Записать дату", fields={**dates, "tripReady": "2030-01-04"})
        self.press(self.row(A, "8/1"), "Записать дату", fields={**dates, "tripReady": "2030-01-06"})
        self.assertEqual((self.deal(A)["readyDate"], self.deal(B)["readyDate"]), ("2030-01-05", "2030-01-06"))
        self.assertEqual(self.deal(B)["borderDate"], "2030-01-03")

    def test_truck_leaves_only_when_both_orders_are_ready(self):
        for deal_id in (A, B):
            self.crm.update("opportunities", deal_id, {"stage": "POGRUZKA"})
            self.store.set_deal(deal_id, "POGRUZKA", 3)
        with self.store.lock:
            self.store.db.execute("insert into trip values (?,?,?,?,?)", (A, B, A, "", ""))
        self.crm.update("opportunities", A, {"sntIssued": True})
        self.engine.try_advance(self.deal(A), "POGRUZKA")
        self.assertEqual(self.deal(A)["stage"], "POGRUZKA")
        self.assertIn("ждём «ЖК Бриз»", self.store.deal(A)[2])
        self.crm.update("opportunities", B, {"sntIssued": True})
        self.engine.try_advance(self.deal(B), "POGRUZKA")
        self.assertEqual((self.deal(A)["stage"], self.deal(B)["stage"]), ("V_PUTI", "V_PUTI"))

    # --- у каждого заказа своё -------------------------------------------------
    def test_order_steps_stay_independent_with_their_own_manager(self):
        accounts = CoreAccounts(Path(self.case.temp.name) / "accounts.db")
        for login, name in (("manager1@entryx.kz", "Данил"), ("manager4@entryx.kz", "Максим")):
            accounts.save(login, name, ["manager"], "test", active=True, password="one-time-password")
        self.engine.accounts = accounts
        self.crm.update("opportunities", A, {"managerLogin": "manager1@entryx.kz"})
        self.crm.update("opportunities", B, {"managerLogin": "manager4@entryx.kz"})
        with self.store.lock:
            self.store.db.execute("insert into trip values (?,?,?,?,?)", (A, B, A, "", ""))
        first = self.start(A, "9/1", "GRANICA", 0)
        second = self.start(B, "9/1", "GRANICA", 0)
        for row, name in ((first, "Данил"), (second, "Максим")):
            self.assertEqual(accounts.assignment(row[0])["name"], name)
            body = self.crm.get("tasks", row[0])["bodyV2"]["markdown"]
            self.assertIn(f"{name}, создай заказ в 1С", body)
            self.assertIn(f"{name}, создай", card_of(self.case.views, step_of(row), self.deal(row[1]), row)["ask"])
        self.press(first, "Проведено", fields={"order1c": "A-1"})
        self.assertEqual(self.screens(B), ["9/1"])
        self.assertFalse(self.deal(B).get("order1c"))

    # --- развилка Жени ---------------------------------------------------------
    def money_problem(self):
        self.start(A, "2.2/1", "PODGOTOVKA", 0)
        self.start(B, "2.2/1", "PODGOTOVKA", 0)
        self.trips.join(A, B)
        self.press(self.row(B, "2.2/1"), "Денег нет", reason="не платят")
        row = next(r for r in self.rows(B) if step_of(r).get("branch") == "money_decide")
        self.assertEqual([o["label"] for o in options_of(step_of(row))],
                         ["Везём оба", "Этот ждёт, второй едет один", "Оба ждут"])
        return row

    def test_zhenya_ships_both(self):
        self.press(self.money_problem(), "Везём оба")
        self.assertTrue(self.deal(B)["moneyReady"])
        self.assertIsNotNone(self.trips.of(A))

    def test_zhenya_sends_the_second_order_alone(self):
        self.press(self.money_problem(), "Этот ждёт, второй едет один", reason="ждём оплату")
        self.assertEqual(self.deal(B)["stage"], "OTLOZHENA")
        self.assertEqual(self.deal(A)["stage"], "PODGOTOVKA")
        self.assertIsNone(self.trips.of(A))
        self.assertEqual(self.screens(A), ["2.2/1"])

    def test_zhenya_holds_both(self):
        self.press(self.money_problem(), "Оба ждут", reason="ждём оплату")
        self.assertEqual((self.deal(A)["stage"], self.deal(B)["stage"]), ("OTLOZHENA", "OTLOZHENA"))
        self.assertEqual(self.screens(A), [])
        self.assertIsNotNone(self.trips.of(A))

    def test_cancelled_partner_does_not_block_the_other_order(self):
        self.start(A, "3/2", "PODGOTOVKA", 2)
        self.crm.update("opportunities", B, {"stage": "IZGOTOVLENIE"})
        self.trips.join(A, B)
        self.crm.update("opportunities", B, {"stage": "OTMENENA"})
        self.press(self.row(A, "3/2"), "Машина найдена", fields={
            "carrierName": "Добавить ТОО", "newCarrierName": "ТОО Тест-Транс", "newCarrierBin": "123456789012",
            "transportCost": "800000"})
        self.assertEqual(self.deal(A)["transportCost"], "800000")


class TripEndToEndTests(unittest.TestCase):
    """Два заказа от поиска машины до оплаты: общие шаги отвечаются один раз, остальные — у каждого свои."""

    def test_two_orders_reach_payment(self):
        from test_end_to_end_handoffs import run_scenario
        done = run_scenario(trip=True)
        shared = set(PROCESS["trip_steps"])
        first, second = done["answered"][A], done["answered"][B]
        self.assertEqual(done["stages"], {A: "OPLACHENO", B: "OPLACHENO"})
        self.assertEqual(shared - set(first), set(), "общие шаги отвечаются в первом заказе")
        self.assertEqual(shared & set(second), set(), "во втором заказе общие шаги не повторяют")
        for screen in ("2.2/1", "5/10", "7/3", "6.1/1", "9/1", "9/2"):
            self.assertIn(screen, first)
            self.assertIn(screen, second)


if __name__ == "__main__":
    unittest.main()
