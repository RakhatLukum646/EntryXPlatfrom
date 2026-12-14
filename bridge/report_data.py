"""Снимок CRM и журнала моста для всех четырёх разделов. Никаких запросов CRM в цикле."""

import json
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean, median

import report_facts
import report_inputs
from engine import BUSINESS_TZ, PROCESS, STAGES

DASH = "—"
RED, BLUE, INK, AMBER = "#B42318", "#2549D8", "#1A1A1A", "#F79009"
BAR_RED = "#D92D20"
FINALS = ("OPLACHENO", "OTLOZHENA", "OTMENENA")
SALES = [k for k in STAGES if k.startswith("SALES_")]
SUPPLY = [k for k in STAGES if k not in FINALS and k not in SALES]
# Дни по этапам из шкалы «Где сделка теряет время» в предоставленном макете.
DESIGN_STAGES = (
    "DOGOVOR",
    "SVERKA",
    "PODPIS",
    "AVANS_ZAVOD",
    "IZGOTOVLENIE",
    "PODGOTOVKA",
    "V_PUTI",
    "GRANICA",
    "RAZGRUZKA",
    "NAKLADNYE",
    "OZHIDAET_OPLATU",
)
COLORS = [
    "#6E2DD0",
    "#0E7490",
    "#B8327A",
    "#B5470B",
    "#B4124E",
    BLUE,
    "#1B6B8A",
    "#0E6B4B",
    "#3F4A5A",
    "#C23B12",
    "#4D7A12",
    "#9A2E12",
    "#3E5214",
    "#1E5466",
    "#7A2BD6",
]


def stamp(value):
    if value:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return dt.astimezone(BUSINESS_TZ) if dt.tzinfo else dt.replace(tzinfo=BUSINESS_TZ)
        except ValueError:
            return None


def days(a, b):
    return (b.date() - a.date()).days if a and b else None


def elapsed(a, b):
    return (b - a).total_seconds() / 3600 if a and b and b >= a else None


def num(value):
    try:
        n = float(re.sub(r"\s|₸", "", str(value)).replace(",", "."))
        if math.isfinite(n):
            return n
    except ValueError:
        pass


def amount(d):
    a = d.get("amount") or {}
    if isinstance(a, dict) and a.get("currencyCode") in (None, "KZT"):
        micros = num(a.get("amountMicros"))
        if micros is not None and micros > 0:
            return micros / 1e6
    for k in ("customerContractSum", "shipmentCustomerInvoiceSum"):
        if num(d.get(k)) is not None:
            return num(d[k])


def valid(seq):
    return [v for v in seq if v is not None]


def avg(seq):
    v = valid(seq)
    return mean(v) if v else None


def med(seq):
    v = valid(seq)
    return median(v) if v else None


def p90(seq):
    v = sorted(valid(seq))
    return v[math.ceil(0.9 * len(v)) - 1] if v else None


def total(seq):
    v = list(seq)
    return sum(v) if v and None not in v else None


def ratio(a, b):
    return a / b if b and a is not None else None


def pct(a, b=1):
    v = ratio(a, b)
    return round(v * 100) if v is not None else None


def fmt(n, suffix="", digits=0):
    if n is None:
        return DASH
    return f"{n:,.{digits}f}".replace(",", " ").replace(".", ",") + suffix


def percent(a, b=1):
    return fmt(pct(a, b), "%")


def width(a, b=100):
    return f"{min(100, max(0, pct(a, b) or 0))}%"


def million(v, suffix=" млн ₸"):
    return fmt(ratio(v, 1e6), suffix, 1)


def group_by(items, key):
    out = defaultdict(list)
    for item in items:
        out[item.get(key) or DASH].append(item)
    return out


def tile(v, note):
    return dict(v=v if v is not None else DASH, note=note)


def counted(n, one, few, many):
    word = many if 11 <= n % 100 <= 14 else one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many
    return f"{n} {word}"


def history(events, metrics):
    labels = {v["label"]: k for k, v in STAGES.items()}
    stages = []
    for e in events:
        if e["kind"] not in ("stage", "manual"):
            continue
        matches = re.findall("«([^»]+)»", e["text"].split(" — ", 1)[0])
        key = labels.get(matches[-1]) if matches else None
        if key and (not stages or stages[-1][0] != key):
            stages.append((key, e["at"]))
    transitions = [
        (e["stage"], e["at"]) for e in metrics if e["kind"] == "transition" and e["stage"] in STAGES
    ]
    if transitions:
        # Старый журнал с точностью до секунды, новые переходы сохраняют ключ и микросекунды.
        stages = [(k, t) for k, t in stages if t < transitions[0][1].replace(microsecond=0)]
        for key, dt in transitions:
            if not stages or stages[-1][0] != key:
                stages.append((key, dt))
    return stages


def pauses(events, start, end):
    if not start or not end:
        return 0
    paused, since = 0, None
    for e in events:
        if e["kind"] == "wait":
            since = max(start, e["at"])
        elif e["kind"] == "resume" and since:
            paused += elapsed(since, min(end, e["at"])) or 0
            since = None
    return paused + (elapsed(since, end) or 0)


class Snapshot:
    def __init__(self, engine, deals, now, period):
        self.now, self.period = now, period
        self.start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=period - 1)
        self.deals = {r["id"]: dict(r) for r in deals if r.get("stage") in STAGES}
        self.accounts, assigned = {}, {}
        if getattr(engine, "accounts", None):
            with engine.accounts.connect() as db:
                self.accounts = dict(db.execute("select login,name from core_accounts"))
                assigned = dict(db.execute("select task_id,login from core_assignments"))
        store = engine.store
        with store.lock:

            def query(sql):
                cursor = store.db.execute(sql)
                cols = [c[0] for c in cursor.description]
                return [dict(zip(cols, row)) for row in cursor]

            data = query("select t.*,a.at answered,a.label from task t left join answer a on t.id=a.task_id")
            events = query(
                "select deal_id,at,kind,text from event where kind in ('stage','manual','group','task','mail','errand','problem') order by id"
            )
            metrics = query("select * from metric_event order by id")
            trucks = query("select * from truck where composed=1")
            cargo = group_by(query("select * from cargo order by pos"), "truck_id")
            docs = query("select deal_id,kind,at,task_id from doc")
            facts = report_facts.read(store)
        self.facts = group_by(
            [
                f
                for f in facts
                if stamp(f["day"]) <= now and ("deal_id" not in f or f["deal_id"] in self.deals)
            ],
            "kind",
        )
        self.targets = {}
        for row in sorted(self.facts["targets"], key=lambda r: r["day"]):
            self.targets.update(row)
        self.norms = self.targets.get("stage_days", {})
        self.reaction_norm = ratio(self.targets.get("reaction_minutes"), 60)
        self.effort = {r["step"]: r for r in sorted(self.facts["effort"], key=lambda x: x["day"])}
        self.events = [e for e in events if e["deal_id"] in self.deals and stamp(e["at"])]
        self.metrics = [e for e in metrics if e["deal_id"] in self.deals]
        for e in self.events + self.metrics:
            e["at"] = stamp(e["at"])
            if "data" in e:
                e.update(json.loads(e.pop("data")))
        for fact in report_inputs.collected(self.metrics):
            self.facts[fact["kind"]].append(fact)
        activity = group_by(self.metrics, "task_id")
        escalated = {e["source_task"] for e in self.metrics if e["kind"] == "escalation"}
        self.tasks = []
        self.shipments = defaultdict(list)
        self.border_passages = defaultdict(list)
        self.names = dict(self.accounts)
        for t in data:
            if t["deal_id"] not in self.deals:
                continue
            step = json.loads(t["spec"] or "{}")
            log = activity[t["id"]]
            info = {e["kind"]: e for e in log}
            created = info.get("assigned", {})
            if step.get("truck") and t["done"] == 1:
                completed = info.get("closed", {}).get("at") or stamp(t["answered"])
                if completed and step.get("id") == "5/8":
                    self.shipments[step["truck"]].append(completed)
                if completed and step.get("id") == "8/5":
                    self.border_passages[step["truck"]].append(completed)
            if created.get("hidden"):
                continue
            role = PROCESS["roles"].get(t["role"], {})
            login = assigned.get(t["id"]) or created.get("login") or "role:" + t["role"]
            self.names.setdefault(login, role.get("person", DASH))
            at = stamp(t["at"])
            closed = info.get("closed", {}).get("at") or stamp(t["answered"]) if t["done"] == 1 else None
            opened = next((e["at"] for e in log if e["kind"] in ("open", "response", "check")), None)
            start = at
            available = stamp(step.get("_test_opened_on") or step.get("_on"))
            if not available and step.get("available_field"):
                available = stamp(self.deals[t["deal_id"]].get(step["available_field"]))
                if available:
                    available += timedelta(days=step.get("available_days", 0))
            if at and available:
                start = max(at, available)
            end = closed or now
            duration = elapsed(start, end)
            if duration is not None:
                duration = max(0, duration - pauses(log, start, end))
            sid = step.get("id") or step.get("branch") or t["card"]
            norm = elapsed(start, stamp(created.get("due") or t["due"]))
            if not norm:
                norm = self.effort.get(sid, {}).get("sla_hours")
            title = step.get("title") or step.get("task") or created.get("title") or t["card"]
            t.update(
                step=sid,
                truck=step.get("truck"),
                branch=step.get("branch"),
                title=title,
                login=login,
                at=start,
                closed=closed,
                opened=opened,
                duration=duration,
                norm=norm,
                reaction=elapsed(start, opened),
                work=elapsed(opened, closed),
                late=duration > norm if norm is not None and duration is not None else None,
                pending=not t["done"] and (not start or start <= now),
                reminder="reminder" in info if created else None,
                response=info.get("response"),
                checks=[e for e in log if e["kind"] == "check"],
            )
            t["escalated"] = t["id"] in escalated if created else None
            if t["work"] is not None:
                t["work"] = max(0, t["work"] - pauses(log, opened, closed))
            self.tasks.append(t)
        self.task_by_id = {t["id"]: t for t in self.tasks}
        self.docs = [r for r in docs if r["deal_id"] in self.deals]
        self.trucks = []
        trip_facts = {r["truck_id"]: r for r in self.facts["trip"]}
        freight = defaultdict(list)
        for truck in trucks:
            items = cargo[truck["id"]]
            if not items or any(c["deal_id"] not in self.deals for c in items):
                continue
            td = json.loads(truck["data"])
            count = sum(c["doors"] for c in items)
            cost = num(td.get("transportCost"))
            allocated = 0
            for i, c in enumerate(items):
                share = None
                if count and cost is not None:
                    share = round(cost * c["doors"] / count) if i < len(items) - 1 else cost - allocated
                    allocated += share
                freight[c["deal_id"]].append(share)
            truck.update(
                cargo=items,
                count=count,
                cost=cost,
                carrier=td.get("carrierName"),
                extra=trip_facts.get(truck["id"], {}),
            )
            self.trucks.append(truck)
        self._enrich(freight)
        # Одна общая задача погрузки фиксирует отгрузку каждого заказа. Для нескольких фур берём последнюю.
        per_deal = defaultdict(list)
        for truck in self.trucks:
            for item in truck["cargo"]:
                per_deal[item["deal_id"]].append(truck)
        for deal_id, trucks_for_deal in per_deal.items():
            deal = self.deals[deal_id]
            for field, source in (("shipped", self.shipments), ("border", self.border_passages)):
                if field in deal["x"]:
                    continue
                times = [min(source[t["id"]], default=None) for t in trucks_for_deal]
                deal[field] = max(times) if all(times) else None
        self.colors = {login: COLORS[i % len(COLORS)] for i, login in enumerate(sorted(self.names))}

    def inside(self, dt):
        return bool(dt and self.start <= dt <= self.now)

    def period_facts(self, *kinds):
        return [r for k in kinds for r in self.facts[k] if self.inside(stamp(r["day"]))]

    def _enrich(self, freight):
        events = group_by(self.events, "deal_id")
        metrics = group_by(self.metrics, "deal_id")
        tasks = group_by(self.tasks, "deal_id")
        documents = group_by(self.docs, "deal_id")
        extra = group_by(self.facts["delivery"], "deal_id")
        claims = group_by(self.facts["claim"], "deal_id")
        for key, d in self.deals.items():
            x = {}
            for row in sorted(extra[key], key=lambda r: r["day"]):
                x.update(row)
            # Несколько рейсов у сделки. Финальная сумма, подтверждённая бухгалтерией, имеет приоритет.
            by_truck = group_by(extra[key], "truck_id")
            for field in ("workers", "hours", "actual_workers", "actual_hours", "unload"):
                confirmed = [row[field] for row in by_truck.get(DASH, []) if field in row]
                if confirmed:
                    x[field] = confirmed[-1]
                else:
                    cargo_rows = [
                        {k: v for r in records for k, v in r.items()}
                        for truck, records in by_truck.items()
                        if truck != DASH
                    ]
                    if cargo_rows:
                        x[field] = total(r.get(field) for r in cargo_rows)
            if claims[key] and "compensation" not in x:
                x["compensation"] = total(c.get("compensation") for c in claims[key])
            stages = history(events[key], metrics[key])
            entered = dict(stages)
            latest = entered.get(d["stage"])
            if not latest and not stages and d["stage"] == "SALES_NEW":
                latest = stamp(d.get("createdAt"))
                entered["SALES_NEW"] = latest
            steps = {t["step"]: t["closed"] for t in tasks[key] if t["closed"]}
            for t in tasks[key]:
                if (
                    t["step"] == "10/6"
                    and t["response"]
                    and (agreed := num(t["response"]["fields"].get("loadersCost"))) is not None
                ):
                    x.setdefault("agreed", agreed)
            docs = {r["kind"]: stamp(r["at"]) for r in documents[key]}
            manager = d.get("managerLogin") or next(
                (t["login"] for t in reversed(tasks[key]) if t["role"] == "manager"), None
            )
            if manager:
                self.names.setdefault(manager, manager)
            versions = [e for e in metrics[key] if e["kind"] == "plan"]
            outcome = next(
                (e for e in reversed(metrics[key]) if e["kind"] == "outcome" and e["stage"] == d["stage"]), {}
            )
            paid = stamp(x.get("paid")) or steps.get("13/8")
            if not paid and len(stages) > 1:
                paid = entered.get("OPLACHENO")
            signed = stamp(x.get("signed")) or steps.get("1/15")
            waybill = stamp(x.get("waybill")) or steps.get("12/1")
            price = x.get("revenue", amount(d))
            costs = [
                x.get("factory_cost", num(d.get("factoryBillSum"))),
                x.get("transport", total(freight[key]) if freight[key] else num(d.get("transportCost"))),
                x.get("unload"),
                x.get("compensation"),
            ]
            margin = price - sum(costs) if price is not None and None not in costs else None
            age = days(latest, self.now)
            norm = self.norms.get(d["stage"])
            prev = outcome.get("previous") or (stages[-2][0] if len(stages) > 1 else None)
            d["name"] = d.get("name") or key
            d.update(
                x=x,
                manager=manager,
                customer=d.get("customerCompany"),
                price=price,
                stages=stages,
                entered=entered,
                age=age,
                norm=norm,
                versions=versions,
                docs=docs,
                stuck=bool(norm and age is not None and age > norm),
                active=d["stage"] in SUPPLY,
                paid=paid,
                waybill=waybill,
                signed=signed,
                cycle=ratio(elapsed(signed, paid), 24),
                dso=days(waybill, paid),
                deadline=stamp(d.get("contractPaymentDue") or d.get("paymentDue")),
                outcome=outcome,
                category=outcome.get("category"),
                presale=prev in SALES,
                closed_at=paid if d["stage"] == "OPLACHENO" else outcome.get("at") or entered.get(d["stage"]),
                margin=margin,
                costs=costs,
                doors=num(d.get("doorsCount")),
                delivered=stamp(x.get("delivered") or d.get("deliveredDate")) or steps.get("11/4"),
                shipped=stamp(x.get("shipped")) or steps.get("5/8"),
                border=stamp(x.get("border")) or steps.get("8/5"),
            )
            d["finished"] = d["stage"] in FINALS and self.inside(d["closed_at"])
