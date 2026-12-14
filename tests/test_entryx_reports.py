"""Проверка аналитики на изолированной истории, без сети и рабочей БД."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
import report_facts
import report_journal
from engine import BUSINESS_TZ, Engine, Store
from entryx_reports import PAGES, configure_reports, context, render
from report_data import Snapshot

NOW = datetime(2026, 12, 14, 12, tzinfo=BUSINESS_TZ)


class CRM:
    def __init__(self):
        self.orders = []

    def list(self, key):
        return self.orders if key == "opportunities" else []


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.crm = CRM()
        self.engine = Engine(self.crm, None, self.store)
        self.addCleanup(self.engine.draft_pool.shutdown)
        self.db = self.store.db

    def sample(self):
        self.crm.orders = [
            dict(
                id="a",
                name="Объект А",
                stage="OPLACHENO",
                factory="Тестовый завод",
                customerCompany="Плательщик",
                paymentDays="5",
                managerLogin="m",
                amount={"amountMicros": 10000000000000, "currencyCode": "KZT"},
                doorsCount="80",
                productionDue="2026-12-02",
                readyDate="2026-12-05",
                contractPaymentDue="2026-12-11",
            ),
            dict(
                id="b",
                name="Объект Б <script>",
                stage="OZHIDAET_OPLATU",
                managerLogin="m",
                customerCompany="Плательщик",
                factory="Тестовый завод",
                doorsCount="20",
                customerContractSum="2 000 000",
                customerAdvancePaid=True,
                customerAdvanceSum="800000",
                advanceCredited="500000",
                customerPaidSum="100000",
            ),
        ]
        for key in ("a", "b"):
            for day, label in [(1, "Договор с заказчиком"), (2, "В пути"), (6, "Ожидает оплату")]:
                self.db.execute(
                    "insert into event(deal_id,kind,text,at) values (?,'stage',?,?)",
                    (key, "Перевод «" + label + "»", f"2026-12-{day:02d}"),
                )
        self.db.execute(
            "insert into truck values ('truck','a',1,'Тестовый завод',null,120,1,?,'2026-12-01')",
            (json.dumps(dict(transportCost="1 000 000", carrierName="Перевозчик А")),),
        )
        self.db.executemany(
            "insert into cargo values ('truck',?,?,?,'2026-12-05')", [("a", 80, 1), ("b", 20, 2)]
        )
        for task, role in [("t", "manager"), ("u", "yulia")]:
            self.store.add_task(
                task,
                "a",
                "DOGOVOR",
                0,
                dict(id="step", role=role, card="1", title="Действие"),
                "2026-12-02T12:00",
            )
        self.db.execute("update task set at='2026-12-02T08:00'")
        self.db.execute("update task set done=1 where id='t'")
        for kind, at, data in [
            ("assigned", "08:00", {"login": "m"}),
            ("open", "08:30", {}),
            ("wait", "09:00", {}),
            ("resume", "12:00", {}),
            ("check", "12:10", dict(slot="spec", ok=False, proposed={})),
            ("check", "12:12", dict(slot="spec", ok=True, proposed={})),
            ("response", "14:00", dict(single=False, returned=False, fields={})),
            ("closed", "14:00", {}),
        ]:
            self.db.execute(
                "insert into metric_event(at,deal_id,task_id,kind,data) values (?,'a','t',?,?)",
                ("2026-12-02T" + at, kind, json.dumps(data)),
            )
        self.import_rows(
            [
                dict(
                    kind="targets",
                    key="norms",
                    day="2026-12-01",
                    reaction_minutes=60,
                    tasks_percent=90,
                    stage_days={"OZHIDAET_OPLATU": 5},
                ),
                dict(kind="plan", key="p", day="2026-12-01", login="m", until="2026-12-14", amount=10000000),
                dict(
                    kind="delivery",
                    key="a",
                    deal_id="a",
                    day="2026-12-02",
                    paid="2026-12-12",
                    signed="2026-12-01",
                    shipped="2026-12-02",
                    waybill="2026-12-06",
                    delivered="2026-12-05",
                    full=True,
                    factory_cost=5000000,
                    unload=200000,
                    compensation=0,
                    workers=5,
                    actual_workers=3,
                ),
                dict(
                    kind="trip",
                    key="trip",
                    day="2026-12-02",
                    truck_id="truck",
                    arrival="2026-12-05",
                    direction="Север",
                ),
                dict(
                    kind="claim",
                    key="i",
                    day="2026-12-03",
                    deal_id="a",
                    truck_id="truck",
                    source="Завод",
                    reason="Брак",
                    position="Д01",
                    title="Дефект <script>",
                    stage="Приёмка",
                    cost=200000,
                    compensation=0,
                ),
                dict(
                    kind="position",
                    key="err",
                    day="2026-12-03",
                    deal_id="a",
                    review="r",
                    position="Д01",
                    source="Счёт завода",
                    caught="bot",
                ),
            ]
        )

    def import_rows(self, rows):
        report_facts.save(self.store, report_facts.Import(facts=rows), "admin", {"a", "b"}, {"m"})

    def snapshot(self, period=90):
        return Snapshot(self.engine, self.crm.orders, NOW, period)

    def test_templates(self):
        for populated in (False, True):
            if populated:
                self.sample()
            for key in PAGES:
                data = context(self.snapshot(), key)
                json.dumps(data, allow_nan=False)
                html = render(data)
                self.assertIn("Данные CRM", html)
                self.assertEqual(html.count('aria-current="page"'), 1)
                for sample in (
                    "{{",
                    "<sc-",
                    "dc.html",
                    "Демо-данные",
                    "ENX-",
                    "условные демо",
                    "за за ",
                    "width:—",
                    "78,1 млн",
                    "612,0 млн",
                    "52 · 71%",
                    "2,4 млн",
                    "<script>Дефект",
                ):
                    self.assertNotIn(sample, html)
                if key == "quality" and populated:
                    self.assertIn("Дефект &lt;script&gt;", html)

    def test_unconfirmed_targets_are_blank(self):
        self.sample()
        self.db.execute("delete from metric_fact where kind='targets'")
        snapshot = self.snapshot()
        self.assertFalse(context(snapshot, "deals")["stuck"])
        self.assertEqual(context(snapshot, "logistics")["norm"], "—")
        self.assertEqual(context(snapshot, "quality")["document_target"], "—")
        self.assertEqual(context(snapshot, "people", "manager")["rows"][0]["score"], "—")
        for page in PAGES:
            html = render(context(snapshot, page))
            for sample in ("3 500 ₸", "норма 60 мин", "норма 55", "цель 90%", "меньше 70%"):
                self.assertNotIn(sample, html)

    def test_people(self):
        self.sample()
        data = context(self.snapshot(), "people", "manager")
        stats = data["breakdown"]["login"]["m"]
        self.assertEqual(
            [stats[k] for k in ("median", "p90", "waiting", "work", "ontime")], [3, 3, 0.5, 2.5, 100]
        )
        self.assertEqual(data["rows"][0]["score"], 90)
        self.assertEqual(data["rows"][0]["spark"], "")
        self.assertEqual(data["k"]["late"], 0)
        self.assertEqual(context(self.snapshot(), "people")["k"]["late"], 1)

    def test_cash_and_sharing(self):
        self.sample()
        s = self.snapshot()
        self.assertEqual(s.deals["a"]["costs"][1], 800000)
        self.assertEqual(s.deals["b"]["costs"][1], 200000)
        self.assertEqual(s.deals["a"]["margin"], 4000000)
        self.assertIsNone(s.deals["b"]["margin"])
        data = context(s, "deals")
        self.assertEqual(data["debt"][0]["now"], "1,6 млн")
        self.assertEqual(data["debt"][0]["late"], "100%")
        self.assertEqual(data["debt"][0]["dso"], "6 д")
        self.assertEqual(data["cycle_days"]["median"], 11)
        self.assertEqual(data["managers"][0]["plan"], "100%")
        self.assertEqual(len(data["stuck"]), 1)
        logistics = context(s, "logistics", "Север")
        self.assertEqual(logistics["loads"][0]["v"], "100 / 120")
        self.assertEqual(logistics["routes"][0]["door"], "10 000 ₸")
        self.assertEqual(logistics["carriers"][0]["n"], 1)
        self.assertEqual(logistics["unload"][0]["ppw"], 700)
        self.assertFalse(context(self.snapshot(7), "logistics")["loads"])

    def test_quality_and_first_attempt(self):
        self.sample()
        data = context(self.snapshot(), "quality")
        self.assertEqual(data["docs"][0]["v"], "0%")
        self.assertEqual(data["claims"][0]["v"], 1)
        self.assertEqual(data["caught"][0]["w"], "100%")
        self.assertEqual(data["k"][2]["v"], "100%")
        self.assertFalse(context(self.snapshot(7), "quality")["claims"])

    def test_activity_idempotent(self):
        self.store.add_task("t", "a", "DOGOVOR", 0, dict(role="manager", card="1"))
        for event in ("open", "open", "wait", "wait", "resume", "resume"):
            report_journal.action(self.store, "t", event)
        self.assertEqual(
            [r[0] for r in self.db.execute("select kind from metric_event order by id")],
            ["open", "wait", "resume"],
        )
        self.store.mark_done("t")
        with self.assertRaises(ValueError):
            report_journal.action(self.store, "t", "open")

    def test_missed_position_uses_review_and_deal(self):
        self.sample()
        row = dict(kind="position", key="p1", day="2026-12-03", deal_id="a", review="check", position="1")
        self.import_rows(
            [
                row,
                dict(row, key="p2", deal_id="b"),
                dict(
                    kind="claim",
                    key="miss",
                    deal_id="a",
                    day="2026-12-05",
                    source="ENTRYX",
                    reason="Ошибка спецификации",
                    title="Ошибка",
                    stage="Приёмка",
                    position="1",
                    review="check",
                    cost=1500000,
                ),
            ]
        )
        report = context(self.snapshot(), "quality")
        self.assertEqual(report["mismatch_count"], 2)
        self.assertAlmostEqual(report["mismatch_share"], 2 / 3)
        self.assertIn("1,5 млн", report["caught"][2]["v"])

    def test_import_atomic_and_idempotent(self):
        row = dict(key="x", kind="delivery", deal_id="a", day="2026-12-10", full=True)
        with self.assertRaises(ValueError):
            self.import_rows([row, dict(row, key="y", deal_id="unknown")])
        self.assertFalse(report_facts.read(self.store))
        self.import_rows([row])
        self.import_rows([row])
        self.assertEqual(len(report_facts.read(self.store)), 1)

    def test_claim_card_to_quality_report(self):
        import test_close_out_steps as fixtures
        from appdata import me

        case = fixtures.CloseOutTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        task = case.case.start("11/2", stage="RAZGRUZKA")
        case.press(
            task,
            "Недостача",
            reason="Не хватает ручек",
            fields={"claimPosition": "Ручка 15", "claimReason": "Недостача", "claimSource": "Завод"},
        )
        claim = case.branch("claim")
        card = next(t for t in me(case.case.views, "zakupka")["tasks"] if t["id"] == claim[0])
        self.assertIn("cost", [f["key"] for f in card["metric_fields"]])
        case.press(
            claim,
            "Скидка на следующий заказ",
            files=[("answer.pdf", b"%PDF", "claim_reply")],
            fields={"metric:cost": "125000", "metric:compensation": "10000", "metric:delay": "2"},
        )
        data = Snapshot(case.case.engine, [case.deal()], datetime.now(BUSINESS_TZ), 7)
        report = context(data, "quality")
        self.assertEqual(len(report["top"]), 1)
        self.assertEqual(report["top"][0]["st"], "Решено")
        self.assertEqual(report["top"][0]["p"], "Ручка 15")
        self.assertEqual(data.facts["claim"][0]["cost"], 125000)

    def test_transition_log_and_changes(self):
        d = dict(id="a", name="Заказ", stage="V_PUTI", productionDue="2026-12-01")
        report_journal.observe(self.store, d)
        d["productionDue"] = "2026-12-05"
        report_journal.observe(self.store, d, "Перенос")
        report_journal.observe(self.store, d)
        self.store.set_deal("a", "DOGOVOR", 0)
        self.store.set_deal("a", "DOGOVOR", 1)
        self.store.set_deal("a", "V_PUTI", 0)
        s = Snapshot(self.engine, [d], datetime.now(BUSINESS_TZ), 90)
        self.assertEqual([k for k, _ in s.deals["a"]["stages"]], ["DOGOVOR", "V_PUTI"])
        self.assertEqual(context(s, "logistics")["milestones"]["a"]["productionDue"]["changes"], [4])

    def test_closure_constraints(self):
        for fields in (
            {},
            {"lossReason": "Цена"},
            {"lossReason": "Объект заморожен"},
            {"lossReason": "Объект заморожен", "returnDate": "2099-02-01", "returnOwner": "invalid"},
        ):
            with self.assertRaises(ValueError):
                report_journal.outcome(self.engine, "DOGOVOR", "OTLOZHENA", "Комментарий", fields)
        with self.assertRaises(ValueError):
            report_journal.outcome(self.engine, "SALES_NEGOTIATE", "OTMENENA", "", {"lossReason": "Цена"})
        result = report_journal.outcome(
            self.engine, "SALES_NEGOTIATE", "OTMENENA", "Комментарий", {"lossReason": "Цена"}
        )
        self.assertEqual(result["category"], "Цена")

    def test_training(self):
        from report_training import training_snapshot
        s = training_snapshot([dict(id="demo",stage="SALES_NEW", name="[УЧЕБНАЯ] Тест")], NOW,90)
        for key in PAGES:
            data = context(s,key)
            data["training"] = True
            html = render(data)
            self.assertIn("Учебные данные",html)
            self.assertIn("training=1",html)
            self.assertNotIn("Данные CRM",html)
            json.dumps(data, allow_nan=False)
        self.assertTrue(context(s,"quality")["top"])
        self.assertTrue(context(s,"logistics")["loads"])
        self.assertTrue(context(s,"deals")["margins"])
        self.assertTrue(context(s,"people")["rows"][0]["spark"])

    def test_public_demo_without_crm_or_account(self):
        from auth import PUBLIC
        app = FastAPI()
        configure_reports(app, None, None, None)
        with TestClient(app) as client:
            self.assertIn("/demo", PUBLIC)
            self.assertNotIn("/analytics", PUBLIC)
            self.assertNotIn("/api/analytics/people", PUBLIC)
            for page in PAGES:
                result = client.get("/demo", params={"page": page})
                self.assertEqual(result.status_code, 200)
                self.assertIn("Демо-данные",result.text)
                self.assertNotIn("/analytics/",result.text)
                self.assertNotIn("Данные CRM",result.text)
                self.assertIn("noindex", result.headers["x-robots-tag"])
            html = client.get("/demo").text
            for name in ("Алина","Лейла","Арсен","Марат"):
                self.assertIn(name,html)
            self.assertNotIn("Данил",html)
            filtered = client.get("/demo?page=people&days=30&group=manager")
            self.assertIn("Алина",filtered.text)
            self.assertNotIn("Арсен",filtered.text)
            self.assertEqual(client.get("/demo?page=unknown").status_code,404)
            self.assertEqual(client.get("/demo?days=2").status_code,404)
            self.assertEqual(client.get("/demo/people.html").status_code,404)
            for path in ["/demo/report.css", *[f"/demo/inter-{i}.woff2" for i in (3,4,5)]]:
                self.assertIn(path,PUBLIC)
                self.assertEqual(client.get(path).status_code,200)

    def test_permissions(self):
        app = FastAPI()

        @app.middleware("http")
        async def auth(request: Request, call_next):
            request.state.agents = None if "admin" in request.headers else ["manager"]
            request.state.user = "viewer"
            return await call_next(request)

        def rejected(*args):
            raise HTTPException(404)

        configure_reports(app, self.engine, self.crm, rejected)
        with TestClient(app) as client:
            for url in ["/analytics", "/api/analytics/people", "/analytics/report.css"]:
                self.assertEqual(client.get(url).status_code, 403)
                self.assertEqual(client.get(url, headers={"admin": "1"}).status_code, 200)
            self.assertEqual(client.get("/analytics/deals.html", headers={"admin": "1"}).status_code, 404)
            self.assertEqual(
                client.post(
                    "/api/task-activity", json=dict(action="wait", task_id="t", agent="manager")
                ).status_code,
                404,
            )
