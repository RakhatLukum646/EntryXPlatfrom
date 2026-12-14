"""Поставки, деньги и воронка. Текущий портфель не зависит от периода закрытия."""

from collections import Counter, defaultdict

from report_data import (
    AMBER,
    BLUE,
    DASH,
    DESIGN_STAGES,
    FINALS,
    INK,
    RED,
    SALES,
    STAGES,
    SUPPLY,
    avg,
    counted,
    days,
    elapsed,
    fmt,
    group_by,
    med,
    million,
    num,
    p90,
    pct,
    percent,
    ratio,
    stamp,
    tile,
    total,
    width,
)
from report_journal import SALES_REASONS

FUNNEL = ("Новая сделка", "Квалификация", "Просчёт", "Сверка", "КП", "Согласование с заказчиком", "Подпись")


def revenue(rows):
    return total(d["price"] for d in rows)


def debt(d):
    price = num(d.get("shipmentCustomerInvoiceSum")) or d["price"]
    advance = num(d.get("customerAdvanceSum")) if d.get("customerAdvancePaid") else 0
    if price is not None and advance is not None:
        return max(
            0,
            price
            - max(0, advance - (num(d.get("advanceCredited")) or 0))
            - (num(d.get("customerPaidSum")) or 0),
        )


def plan(s, login, start=None, end=None):
    start = (start or s.start).date()
    end = (end or s.now).date()
    parts = []
    for p in s.facts["plan"]:
        if p["login"] != login:
            continue
        a, b = stamp(p["day"]).date(), stamp(p["until"]).date()
        overlap = (min(b, end) - max(a, start)).days + 1
        if overlap > 0:
            parts.append(p["amount"] * overlap / ((b - a).days + 1))
    return total(parts)


def summary(rows):
    paid = [d for d in rows if d["stage"] == "OPLACHENO"]
    cash = revenue(paid)
    profit = total(d["margin"] for d in paid)
    return dict(
        count=len(rows),
        won=len(paid),
        cash=cash,
        avg=ratio(cash, len(paid)),
        win=pct(len(paid), len(rows)),
        profit=profit,
        margin=ratio(profit, cash),
        outcomes=dict(Counter(d["stage"] for d in rows)),
    )


def portfolios(s, rows):
    out = {}
    for login, orders in group_by(rows, "manager").items():
        finished = [d for d in orders if d["finished"] and not d["presale"]]
        wip = [d for d in orders if d["active"]]
        p = plan(s, login)
        if not wip and not finished and p is None:
            continue
        result = summary(finished)
        reasons = Counter(d["category"] for d in finished if d["category"])
        out[login] = dict(
            **result,
            plan=p,
            progress=pct(result["cash"], p),
            wipN=len(wip),
            wip=revenue(wip),
            problems=sum(d["stuck"] or bool(d.get("hasDefect")) for d in wip),
            reasons=[dict(r=k, n=n) for k, n in reasons.most_common()],
        )
    return out


def manager_rows(s, rows):
    for login, p in portfolios(s, rows).items():
        name = s.names.get(login, DASH)
        progress = p["progress"]
        good = progress is None or progress >= 100
        yield dict(
            name=name,
            ini=name[0],
            col=s.colors.get(login, BLUE),
            wipN=p["wipN"],
            wip=million(p["wip"], ""),
            won=p["won"],
            closed=million(p["cash"], ""),
            plan=fmt(progress, "%"),
            planW=width(progress),
            planC=BLUE if good else AMBER,
            planT=INK if good else "#A15C00",
            win=f"{p['win']}% · {p['won']} из {p['count']}" if p["count"] else DASH,
            avg=million(p["avg"], " млн"),
            margin=fmt(p["margin"] * 100 if p["margin"] is not None else None, "%", 1),
            prob=p["problems"] or DASH,
        )


def customers(rows):
    for customer, orders in group_by(rows, "customer").items():
        paid = [d for d in orders if d["stage"] == "OPLACHENO" and d["finished"]]
        pending = [d for d in orders if d["stage"] == "OZHIDAET_OPLATU"]
        if not paid and not pending:
            continue
        term = med(num(d.get("paymentDays")) for d in paid + pending)
        dso = avg(d["dso"] for d in paid)
        late = []
        for d in paid:
            if d["deadline"]:
                late.append(days(d["deadline"], d["paid"]) > 0)
            elif d["dso"] is not None and num(d.get("paymentDays")) is not None:
                late.append(d["dso"] > num(d["paymentDays"]))
        yield dict(
            name=customer,
            now=million(total(debt(d) for d in pending), " млн"),
            term=fmt(term, " д"),
            dso=fmt(dso, " д"),
            late=percent(avg(late)),
            c=RED if term is not None and (dso or 0) > term else INK,
        )


def stage_times(s, rows):
    times = defaultdict(list)
    for d in rows:
        for (stage, at), (_, end) in zip(d["stages"], d["stages"][1:]):
            if s.inside(end) and end >= at:
                times[stage].append(elapsed(at, end) / 24)
    return times


def deals(s, group):
    rows = [r for r in s.deals.values() if not group or r["manager"] == group]
    active = [r for r in rows if r["active"]]
    pending = [r for r in active if r["stage"] == "OZHIDAET_OPLATU"]
    finished = [r for r in rows if r["finished"] and not r["presale"]]
    paid, deferred, cancelled = [[d for d in finished if d["stage"] == key] for key in FINALS]
    p = summary(finished)
    cash = revenue(active)
    cycle = avg(d["cycle"] for d in paid)
    age = avg(days(d["waybill"], s.now) for d in pending)
    k = [
        tile(len(active), million(cash)),
        tile(
            million(p["cash"]),
            counted(len(paid), "сделка", "сделки", "сделок") + f" · средний чек {million(p['avg'], ' млн')}",
        ),
        tile(
            million(total(debt(d) for d in pending)),
            counted(len(pending), "сделка", "сделки", "сделок") + f" · {fmt(age, ' д')} с подписи накладных",
        ),
        tile(
            "меньше дня" if cycle is not None and cycle < 1 else fmt(cycle, " д"),
            "от спецификации до оплаты · норма " + fmt(s.targets.get("cycle_days")),
        ),
        tile(fmt(p["win"], "%"), f"{len(paid)} из {len(finished)} закрытых сделок"),
        tile(
            fmt(p["margin"] * 100 if p["margin"] is not None else None, "%", 1),
            "≈ " + million(p["profit"]) + " за период" if p["profit"] is not None else DASH,
        ),
    ]
    by_stage = group_by(active, "stage")
    peak = max(map(len, by_stage.values()), default=0)
    stages, lose = [], []
    times = stage_times(s, rows)
    for key in SUPPLY:
        orders = by_stage[key]
        optional = key in ("AVANS_ZAVOD", "GRANICA")
        stages.append(
            dict(
                label=STAGES[key]["label"],
                note="если нужно" if optional else "",
                n=len(orders),
                w=width(len(orders), peak),
                c="#8FB0EE" if optional else BLUE,
                sum=million(revenue(orders), " млн"),
            )
        )
        if key not in DESIGN_STAGES and key not in s.norms:
            continue
        norm = s.norms.get(key)
        v = med(times[key])
        dev = pct(v - norm, norm) if norm and v is not None else None
        lose.append(
            dict(
                label="Граница" if key == "GRANICA" else STAGES[key]["label"],
                med=fmt(v, "", 1 if v and v % 1 else 0),
                norm=fmt(norm, " д"),
                negW=width(-(dev or 0)),
                posW=width(dev),
                dev=f"{dev:+}%" if dev else DASH if dev is None else "0%",
                tc=RED if (dev or 0) > 0 else "#1E7A3E" if dev else "#6B6B6B",
            )
        )
    stuck = [
        dict(
            t=d["name"],
            stage=STAGES[d["stage"]]["label"],
            who=s.names.get(d["manager"], DASH),
            d=f"{d['age']} д / норма {d['norm']}",
            sum=million(d["price"]),
        )
        for d in sorted(active, key=lambda r: r["age"] or 0, reverse=True)
        if d["stuck"]
    ]
    ages = []
    for low, high in [(0, 7), (8, 30), (31, float("inf"))]:
        bucket = [d for d in active if d["age"] is not None and low <= d["age"] <= high]
        ages.append(dict(v=million(revenue(bucket)), w=width(revenue(bucket), cash)))
    outcomes = [
        dict(v=f"{len(b)} · {million(revenue(b))}", w=width(len(b), len(finished)))
        for b in (paid, deferred, cancelled)
    ]
    by_reason = group_by(deferred + cancelled, "category")
    ordered = sorted(by_reason.items(), key=lambda item: revenue(item[1]) or 0, reverse=True)[:5]
    reasons = [
        dict(
            r=name,
            n=counted(len(b), "сделка", "сделки", "сделок"),
            sum=million(revenue(b), " млн"),
            w=width(revenue(b), revenue(ordered[0][1])),
        )
        for name, b in ordered
    ]
    upcoming = sorted(
        (r for r in rows if r["stage"] == "OTLOZHENA" and r["outcome"].get("day")),
        key=lambda r: r["outcome"]["day"],
    )
    next_return = DASH
    if upcoming:
        first = upcoming[0]
        info = first["outcome"]
        next_return = f"{first['name']}, {stamp(info['day']):%d.%m.%Y}, {s.names.get(info['owner'], DASH)}"
    cohort = [d for d in rows if s.inside(d["entered"].get("SALES_NEW"))]
    funnel = []
    for key, label in zip(SALES, FUNNEL):
        count = sum(key in d["entered"] for d in cohort)
        conv = percent(count, funnel[-1]["v"]) if funnel else ""
        funnel.append(dict(label=label, v=count, w=width(count, len(cohort)), conv=conv))
    losses = Counter(d["category"] for d in rows if d["presale"] and d["finished"])
    conversion = {}
    for dimension in ("manager", "customer"):
        conversion[dimension] = {}
        for name, items in group_by(cohort, dimension).items():
            won = [r for r in items if r.get("salesSigned") or any(key in r["entered"] for key in SUPPLY)]
            lost = [r for r in items if r["presale"] and r["stage"] == "OTMENENA"]
            conversion[dimension][name] = dict(
                won=len(won),
                lost=len(lost),
                win=pct(len(won), len(won) + len(lost)),
                avg=avg(r["price"] for r in won),
            )
    balances = [
        dict(id=d["id"], amount=debt(d), age=days(d["waybill"], s.now), customer=d["customer"])
        for d in pending
    ]
    margins = [
        dict(
            id=d["id"],
            price=d["price"],
            costs=d["costs"],
            margin=d["margin"],
            plan_percent=num(d.get("salesMargin")),
            actual_percent=pct(d["margin"], d["price"]),
        )
        for d in paid
    ]
    return dict(
        k=k,
        conversion=conversion,
        balances=balances,
        margins=margins,
        stages=stages,
        stuck=stuck,
        lose=lose,
        reasons=reasons,
        managers=list(manager_rows(s, rows)),
        debt=list(customers(rows)),
        funnel=funnel,
        total=million(cash),
        ages=ages,
        finished=f"{len(finished)} сделок",
        outcomes=outcomes,
        lost=million(revenue(deferred + cancelled)),
        next_return=next_return,
        losses=[losses[r] if losses else DASH for r in SALES_REASONS],
        breakdown={
            key: {name: summary(g) for name, g in group_by(finished, key).items()}
            for key in ("manager", "customer", "factory")
        },
        stage_days={key: dict(median=med(v), p90=p90(v)) for key, v in times.items()},
        cycle_days=dict(median=med(d["cycle"] for d in paid), p90=p90(d["cycle"] for d in paid)),
    )
