"""Фуры: несколько заказов в одной машине и большой заказ на нескольких. Пример и критерии — из ТЗ от 10.12.2026."""
import unittest

import test_target_flow as flow
from appdata import card_of, me
from engine import PROCESS, STEP_CATALOG, options_of, step_of
from test_end_to_end_handoffs import run_scenario
from tracker import all_tasks

ELIT, NUR, SARY = "project1", "nur", "sary"


class TruckCase(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.crm, self.engine, self.store = self.case.crm, self.case.engine, self.case.store
        self.trucks = self.engine.trucks
        base = {"stage": "PODGOTOVKA", "factory": "Гладиум", "ourCompany": "Entryx", "productionDue": "2000-01-01",
                "borderDate": "", "readyDate": "", "moneyReady": True}
        self.crm.update("opportunities", ELIT, {**base, "name": "ЖК Элит 600 · 1", "doorsCount": "120",
                                                "invoiceNumber": "1234", "objectAddress": "Астана, 1"})
        for deal_id, name, doors, invoice in ((NUR, "ЖК Нур-Тау · 2", "40", "1235"), (SARY, "ЖК Сарыарка · 3", "30", "1236")):
            self.crm.data["opportunities"][deal_id] = {**base, "id": deal_id, "name": name, "doorsCount": doors,
                                                       "invoiceNumber": invoice, "objectAddress": "Астана, " + doors}
            self.store.set_deal(deal_id, "PODGOTOVKA", 1)
            self.store.log(deal_id, "stage", "тест")

    # --- помощники ---------------------------------------------------------------
    def deal(self, deal_id):
        return self.crm.get("opportunities", deal_id)

    def rows(self, screen=None, deal_id=None, truck=None, visible=True):
        return [r for r in self.case.open_rows()
                if (screen is None or step_of(r).get("id") == screen)
                and (deal_id is None or r[1] == deal_id)
                and (truck is None or step_of(r).get("truck") == truck)
                and not (visible and self.trucks.hidden(r))]

    def row(self, screen, **kw):
        found = self.rows(screen, **kw)
        self.assertTrue(found, f"{screen} не открыт: {[(r[1], step_of(r).get('id')) for r in self.case.open_rows()]}")
        return found[0]

    def press(self, row, label=None, **overrides):
        step = step_of(row)
        idx = next(i for i, o in enumerate(options_of(step)) if o["label"] == label) if label else 0
        if step.get("id") == "8/1":
            for item in self.trucks.cargo(step["truck"]):
                overrides.setdefault("ready:" + item["deal_id"], overrides.get("readyDate", "2000-01-01"))
        if options_of(step)[idx].get("reason"):
            self.engine.answer(row[0], idx, reason="тест", fields=overrides)
            self.engine.on_task_done(row[0])
            return
        self.case.answer(row, idx, overrides)

    def request(self, count):
        """Юля подаёт заявку на логистику по заказу «Элит 600»."""
        self.store.set_deal(ELIT, "PODGOTOVKA", 1)
        self.store.log(ELIT, "stage", "тест")
        self.engine.create_tasks(self.deal(ELIT), {"key": "PODGOTOVKA", "label": "Подготовка"}, 1, [STEP_CATALOG["3/1"]])
        self.press(self.row("3/1"), trucksPlanned=str(count), invoiceNumber="1234", objectAddress="Астана, 1")
        return self.trucks.of_deal(ELIT)

    def example(self):
        """Пример из ТЗ: фура 1 — Нур-Тау 40 + Элит 60, фура 2 — Сарыарка 30 + Элит 60."""
        first, second = self.request(2)
        self.trucks.put(first, NUR, 40)
        self.trucks.put(first, ELIT, 60)
        self.trucks.put(second, SARY, 30)
        self.trucks.put(second, ELIT, 60)
        return first, second

    def composed(self):
        first, second = self.example()
        for truck in (first, second):
            self.press(self.row("3/6", truck=truck))
        return first, second

    def find_machine(self, truck, cost):
        self.press(self.row("3/2", truck=truck), transportCost=str(cost))

    def drive(self, skip=lambda row: False, stop=lambda: False):
        """Отвечать на все видимые задачи, пока есть что делать."""
        for _ in range(400):
            if stop():
                return
            for deal_id in (ELIT, NUR, SARY):
                self.engine.on_deal(self.deal(deal_id))
            rows = [r for r in self.rows() if not skip(r)
                    and not self.engine.pending_before(step_of(r), self.deal(r[1]))
                    and self.engine.available(step_of(r), self.deal(r[1]))]
            if not rows:
                return
            self.press(rows[0])
        self.fail("процесс зациклился")


class RequestAndCompositionTests(TruckCase):
    def test_request_for_n_trucks_creates_exactly_n_composition_tasks(self):
        trucks = self.request(3)
        self.assertEqual(len(trucks), 3)
        self.assertEqual(len(self.rows("3/6", visible=False)), 3)
        self.assertEqual(len(self.rows("3/2", visible=False)), 3)
        self.assertEqual({r[4] for r in self.rows("3/6")}, {"yulia"})
        self.assertEqual([s["status"] for s in self.trucks.summary(ELIT)], ["Ищем машину"] * 3)

    def test_one_truck_is_filled_by_itself(self):
        self.crm.update("opportunities", ELIT, {"doorsCount": "80"})
        truck, = self.request(1)
        self.assertEqual([(c["deal_id"], c["doors"]) for c in self.trucks.cargo(truck)], [(ELIT, 80)])
        self.press(self.row("3/6"))
        self.assertTrue(self.trucks.get(truck)["composed"])

    def test_composition_limits(self):
        truck, second = self.request(2)
        self.crm.data["opportunities"]["other"] = {"id": "other", "name": "Чужой завод", "stage": "PODGOTOVKA",
                                                   "factory": "СТР", "doorsCount": "10"}
        self.assertEqual({c["id"] for c in self.trucks.candidates(truck)}, {ELIT, NUR, SARY})
        with self.assertRaisesRegex(ValueError, "тот же завод"):
            self.trucks.put(truck, "other", 5)
        self.trucks.put(truck, NUR, 40)
        with self.assertRaisesRegex(ValueError, "свободно 60"):
            self.trucks.put(truck, ELIT, 61)
        with self.assertRaisesRegex(ValueError, "не разложено только 30"):
            self.trucks.put(truck, SARY, 31)
        self.trucks.put(truck, ELIT, 60)
        self.assertEqual(next(c["left"] for c in self.trucks.candidates(second) if c["id"] == ELIT), 60)
        card = card_of(self.case.views, step_of(self.row("3/6", truck=truck)), self.deal(ELIT), self.row("3/6", truck=truck))
        self.assertEqual((card["truck"]["used"], card["truck"]["capacity"]), (100, 100))
        self.assertIn("ЖК Элит 600: ещё 60", card["truck"]["rest"])
        self.trucks.set_capacity(truck, 120)
        self.trucks.put(truck, SARY, 20)

    def test_ruslan_is_told_when_the_number_of_trucks_changes(self):
        truck, = self.request(1)
        self.trucks.add_truck(truck)
        self.assertEqual(len(self.trucks.of_deal(ELIT)), 2)
        self.assertEqual(len(self.rows("3/6", visible=False)), 2)
        self.assertEqual(len(self.rows("3/2", visible=False)), 2)
        self.assertTrue(any("изменилось число фур" in text for _, _, text in self.store.events(ELIT)))
        self.trucks.drop_truck(self.trucks.of_deal(ELIT)[1])
        self.assertEqual(len(self.rows("3/2", visible=False)), 1)

    def test_factory_gets_the_loading_order_reversed(self):
        first, _ = self.composed()
        letter = self.trucks.letter(first)
        self.assertLess(letter.index("В голову: ЖК Элит 600, 60"), letter.index("Затем: ЖК Нур-Тау, 40"))
        self.assertIn("В хвост: фурнитура", letter)
        self.assertIn("счёт №1235", letter)
        self.trucks.move_up(first, ELIT)
        self.assertIn("В голову: ЖК Нур-Тау", self.trucks.letter(first))


class TruckStepsTests(TruckCase):
    def test_truck_step_is_done_once_for_all_orders(self):
        first, second = self.composed()
        self.assertEqual(len(self.rows("3/2", truck=first)), 1)
        self.assertEqual(len(self.rows("3/2", truck=first, visible=False)), 2)
        tracker = [t for t in all_tasks(self.crm, self.engine)["tasks"] if "машину" in t["title"]]
        self.assertEqual(len(tracker), 2, "в трекере по задаче на фуру, а не на заказ")
        self.find_machine(first, 1200000)
        self.assertEqual(self.rows("3/2", truck=first, visible=False), [])
        self.assertEqual({r[1] for r in self.rows("3/5", truck=first, visible=False)}, {NUR, ELIT})
        self.assertEqual(self.deal(NUR)["carrierName"], "ТОО Тест")

    def test_cost_is_split_by_doors(self):
        first, second = self.composed()
        self.find_machine(first, 1200000)
        self.assertEqual(self.trucks.shares(first), {NUR: 480000, ELIT: 720000})
        self.assertEqual(self.deal(NUR)["transportCost"], "480000")
        self.assertEqual(self.deal(ELIT)["transportCost"], "720000")
        self.find_machine(second, 900000)
        self.assertEqual(self.deal(ELIT)["transportCost"], "1320000")  # 720 000 за первую и 600 000 за вторую
        self.assertEqual(self.deal(SARY)["transportCost"], "300000")

    def test_machine_may_be_found_before_the_composition_is_ready(self):
        first, second = self.example()
        self.find_machine(first, 1200000)
        self.press(self.row("3/5", truck=first), truckNumber="421 AKL 02", driverName="Нурлан А.")
        self.assertEqual(self.rows("4/1"), [], "договор ждёт состав")
        self.press(self.row("3/6", truck=first))
        self.assertEqual({r[1] for r in self.rows("4/1", truck=first, visible=False)}, {NUR, ELIT})
        self.assertEqual(self.deal(NUR)["truckNumber"], "421 AKL 02")
        self.assertEqual(self.deal(NUR)["transportCost"], "480000")

    def test_carrier_papers_list_all_invoices_and_the_manager_sees_his_truck(self):
        first, second = self.composed()
        self.find_machine(first, 1200000)
        self.press(self.row("3/5", truck=first), truckNumber="421 AKL 02", driverName="Нурлан А.")
        row = self.row("4/1", truck=first)
        shown = self.trucks.view(self.deal(row[1]), step_of(row))
        self.assertEqual(shown["invoiceNumber"], "1235, 1234")
        self.assertEqual(shown["name"], "ЖК Нур-Тау + ЖК Элит 600")
        self.assertEqual(shown["cargoDescription"], "40 дверей (ЖК Нур-Тау) + 60 дверей (ЖК Элит 600)")
        mine = self.trucks.summary(NUR)
        self.assertEqual([(s["no"], s["doors"], s["number"], s["with"], s["cost"]) for s in mine],
                         [(1, 40, "421 AKL 02", ["ЖК Элит 600"], "480000")])
        self.assertEqual(len(self.trucks.summary(ELIT)), 2)
        project = next(p for p in me(self.case.views, "rukovoditel")["projects"] if p["id"] == NUR)
        self.assertEqual(project["trucks"], mine)

    def test_order_on_two_trucks_stays_at_loading_until_the_second_is_loaded(self):
        first, second = self.composed()

        def second_not_loaded(row):
            step = step_of(row)
            return step.get("truck") == second and step.get("id") == "5/8"

        self.drive(skip=lambda r: second_not_loaded(r) or step_of(r).get("id") == "8/1")
        self.assertEqual(self.deal(ELIT)["stage"], "POGRUZKA")
        self.assertEqual(self.deal(SARY)["stage"], "POGRUZKA")
        self.assertEqual(self.deal(NUR)["stage"], "V_PUTI")
        self.assertEqual([s["status"] for s in self.trucks.summary(ELIT)], ["В пути", "Погрузка"])
        self.assertTrue(self.store.step_state(ELIT, "6.1/1")[0] is not None, "счёт — с выездом первой фуры")
        # Первая фура идёт дальше, пока вторая стоит на заводе.
        self.drive(skip=second_not_loaded)
        self.assertEqual([s["status"] for s in self.trucks.summary(ELIT)], ["Разгружен", "Погрузка"])
        self.assertEqual(self.deal(ELIT)["stage"], "POGRUZKA")
        self.assertEqual(self.deal(NUR)["stage"], "OPLACHENO")
        self.assertIsNone(self.store.step_state(ELIT, "12/1")[0], "подпись — после последней фуры")
        self.drive()
        self.assertEqual({self.deal(d)["stage"] for d in (ELIT, NUR, SARY)}, {"OPLACHENO"})
        self.assertEqual(self.case.open_rows(), [])

    def test_order_without_money_is_taken_out_and_the_truck_goes_on(self):
        first, second = self.composed()
        self.engine.create_tasks(self.deal(NUR), {"key": "PODGOTOVKA", "label": "Подготовка"}, 0, [STEP_CATALOG["2.2/1"]])
        self.press(self.row("2.2/1", deal_id=NUR), "Денег нет")
        decide = next(r for r in self.rows(deal_id=NUR) if step_of(r).get("branch") == "money_decide")
        self.assertEqual([o["label"] for o in options_of(step_of(decide))], ["Везём всё равно", "Убрать заказ из фуры"])
        self.find_machine(first, 1200000)
        with self.assertRaisesRegex(ValueError, "причину"):
            self.press(decide, "Убрать заказ из фуры")
        self.assertEqual(self.deal(NUR)["stage"], "PODGOTOVKA")
        self.press(decide, "Убрать заказ из фуры", lossReason="У объекта нет денег",
                   returnDate="2099-01-01", returnOwner="manager")
        self.assertEqual(self.deal(NUR)["stage"], "OTLOZHENA")
        self.assertEqual([c["deal_id"] for c in self.trucks.cargo(first)], [ELIT])
        self.assertEqual(self.deal(ELIT)["transportCost"], "1200000")
        self.assertEqual({r[1] for r in self.rows("3/5", truck=first, visible=False)}, {ELIT})


class FullRunTests(unittest.TestCase):
    """Два прогона из ТЗ от заявки до «Оплачено»."""

    def check(self, result, trucks_of_big_order):
        shared = set(PROCESS["truck"]["shared"])
        self.assertEqual(set(result["stages"].values()), {"OPLACHENO"})
        done = [(screen, truck) for _, screen, truck in result["history"] if screen in shared]
        self.assertEqual(len(done), len(set(done)), "шаг фуры выполняется один раз на фуру")
        self.assertEqual(len({truck for _, truck in done}), trucks_of_big_order)
        for screen in ("7/3", "6.1/1", "9/1", "12/1", "13/1"):
            for deal_id, answered in result["answered"].items():
                self.assertIn(screen, answered, f"{screen} у каждого заказа свой")
        for answered in result["answered"].values():
            for screen in ("6.1/1", "9/1", "12/1", "13/1"):
                self.assertEqual(answered.count(screen), 1, f"{screen} — один раз на заказ")

    def test_two_orders_in_one_truck(self):
        self.check(run_scenario(trucks="shared"), 1)

    def test_two_orders_and_one_of_them_on_two_trucks(self):
        result = run_scenario(trucks="split")
        self.check(result, 2)
        big = result["answered"]["project1"]
        self.assertEqual(big.count("11/4"), 2, "разгрузка по каждой фуре")
        self.assertEqual(big.count("7/3"), 2, "СНТ по каждой фуре")
        self.assertGreater(big.index("12/1"), len(big) - 1 - big[::-1].index("11/4"))


if __name__ == "__main__":
    unittest.main()
