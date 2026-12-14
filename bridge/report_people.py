"""Длительности без внешнего ожидания, нагрузка, скор и вклад бота."""

from collections import defaultdict
from datetime import timedelta

from report_data import (
    BAR_RED,
    BLUE,
    DASH,
    INK,
    PROCESS,
    RED,
    avg,
    counted,
    fmt,
    group_by,
    med,
    million,
    p90,
    pct,
    percent,
    stamp,
    total,
    valid,
    width,
)
from report_money import plan, portfolios, revenue

COMPONENTS = [
    ("Исполнение в срок", "Задачи, закрытые в пределах нормы"),
    ("Скорость реакции", "Время до первого действия после поручения"),
    ("Качество без ошибок", "Без возвратов, рекламаций и переделок"),
    ("Дисциплина данных", "Поля и документы с первого раза"),
    ("Деньги к плану", "Оплаченные сделки к плану за период"),
]


def minutes(hours):
    if hours is None:
        return DASH
    return fmt(hours * 60, " мин") if hours < 1 else fmt(hours, " ч", 1)


def level(score, targets):
    if score is None:
        return "#6B6B6B", "#F1F0ED", DASH
    if not targets.get("score_strong") or not targets.get("score_normal"):
        return BLUE, "#F1F0ED", DASH
    if score >= targets["score_strong"]:
        return "#1E7A3E", "#E4F2E8", "Сильный результат"
    if score >= targets["score_normal"]:
        return "#A15C00", "#FBEFD8", "В норме"
    return RED, "#FBE7E4", "Нужно внимание"


def first_checks(tasks):
    for t in tasks:
        seen = set()
        for e in t["checks"]:
            if e["slot"] not in seen:
                seen.add(e["slot"])
                yield e


def stats(tasks):
    closed = [t for t in tasks if t["closed"]]
    timing = [t for t in closed if t["late"] is not None]
    return dict(
        count=len(closed),
        median=med(t["duration"] for t in closed),
        p90=p90(t["duration"] for t in closed),
        waiting=med(t["reaction"] for t in closed),
        work=med(t["work"] for t in closed),
        reaction=avg(t["reaction"] for t in tasks),
        remind=pct(avg(t["reminder"] for t in tasks)),
        escalated=pct(avg(t["escalated"] for t in tasks)),
        ontime=pct(sum(not t["late"] for t in timing), len(timing)),
        late_days=avg((t["duration"] - t["norm"]) / 24 for t in tasks if t["late"]),
        late_now=sum(bool(t["pending"] and t["late"]) for t in tasks),
    )


def score(s, tasks, login, start, end, manager):
    done = [t for t in tasks if t["closed"] and start <= t["closed"] <= end]
    ontime = pct(avg(not t["late"] for t in done if t["late"] is not None))
    speed = (
        pct(avg(t["reaction"] <= s.reaction_norm for t in done if t["reaction"] is not None))
        if s.reaction_norm
        else None
    )
    claims = {
        c["deal_id"] for c in s.facts["claim"] if start <= stamp(c["day"]) <= end and c["source"] == "ENTRYX"
    }
    quality = pct(
        avg(
            not t["response"]["returned"]
            and t["deal_id"] not in claims
            and not t["response"].get("next_branch")
            for t in done
            if t["response"]
        )
    )
    discipline = pct(avg(e["ok"] for e in first_checks(done)))
    money = None
    if manager:
        paid = [
            r
            for r in s.deals.values()
            if r["manager"] == login and r["stage"] == "OPLACHENO" and r["paid"] and start <= r["paid"] <= end
        ]
        money = pct(revenue(paid) if paid else 0, plan(s, login, start, end))
        if money is not None:
            money = min(money, 100)
    comp = [ontime, speed, quality, discipline, money]
    weights = [30, 20, 15, 10, 25] if manager else [40, 25, 20, 15, 0]
    result = total(v * w if v is not None else None for v, w in zip(comp, weights) if w)
    return (round(result / 100) if result is not None else None), comp, weights


def profile(s, login, role, tasks, m):
    manager = role == "manager"
    value, comp, weights = score(s, tasks, login, s.start, s.now, manager)
    sc, bg, level_name = level(value, s.targets)
    components = [
        dict(
            label=label,
            hint="Не применяется к этой роли" if not w else hint,
            w=fmt(w, "%"),
            val=v if v is not None else DASH,
            barW=width(v),
            col=level(v, s.targets)[0],
        )
        for (label, hint), v, w in zip(COMPONENTS, comp, weights)
    ]
    series = []
    for i in reversed(range(8)):
        end = s.now - timedelta(weeks=i)
        start = (end - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        series.append(score(s, tasks, login, start, end, manager)[0])
    spark = delta = None
    if None not in series:
        spark = " ".join(f"{i * 160 / 7:.1f},{42 - v * 0.38:.1f}" for i, v in enumerate(series))
        delta = f"{series[-1] - series[0]:+} за 8 недель"
    live = [t for t in tasks if t["pending"]]
    late = [t for t in live if t["late"]]
    stuck = [
        dict(
            t=s.deals[t["deal_id"]]["name"] + " · " + t["title"],
            d=minutes(t["duration"]),
            n="норма " + minutes(t["norm"]),
        )
        for t in sorted(late, key=lambda r: -r["duration"])
    ]
    current = [t for t in tasks if s.inside(t["closed"]) or t["pending"]]
    data = stats(current)
    name = s.names[login]
    wait = len(
        {
            t["deal_id"]
            for t in live
            if t["blocking"]
            and s.deals[t["deal_id"]]["active"]
            and t["stage"] == s.deals[t["deal_id"]]["stage"]
        }
    )
    card = dict(
        name=name,
        role=PROCESS["roles"].get(role, {}).get("name", role),
        ini=name[0],
        col=s.colors[login],
        score=value if value is not None else DASH,
        raw=value,
        sc=sc,
        bg=bg,
        level=level_name,
        barW=width(value),
        ring=f"{(value or 0) * 3.267:.1f} 326.7",
        delta=delta or DASH,
        spark=spark or "",
        comps=components,
        closed=data["count"],
        onTime=fmt(data["ontime"], "%"),
        otCol=RED
        if data["ontime"] is not None and data["ontime"] < s.targets.get("tasks_percent", 0)
        else INK,
        react=minutes(data["reaction"]),
        reaction=data["reaction"],
        reactCol=RED if s.reaction_norm and (data["reaction"] or 0) > s.reaction_norm else INK,
        late=len(late) or DASH,
        lateCol=RED if len(late) >= 2 else INK,
        lateW=700 if len(late) >= 2 else 400,
        wait=wait or DASH,
        held=wait,
        remind=fmt(data["remind"], "%"),
        hrs=fmt(data["median"], " ч", 1),
        stuck=stuck,
        hasStuck=bool(stuck),
        noStuck=not stuck and all(t["late"] is not None for t in live),
        hasMoney=manager,
    )
    if manager:
        m = m or {}
        card.update(
            mClosed=million(m.get("cash")),
            mPlan=f"{m['progress']}% плана {million(m['plan'], ' млн')}"
            if m.get("progress") is not None
            else DASH,
            mWip=million(m.get("wip")),
            mWipN=counted(m.get("wipN", 0), "заказ", "заказа", "заказов")
            + (", ещё не оплачен" if m.get("wipN") == 1 else ", ещё не оплачены"),
            mWin=fmt(m.get("win"), "%"),
            mCount=f"{m.get('won', 0)} из {m.get('count', 0)} сделок",
            reasons=m.get("reasons", []),
        )
    return card


def automation(s, tasks, group):
    ids = {t["id"] for t in tasks}
    deals = {t["deal_id"] for t in tasks}
    events = [e for e in s.events if s.inside(e["at"]) and (not group or e["deal_id"] in deals)]
    log = [e for e in s.metrics if s.inside(e["at"]) and (not group or e["task_id"] in ids)]
    responses = [e for e in log if e["kind"] == "response"]
    checks = [e for e in log if e["kind"] == "check"]
    auto = [e for e in events if e["kind"] == "stage" and e["text"].startswith("Бот перевёл")]
    mail = sum(e["kind"] == "mail" for e in events)
    messages = sum(e["kind"] in ("group", "task", "errand") for e in events)
    facts = [f for f in s.period_facts("bot") if not group or f["deal_id"] in deals]
    reactions = valid(f.get("accepted") for f in facts)
    for t in tasks:
        if not t["response"] or not s.inside(t["response"]["at"]):
            continue
        for e in first_checks([t]):
            proposed = e["proposed"]
            if proposed and all(k in t["response"]["fields"] for k in proposed):
                reactions.append(all(str(v) == str(t["response"]["fields"][k]) for k, v in proposed.items()))
    saved = [s.effort.get(f["step"], {}) for f in facts if f["automated"]]
    steps = len(auto) + len(saved)
    # Используем только настроенные нормы. Не подставляем оценку времени из макета.
    for key, quantity in (
        ("stage", len(auto)),
        ("mail", mail),
        ("check", len(checks)),
        ("notification", messages),
    ):
        if key in s.effort:
            saved.extend([s.effort[key]] * quantity)
    hours = total(v.get("minutes") for v in saved)
    money = total(v["minutes"] * v["hourly_rate"] / 60 if "hourly_rate" in v else None for v in saved)
    bot = steps + mail + messages + len(checks)
    human = len(responses)
    return dict(
        steps=steps,
        mail=mail,
        messages=messages,
        docs=len(checks) if checks else DASH,
        accepted=percent(avg(reactions)),
        errors=sum(not e["ok"] for e in checks) if checks else DASH,
        bot=bot,
        human=human,
        total=bot + human,
        single=sum(e["single"] for e in responses),
        botW=width(bot, bot + human),
        humanW=width(human, bot + human),
        percent=percent(bot, bot + human),
        hours="≈ " + fmt(hours / 60, " ч", 1) if hours is not None else DASH,
        savings=money,
        model_cost=total(f.get("model_cost") for f in facts),
    )


def people(s, group):
    tasks = [t for t in s.tasks if (not group or t["role"] == group) and t["done"] != 2]
    current = [t for t in tasks if s.inside(t["closed"]) or t["pending"]]
    data = stats(current)
    money = portfolios(s, s.deals.values())
    all_rows = defaultdict(list)
    for t in tasks:
        all_rows[t["login"], t["role"]].append(t)
    rows, previous = [], []
    offset = timedelta(days=30)
    for (login, role), items in all_rows.items():
        if any(t["pending"] or s.inside(t["closed"]) for t in items):
            rows.append(profile(s, login, role, items, money.get(login)))
            previous.append(score(s, items, login, s.start - offset, s.now - offset, role == "manager")[0])
    rows.sort(key=lambda p: (p["raw"] is None, -(p["raw"] or 0), p["name"]))
    for i, r in enumerate(rows):
        r.update(
            rank=i + 1,
            sel="false" if i else "true",
            rowBg="#FFFFFF" if i else "#EEF2FD",
            edge="transparent" if i else BLUE,
        )
    ranked = sorted([p for p in rows if p["held"]], key=lambda p: -p["held"])
    holders = [
        dict(ini=p["ini"], name=p["name"], col=p["col"], v=p["held"], w=width(p["held"], ranked[0]["held"]))
        for p in ranked
    ]
    scale = 1.5 * s.reaction_norm if s.reaction_norm else max((p["reaction"] or 0 for p in rows), default=0)
    react = [
        dict(
            ini=p["ini"],
            name=p["name"],
            col=p["col"],
            v=p["react"],
            w=width(p["reaction"], scale),
            c=BAR_RED if s.reaction_norm and p["reaction"] > s.reaction_norm else BLUE,
            tc=p["reactCol"],
        )
        for p in sorted(rows, key=lambda p: p["reaction"] or 0)
        if p["reaction"] is not None
    ]
    steps = []
    done = [t for t in current if t["closed"]]
    for key, items in group_by(done, "step").items():
        duration, norm = med(t["duration"] for t in items), med(t["norm"] for t in items)
        if duration is None:
            continue
        late = norm is not None and duration > norm
        steps.append(
            dict(
                label=items[0]["title"],
                duration=duration,
                w=width(duration, 192),
                n=width(norm, 192),
                c=BAR_RED if late else BLUE,
                tc=RED if late else INK,
                med=fmt(duration / 24, " д", 1),
                norm=fmt(norm / 24, " д", 1) if norm else DASH,
            )
        )
    team = avg(r["raw"] for r in rows)
    last = avg(previous)
    delta = f"{round(team) - round(last):+}" if team is not None and last is not None else DASH
    k = dict(
        closed=data["count"],
        onTime=fmt(data["ontime"], "%"),
        late=data["late_now"],
        lateWho=len({t["login"] for t in current if t["pending"] and t["late"]}),
        react=minutes(data["reaction"]),
        score=fmt(team),
    )
    workload = []
    for (login, role), items in all_rows.items():
        absences = [
            (stamp(a["day"]).date(), stamp(a["until"]).date())
            for a in s.facts["absence"]
            if a["login"] == login
        ]
        daily = {}
        for i in range(s.period):
            day = (s.start + timedelta(days=i)).date()
            daily[str(day)] = (
                None
                if any(a <= day <= b for a, b in absences)
                else sum(
                    bool(
                        t["at"]
                        and t["at"].date() <= day
                        and (t["pending"] or t["closed"] and t["closed"].date() > day)
                    )
                    for t in items
                )
            )
        closed = [t for t in items if s.inside(t["closed"])]
        minutes_total = total(s.effort.get(t["step"], {}).get("minutes") for t in closed)
        workload.append(
            dict(
                login=login,
                role=role,
                daily=daily,
                peak=max(valid(daily.values()), default=None),
                hours=minutes_total / 60 if minutes_total is not None else None,
                exceptions=pct(sum(bool(t["branch"]) for t in closed), len(closed)),
            )
        )
    return dict(
        k=k,
        reaction_minutes=fmt(s.targets.get("reaction_minutes")),
        task_target=fmt(s.targets.get("tasks_percent"), "%"),
        rows=rows,
        details=rows,
        react=react,
        holders=holders,
        steps=sorted(steps, key=lambda r: -r["duration"])[:8],
        delta=delta,
        orders=counted(sum(r["active"] for r in s.deals.values()), "заказ", "заказа", "заказов"),
        period_note=f"{s.period} дней, " + (PROCESS["roles"][group]["name"] if group else "все роли"),
        ai=automation(s, tasks, group),
        workload=workload,
        breakdown={
            key: {name: stats(items) for name, items in group_by(current, key).items()}
            for key in ("login", "role", "step")
        },
    )
