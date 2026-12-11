"""Заявка на логистику на несколько ЖК и заводов. Пример и критерии — из ТЗ от 11.12.2026."""
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_target_flow as flow
from appdata import card_of, me
from engine import STEP_CATALOG, options_of, payment_rest, step_of
from sales_workspace import configure_workspace
from logistics_request import default_unload, order_conflicts

GK1, GK2, GK3, GK4, GK5 = "project1", "gk2", "gk3", "gk4", "gk5"
ALL = (GK1, GK2, GK3, GK4)
LINK = "https://2gis.kz/astana/geo/"


def points(*groups):
    return [{"factory": factory, "rows": [{"deal": d, "doors": n} for d, n in rows]} for factory, *rows in groups]


class OrderRuleTests(unittest.TestCase):
    ROUTE = points(("Гладиум", (GK1, 200), (GK2, 100)), ("Берлога", (GK3, 50)), ("СТР", (GK4, 40)))

    def test_unload_is_the_reverse_of_loading(self):
        self.assertEqual(default_unload(self.ROUTE), [GK4, GK3, GK2, GK1])
        self.assertEqual(order_conflicts(self.ROUTE, [GK4, GK3, GK2, GK1]), [])

    def test_conflicting_pair_is_named(self):
        self.assertEqual(order_conflicts(self.ROUTE, [GK3, GK4, GK2, GK1]), [(GK3, GK4)])

    def test_order_split_around_another_cargo_conflicts_in_any_order(self):
        route = points(("Гладиум", (GK1, 10)), ("Берлога", (GK2, 10)), ("СТР", (GK1, 10)))
        for unload in ([GK1, GK2], [GK2, GK1]):
            self.assertTrue(order_conflicts(route, unload), unload)


class RequestCase(unittest.TestCase):
    def setUp(self):
        self.case = flow.TargetFlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.crm, self.engine, self.store = self.case.crm, self.case.engine, self.case.store
        self.trucks, self.requests = self.engine.trucks, self.engine.requests
        for deal_id, name, factory, doors in ((GK1, "ЖК-1", "Гладиум", "200"), (GK2, "ЖК-2", "Гладиум", "100"),
                                              (GK3, "ЖК-3", "Берлога", "50"), (GK4, "ЖК-4", "СТР", "40"),
                                              (GK5, "ЖК-5", "Гладиум", "80")):
            deal = {"id": deal_id, "name": name, "stage": "PODGOTOVKA", "factory": factory, "doorsCount": doors,
                    "ourCompany": "Entryx", "productionDue": "2000-01-01", "borderDate": "", "readyDate": "",
                    "moneyReady": True, "objectAddress": f"Астана, {name}", "gisLink": LINK + deal_id,
                    "invoiceNumber": "90" + doors}
            self.crm.data["opportunities"][deal_id] = {**self.crm.data["opportunities"].get(deal_id, {}), **deal}
            self.store.set_deal(deal_id, "PODGOTOVKA", 1)
            self.store.log(deal_id, "stage", "тест")
            self.engine.create_tasks(self.deal(deal_id), {"key": "PODGOTOVKA", "label": "Подготовка"}, 1,
                                     [STEP_CATALOG["3/1"]])

    def deal(self, deal_id):
        return self.crm.get("opportunities", deal_id)

    def rows(self, screen=None, deal_id=None, visible=True):
        return [r for r in self.case.open_rows()
                if (screen is None or step_of(r).get("id") == screen)
                and (deal_id is None or r[1] == deal_id)
                and not (visible and self.trucks.hidden(r))]

    def emails(self, step):
        """Почта каждого завода: без неё письмо с доверенностью не уйдёт."""
        if step.get("id") != "4/7":
            return {}
        return {f"factoryEmail:{i}": f"zavod{i}@example.kz" for i in range(len(self.trucks.many(step.get("truck"))))}

    def task(self, deal_id=GK1):
        return self.rows("3/1", deal_id)[0][0]

    def draft(self, **changes):
        """Пример из ТЗ, но все заказы целиком; частичная отгрузка — в PartialTests."""
        return {"vehicle": "fura", "date": "2026-12-15",
                "points": points(("Гладиум", (GK1, 200), (GK2, 100)), ("Берлога", (GK3, 50)), ("СТР", (GK4, 40))),
                **changes}

    def send(self, **changes):
        return self.requests.send(self.task(), self.draft(**changes))


class FormTests(RequestCase):
    def test_form_starts_with_the_current_deal(self):
        form = self.requests.form(self.task())
        self.assertEqual(form["others"], 4)
        self.assertEqual(form["points"], points(("Гладиум", (GK1, 200))))
        self.assertEqual(form["factories"], ["Гладиум", "Берлога", "СТР"])

    def test_totals_and_default_order(self):
        result = self.requests.check(self.task(), self.draft())
        self.assertEqual((result["doors"], result["deals"], result["factories"]), (390, 4, 3))
        self.assertEqual(result["loading"], ["ЖК-1", "ЖК-2", "ЖК-3", "ЖК-4"])
        self.assertEqual([s["name"] for s in result["unload"]], ["ЖК-4", "ЖК-3", "ЖК-2", "ЖК-1"])
        self.assertTrue(result["can_send"], result)

    def test_conflicting_order_is_not_sent(self):
        draft = self.draft(unload=[GK3, GK4, GK2, GK1])
        result = self.requests.check(self.task(), draft)
        self.assertEqual([(c["first"], c["second"]) for c in result["conflicts"]], [(GK3, GK4)])
        with self.assertRaisesRegex(ValueError, "ЖК-3 грузится раньше ЖК-4, но выгружается раньше"):
            self.requests.send(self.task(), draft)
        self.assertEqual(len(self.rows("3/1")), 5)

    def test_deal_without_2gis_link_is_not_sent(self):
        for link in ("", "https://maps.google.com/x"):
            self.crm.update("opportunities", GK2, {"gisLink": link})
            result = self.requests.check(self.task(), self.draft())
            self.assertEqual([m["name"] for m in result["missing_gis"]], ["ЖК-2"])
            with self.assertRaisesRegex(ValueError, "В сделке ЖК-2 нет ссылки 2GIS"):
                self.send()
        self.assertEqual(self.trucks.loaded_in(GK1), [])

    def test_2gis_link_pasted_with_the_place_name_is_found(self):
        self.crm.update("opportunities", GK2, {"gisLink": "Туран " + LINK + "700?inv_by=1"})
        result = self.requests.check(self.task(), self.draft())
        self.assertEqual(result["missing_gis"], [])
        self.assertEqual(result["unload"][2]["gis"], LINK + "700?inv_by=1")

    def test_manager_is_asked_for_the_missing_2gis_link(self):
        self.crm.update("opportunities", GK2, {"gisLink": ""})
        reply = self.requests.ask_gis(self.task(), GK2)["reply"]
        self.assertIn("добавит ссылку 2ГИС", reply)
        self.requests.ask_gis(self.task(), GK2)  # второе нажатие — не вторая задача
        row, = self.rows("3/2gis")
        self.assertEqual((row[1], row[4]), (GK2, "manager"))
        self.assertTrue(self.requests.check(self.task(), self.draft())["unload"][2]["asked"])
        with self.assertRaisesRegex(ValueError, "ссылка из 2ГИС"):
            self.case.answer(row, 0, {"gisLink": "https://maps.google.com/x"})
        self.case.answer(row, 0, {"gisLink": "Туран " + LINK + "new"})
        self.assertTrue(self.requests.check(self.task(), self.draft())["can_send"])
        self.assertEqual(len(self.rows("3/1", GK2)), 1, "задача заявки на месте")

    def test_factory_spelled_with_and_without_the_word_is_one_factory(self):
        self.crm.update("opportunities", GK2, {"factory": "Завод Гладиум"})
        form = self.requests.form(self.task())
        self.assertEqual([f for f in form["factories"] if "Гладиум" in f], ["Гладиум"])
        self.assertEqual({d["factory"] for d in form["deals"] if d["id"] in (GK1, GK2)}, {"Гладиум"})
        self.assertTrue(self.requests.check(self.task(), self.draft())["can_send"])
        twice = self.draft(points=points(("Гладиум", (GK1, 200)), ("Завод Гладиум", (GK2, 100))))
        self.assertIn("уже есть в другой точке", " ".join(self.requests.check(self.task(), twice)["errors"]))

    def test_form_rules(self):
        cases = [
            ({"vehicle": ""}, "Выберите тип машины"),
            ({"date": ""}, "желаемую дату"),
            ({"points": []}, "хотя бы один заказ"),
            ({"points": points(("Берлога", (GK1, 200)))}, "поставщик не «Берлога»"),
            ({"points": points(("Гладиум", (GK1, 201)))}, "только 200 дверей"),
            ({"points": points(("Гладиум", (GK1, 0)))}, "сколько дверей грузить"),
            ({"points": points(("Гладиум", (GK1, 200)), ("Гладиум", (GK2, 100)))}, "уже есть в другой точке"),
            ({"points": points(("Гладиум", (GK1, 200)), ("СТР",))}, "добавьте заказ или уберите точку"),
        ]
        for changes, message in cases:
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                self.send(**changes)
        self.assertEqual(len(self.rows("3/1")), 5)

    def test_partial_load_is_reported(self):
        result = self.requests.check(self.task(), self.draft(points=points(("Гладиум", (GK1, 120)))))
        self.assertEqual([(p["going"], p["rest"]) for p in result["partial"]], [(120, 80)])


class SendTests(RequestCase):
    def test_ruslan_gets_one_request_and_other_tasks_close_themselves(self):
        origin_task, other_task = self.task(), self.task(GK2)
        result = self.send()
        self.assertEqual(result["number"], "ЛГ-001")
        self.assertEqual((result["instead_of"], result["closed"]), (4, ["ЖК-2", "ЖК-3", "ЖК-4"]))
        self.assertEqual(result["pending"], [])
        self.assertEqual([r[1] for r in self.rows("3/1")], [GK5], "чужая заявка не тронута")
        self.assertEqual(len(self.rows("3/2")), 1)
        self.assertEqual({r[1] for r in self.rows("3/2", visible=False)}, set(ALL))
        self.assertEqual(self.rows("3/6", visible=False), [], "состав уже заполнен")
        closed = self.crm.get("tasks", other_task)
        self.assertEqual(closed["status"], "DONE")
        self.assertIn("ЛГ-001", closed["bodyV2"]["markdown"])
        self.assertEqual(self.crm.get("tasks", origin_task)["status"], "DONE")
        self.assertEqual(self.deal(GK3)["truckCount"], "Фура 20 т, тент")

    def test_ruslan_sees_the_whole_route(self):
        self.send()
        row = self.rows("3/2")[0]
        card = card_of(self.case.views, step_of(row), self.deal(row[1]), row)
        info = {i["label"]: i["value"] for i in card["info"]}
        self.assertEqual(info["Заявка"], "ЛГ-001")
        self.assertEqual(info["Дата погрузки"], "15.12.2026")
        self.assertEqual(info["Погрузка по заводам"], "1. Гладиум — ЖК-1 200, ЖК-2 100\n2. Берлога — ЖК-3 50\n3. СТР — ЖК-4 40")
        self.assertTrue(info["Разгрузка по порядку"].startswith("1. ЖК-4, 40 дв. — Астана, ЖК-4"))
        self.assertEqual(info["Всего"], "390 дверей")
        self.assertIsNone(card["truck"], "после отправки состав не редактируется")

    def test_request_is_not_edited_or_sent_twice(self):
        task = self.task()
        result = self.send()
        with self.assertRaisesRegex(ValueError, "открытой задачи"):
            self.requests.send(task, self.draft())
        with self.assertRaisesRegex(ValueError, "порядок в ней не меняют"):
            self.trucks.move_up(result["id"], GK1)
        with self.assertRaisesRegex(ValueError, "больше не ждёт"):
            self.requests.send(self.task(GK5), self.draft(points=points(("Гладиум", (GK5, 80), (GK1, 200)))))

    def test_car_is_entered_once_and_cost_is_split_by_doors(self):
        truck = self.send()["id"]
        self.case.answer(self.rows("3/2")[0], 0, {"transportCost": "390000"})
        self.assertEqual([self.deal(d)["transportCost"] for d in ALL], ["200000", "100000", "50000", "40000"])
        self.assertEqual({self.deal(d)["carrierName"] for d in ALL}, {"ТОО Тест"})
        self.assertEqual(len(self.rows("3/5")), 1)
        self.assertEqual([s["request"] for s in self.trucks.summary(GK3)], ["ЛГ-001"])
        self.assertEqual(self.trucks.request_no(truck), "ЛГ-001")

    def test_deal_it_was_opened_from_can_be_left_out(self):
        result = self.send(points=points(("Берлога", (GK3, 50)), ("СТР", (GK4, 40))))
        self.assertEqual(result["closed"], ["ЖК-3", "ЖК-4"])
        self.assertTrue(self.rows("3/1", GK1))

    def test_crm_failure_is_finished_by_the_next_poll(self):
        real = self.engine.close_twin
        broken = self.task(GK3)

        def close_twin(task_id, why):
            if task_id == broken:
                raise OSError("CRM не отвечает")
            real(task_id, why)

        self.engine.close_twin = close_twin
        with self.assertLogs("entryx.logistics_request", "ERROR"):
            result = self.send()
        self.assertEqual(result["pending"], ["ЖК-3"])
        self.engine.close_twin = real
        self.engine.on_deal(self.deal(GK3))
        self.assertEqual(self.rows("3/1", GK3), [])
        self.assertEqual({r[1] for r in self.rows("3/2", visible=False)}, set(ALL))
        self.assertEqual(len(self.rows("3/2")), 1)

    def test_numbers_go_up(self):
        self.send()
        second = self.requests.send(self.task(GK5), self.draft(points=points(("Гладиум", (GK5, 80)))))
        self.assertEqual(second["number"], "ЛГ-002")

    def test_all_four_deals_reach_paid(self):
        self.send(date="2000-01-01")  # задачи погрузки открываются в день погрузки
        self.drive(ALL)
        self.assertEqual({self.deal(d)["stage"] for d in ALL}, {"OPLACHENO"})
        self.assertEqual([r for r in self.rows() if r[1] in ALL], [])

    def drive(self, deals):
        """Отвечать на все видимые задачи этих сделок, пока есть что делать."""
        for _ in range(600):
            for deal_id in deals:
                self.engine.on_deal(self.deal(deal_id))
            rows = [r for r in self.rows() if r[1] in deals
                    and not self.engine.pending_before(step_of(r), self.deal(r[1]))
                    and self.engine.available(step_of(r), self.deal(r[1]))]
            if not rows:
                return
            step = step_of(rows[0])
            if options_of(step)[0].get("reason"):
                self.engine.answer(rows[0][0], 0, reason="тест")
                self.engine.on_task_done(rows[0][0])
                continue
            extra = self.emails(step)
            if step.get("id") == "8/1":
                extra = {"ready:" + c["deal_id"]: "2000-01-01" for c in self.trucks.cargo(step["truck"])}
            self.case.answer(rows[0], 0, extra)
        self.fail("процесс зациклился")


class ScreenTests(RequestCase):
    """Что видят экраны приложения."""

    def test_request_task_is_closed_only_by_the_form(self):
        row = self.rows("3/1", GK1)[0]
        self.assertTrue(card_of(self.case.views, step_of(row), self.deal(GK1), row)["request_form"])
        self.assertIn("соберите в приложении", self.case.views.apply("zakupka", row, 0))
        self.assertEqual(len(self.rows("3/1")), 5)

    def test_sent_screen_and_today_after_sending(self):
        self.send()
        today = me(self.case.views, "zakupka")
        self.assertEqual([(x["deal"], x["title"]) for x in today["auto_closed"]],
                         [(name, "Отправить заявку на логистику") for name in ("ЖК-2", "ЖК-3", "ЖК-4")])
        self.assertEqual([t["deal"] for t in today["tasks"]], ["ЖК-5"])
        sent = [a["request"] for p in today["projects"] for a in p["log"] if a["request"]]
        self.assertEqual(len(sent), 1, "экран «Отправлено» — только там, откуда отправляли")
        card = {r["label"]: r["value"] for r in sent[0]["card"]}
        self.assertEqual((card["Машина"], card["Дата"]), ("Фура, 20 т, тент", "15 декабря"))
        self.assertEqual(card["Разгрузка"], "1. ЖК-4 → 2. ЖК-3 → 3. ЖК-2 → 4. ЖК-1")
        self.assertEqual((sent[0]["instead_of"], sent[0]["closed"]), (4, ["ЖК-2", "ЖК-3", "ЖК-4"]))

    def test_carrier_is_entered_once_and_cost_is_split_by_doors(self):
        self.send()
        task, = self.rows("3/2")
        self.case.answer(task, 0, {"transportCost": "390000"})
        self.assertEqual(self.rows("3/2"), [])
        self.assertEqual({self.deal(d)["carrierName"] for d in ALL}, {"ТОО Тест"})
        self.assertEqual([int(float(self.deal(d)["transportCost"])) for d in ALL], [200000, 100000, 50000, 40000])


class FactoriesTests(RequestCase):
    """Машина объезжает несколько заводов: у каждого свой порядок погрузки, почта и контакт."""

    def card(self, screen):
        row = self.rows(screen)[0]
        return row, card_of(self.case.views, step_of(row), self.deal(row[1]), row)

    def drive_to(self, screen):
        for _ in range(60):
            if self.rows(screen):
                return
            rows = [r for r in self.rows() if r[1] in ALL
                    and not self.engine.pending_before(step_of(r), self.deal(r[1]))
                    and self.engine.available(step_of(r), self.deal(r[1]))]
            self.case.answer(rows[0], 0, self.emails(step_of(rows[0])))
        self.fail(f"задача {screen} не открылась")

    def test_each_factory_gets_its_own_loading_order(self):
        truck = self.send(date="2000-01-01")["id"]
        letters = {f["factory"]: f["text"] for f in self.trucks.factory_letters(truck)}
        self.assertEqual(list(letters), ["Гладиум", "Берлога", "СТР"])
        self.assertIn("В голову: ЖК-1, 200", letters["Гладиум"])
        self.assertIn("Затем: ЖК-2, 100", letters["Гладиум"])
        self.assertNotIn("ЖК-3", letters["Гладиум"])
        self.assertIn("2-я точка погрузки из 3", letters["Берлога"])
        self.assertIn("Затем: ЖК-3, 50", letters["Берлога"])

    def test_power_of_attorney_goes_to_every_factory(self):
        self.send(date="2000-01-01")
        self.drive_to("4/7")
        row, card = self.card("4/7")
        keys = [f["key"] for f in card["fields"]]
        self.assertEqual(keys, ["factoryEmail:0", "factoryEmail:1", "factoryEmail:2"])
        with self.assertRaisesRegex(ValueError, "Впишите почту завода: СТР"):
            self.engine.answer(row[0], 0, fields={"factoryEmail:0": "a@gladium.kz", "factoryEmail:1": "b@berloga.kz"})
        self.assertEqual(self.case.mails, [])
        self.engine.answer(row[0], 0, fields={"factoryEmail:0": "a@gladium.kz", "factoryEmail:1": "b@berloga.kz",
                                              "factoryEmail:2": "c@str.kz"})
        self.assertEqual([m[0] for m in self.case.mails], ["a@gladium.kz", "b@berloga.kz", "c@str.kz"])
        self.assertEqual(self.deal(GK3)["factoryEmail"], "b@berloga.kz")
        self.assertIn("ЖК-1 + ЖК-2", self.case.mails[0][2])

    def two_factories(self):
        """ЖК-1 грузят частями на двух заводах; на втором только он."""
        return points(("Гладиум", (GK2, 100), (GK1, 150)), ("Берлога", (GK1, 50)))

    def test_one_deal_is_loaded_at_two_factories(self):
        self.crm.update("opportunities", GK1, {"factoryEmail": "a@gladium.kz"})
        result = self.requests.check(self.task(), self.draft(points=self.two_factories()))
        self.assertTrue(result["can_send"], result)
        self.assertEqual((result["doors"], result["deals"], result["factories"], result["partial"]), (300, 2, 2, []))
        truck = self.requests.send(self.task(), self.draft(points=self.two_factories()))["id"]
        self.assertEqual({c["deal_id"]: c["doors"] for c in self.trucks.cargo(truck)}, {GK1: 200, GK2: 100})
        self.assertEqual([f["email"] for f in self.trucks.factories(truck)], ["a@gladium.kz", ""],
                         "почта поставщика не подставляется второму заводу")
        letters = [f["text"] for f in self.trucks.factory_letters(truck)]
        self.assertIn("ЖК-1, 150 дверей", letters[0])
        self.assertIn("ЖК-1, 50 дверей", letters[1])

    def test_driver_gets_every_address_and_deals_keep_their_own(self):
        self.send(date="2000-01-01")
        self.drive_to("5/2")
        row, card = self.card("5/2")
        self.assertIn("pickupAddress:2", [f["key"] for f in card["fields"]])
        keep = next(i for i, o in enumerate(options_of(step_of(row))) if o.get("keep") and o.get("save"))
        self.engine.answer(row[0], keep, fields={"pickupAddress:0": "Астана, Заводская 1",
                                                 "pickupAddress:1": "Караганда, 5", "factoryContact:2": "Ерлан"})
        _, card = self.card("5/2")
        self.assertIn("1. Гладиум. Адрес: Астана, Заводская 1", card["message"])
        self.assertIn("Встречает: Ерлан", card["message"])
        self.assertEqual(self.deal(GK3)["pickupAddress"], "Караганда, 5")
        self.assertEqual(self.deal(GK1)["pickupAddress"], "Астана, Заводская 1")


class PartialTests(RequestCase):
    """Из ЖК-1 на 500 дверей в машину берут 200."""

    def setUp(self):
        super().setUp()
        self.files = Path(self.case.temp.name) / "files"
        env = patch.dict(os.environ, {"FILES_DIR": str(self.files)})
        env.start()
        self.addCleanup(env.stop)
        self.crm.update("opportunities", GK1, {"name": "ЖК-1", "doorsCount": "500", "orderNumber": "1042",
                                               "customerAdvanceSum": "1000000", "customerAdvancePaid": True})
        for kind in ("contract", "spec", "customer_invoice"):
            self.engine.save_files(GK1, "", kind, [(f"{kind}.pdf", kind.encode())], "manager", self.files, "")
        self.store.log(GK1, "info", "Договор подписан")

    def split(self, date="2026-12-15"):
        result = self.requests.send(self.task(), self.draft(date=date, points=points(
            ("Гладиум", (GK1, 200), (GK2, 100)), ("Берлога", (GK3, 50)), ("СТР", (GK4, 40)))),
            files_dir=self.files)
        return result, result["split"][0]["rest_deal"]

    def test_deal_becomes_two_and_the_rest_keeps_waiting(self):
        result, rest = self.split()
        self.assertEqual([(s["name"], s["going"], s["rest"], s["total"]) for s in result["split"]],
                         [("ЖК-1", 200, 300, 500)])
        self.assertEqual(result["moved"], ["ЖК-2", "ЖК-3", "ЖК-4"])
        self.assertEqual((self.deal(GK1)["name"], self.deal(GK1)["doorsCount"]), ("ЖК-1 · 200 из 500", "200"))
        self.assertEqual((self.deal(rest)["name"], self.deal(rest)["doorsCount"]), ("ЖК-1 · 300 из 500", "300"))
        for key in ("orderNumber", "invoiceNumber", "objectAddress", "gisLink", "factory", "customerAdvanceSum"):
            self.assertEqual(self.deal(rest)[key], self.deal(GK1)[key], key)
        self.assertEqual([(d["kind"], d["name"]) for d in self.store.docs(rest)],
                         [(d["kind"], d["name"]) for d in self.store.docs(GK1)])
        self.assertIn("Договор подписан", [text for _, _, text in self.store.events(rest)])
        self.assertEqual(self.deal(rest)["stage"], "PODGOTOVKA")
        self.assertEqual(len(self.rows("3/1", rest)), 1)
        self.assertEqual(self.rows("3/1", GK1), [])
        self.assertTrue(self.rows("3/2", GK1, visible=False))
        self.assertEqual(self.trucks.loaded_in(rest), [], "ссылка на заявку только у уехавшей части")
        self.engine.on_deal(self.deal(rest))
        self.assertEqual([step_of(r)["id"] for r in self.rows(deal_id=rest, visible=False)], ["3/1"])

    def test_the_rest_can_be_split_again(self):
        _, rest = self.split()
        second = self.requests.send(self.task(rest), self.draft(points=points(("Гладиум", (rest, 120)))),
                                    files_dir=self.files)
        third = second["split"][0]["rest_deal"]
        self.assertEqual([self.deal(d)["name"] for d in (GK1, rest, third)],
                         ["ЖК-1 · 200 из 500", "ЖК-1 · 120 из 500", "ЖК-1 · 180 из 500"])
        self.assertEqual(sorted(self.engine.parts.family(GK1)), sorted([GK1, rest, third]))

    def test_nothing_changes_when_crm_cannot_create_the_copy(self):
        deals = len(self.crm.list("opportunities"))
        with patch.object(self.crm, "create", side_effect=OSError("CRM не отвечает")), \
                self.assertLogs("entryx.logistics_request", "ERROR"), \
                self.assertRaisesRegex(ValueError, "Заявка не отправлена"):
            self.split()
        self.assertEqual(len(self.crm.list("opportunities")), deals)
        self.assertEqual(self.trucks.loaded_in(GK1), [])
        self.assertEqual(len(self.rows("3/1")), 5)
        self.assertEqual(self.deal(GK1)["doorsCount"], "500")

    def test_split_interrupted_halfway_is_finished_by_the_next_poll(self):
        with patch.object(self.engine, "copy_doc", side_effect=OSError("диск")), \
                self.assertLogs("entryx.logistics_request", "ERROR"):
            result, rest = self.split()
        self.assertEqual(result["pending"], ["ЖК-1"])
        self.engine.on_deal(self.deal(GK1))
        self.assertEqual(len(self.store.docs(rest)), 3)
        self.assertEqual(len(self.rows("3/1", rest)), 1)
        self.assertEqual(self.rows("3/1", GK1), [])
        self.assertEqual(self.deal(GK1)["doorsCount"], "200")

    def test_sales_register_lists_the_split_order_once(self):
        from sales_book import book_of
        book_of(self.engine).add(GK1, "confirmed", {"deal_name": "ЖК-1", "total": "5000000"})
        _, rest = self.split()
        self.assertEqual(len(book_of(self.engine).records(rest, "confirmed")), 1, "в карточке остатка запись есть")
        app = FastAPI()

        @app.middleware("http")
        async def admin(request, call_next):
            request.state.user, request.state.agents = "admin", None
            return await call_next(request)

        configure_workspace(app, self.crm, self.engine, threading.RLock())
        register = TestClient(app).get("/api/sales/register").json()
        self.assertEqual([(r["deal_id"], r["total"]) for r in register["confirmed"]], [(GK1, "5000000")])

    def test_advance_is_deducted_once_across_both_parts(self):
        _, rest = self.split()
        self.crm.update("opportunities", GK1, {"shipmentCustomerInvoiceSum": "700000"})
        self.engine.parts.credit_advance(GK1)
        self.crm.update("opportunities", rest, {"shipmentCustomerInvoiceSum": "900000"})
        self.engine.parts.credit_advance(rest)
        self.assertEqual(payment_rest(self.deal(GK1)), "", "700 000 закрыты авансом")
        self.assertEqual(payment_rest(self.deal(rest)), "600000", "от аванса осталось 300 000")

    def test_both_parts_reach_paid(self):
        _, rest = self.split(date="2000-01-01")
        deals = (*ALL, rest)
        SendTests.drive(self, ALL)
        self.assertEqual({self.deal(d)["stage"] for d in ALL}, {"OPLACHENO"})
        self.assertEqual(self.deal(rest)["stage"], "PODGOTOVKA", "остаток ждёт свою машину")
        self.requests.send(self.task(rest), self.draft(date="2000-01-01", points=points(("Гладиум", (rest, 300)))),
                           files_dir=self.files)
        SendTests.drive(self, deals)
        self.assertEqual({self.deal(d)["stage"] for d in deals}, {"OPLACHENO"})


if __name__ == "__main__":
    unittest.main()
