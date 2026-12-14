"""Фура учитывается один раз, даже если везёт заказы нескольких ЖК."""

from collections import Counter, defaultdict

from report_data import (
    AMBER,
    BAR_RED,
    BLUE,
    DASH,
    INK,
    RED,
    avg,
    days,
    fmt,
    group_by,
    med,
    million,
    num,
    pct,
    percent,
    ratio,
    stamp,
    tile,
    total,
    valid,
    width,
)


def city(d):
    if d["x"].get("city"):
        return d["x"]["city"]
    address = str(d.get("pickupAddress") or d.get("transportRoute") or "").lower()
    return next((name for name in ("Белгород", "Йошкар-Ола") if name.lower() in address), DASH)


def joined(values):
    return " + ".join(dict.fromkeys(v for v in values if v and v != DASH)) or DASH


def trips(s):
    result = []
    for t in s.trucks:
        orders = [s.deals[c["deal_id"]] for c in t["cargo"]]
        extra = t["extra"]
        shipped = min(s.shipments[t["id"]], default=None)
        at = stamp(extra.get("day")) or shipped
        if not s.inside(at):
            continue
        delivered = stamp(extra.get("arrival"))
        if not delivered and all(d["delivered"] for d in orders):
            delivered = max(d["delivered"] for d in orders)
        deadlines = [stamp(c.get("ready") or d.get("readyDate")) for c, d in zip(t["cargo"], orders)]
        late = days(max(deadlines), delivered) > 0 if delivered and all(deadlines) else None
        result.append(
            dict(
                t,
                at=at,
                orders=orders,
                route=extra.get("direction") or joined(city(d) for d in orders),
                duration=days(at, delivered),
                border=extra.get("border_days"),
                late=late,
                factories=joined(d.get("factory") for d in orders),
                fill=ratio(t["count"], t["capacity"]),
            )
        )
    return sorted(result, key=lambda t: t["at"], reverse=True)


def unit(items):
    return ratio(total(t["cost"] for t in items), sum(t["count"] for t in items))


def routes(items):
    for title, rows in group_by(items, "route").items():
        costs = valid(t["cost"] for t in rows)
        limits = f"от {million(min(costs), '')} до {million(max(costs))}" if costs else DASH
        yield dict(
            title=title + " · " + joined(t["factories"] for t in rows),
            avg=million(avg(costs), ""),
            range=f"{len(rows)} рейсов · {limits}",
            door=fmt(unit(rows), " ₸"),
            days=fmt(avg(t["duration"] for t in rows), " д"),
            border=fmt(avg(t["border"] for t in rows), " д", 1),
        )


def milestones(d):
    values = {}
    for field, actual in [
        ("productionDue", "ready"),
        ("borderDate", "border"),
        ("readyDate", "delivered"),
        ("paymentDue", "paid"),
    ]:
        dates = [stamp(v["values"].get(field)) for v in d["versions"]]
        dates = valid(dates) or valid([stamp(d.get(field))])
        fact = stamp(d["x"].get("ready")) if actual == "ready" else d[actual]
        changes = [days(a, b) for a, b in zip(dates, dates[1:]) if a != b]
        values[field] = dict(
            initial=dates[0].date().isoformat() if dates else None,
            last=dates[-1].date().isoformat() if dates else None,
            actual=fact.date().isoformat() if fact else None,
            variance=days(dates[0], fact) if dates else None,
            changes=changes,
        )
    return values


def exceeds(s, target, value):
    limit = s.targets.get(target)
    return value is not None and limit is not None and value > limit


def reliability(s, orders):
    claims = s.period_facts("claim")
    for factory, rows in group_by(orders, "factory").items():
        ids = {d["id"] for d in rows}
        shifts = [n for d in rows for n in milestones(d)["productionDue"]["changes"]]
        hours = avg(d["x"].get("reply_hours") for d in rows)
        inv = avg(d["x"].get("invoice_error") for d in rows)
        defects = sum(c["reason"] == "Брак" and c["deal_id"] in ids for c in claims)
        rate = ratio(defects * 100, total(d["doors"] for d in rows)) if claims else None
        timely = avg(d["timely"] for d in rows)
        yield dict(
            name=factory,
            city=joined(city(d) for d in rows),
            orders=len(rows),
            ot=percent(timely),
            otW=width(timely, 1),
            otc=AMBER if timely is not None and timely * 100 < s.targets.get("shipment_percent", 0) else BLUE,
            shifts=fmt(len(shifts) / len(rows), "", 1) if all(d["versions"] for d in rows) else DASH,
            shift=fmt(avg(shifts), " д"),
            ans=fmt(hours, " ч"),
            ansC=RED if exceeds(s, "max_reply_hours", hours) else INK,
            inv=percent(inv),
            invC=RED if exceeds(s, "max_invoice_error_percent", pct(inv)) else INK,
            **{"def": fmt(rate, "", 1), "defC": RED if exceeds(s, "max_defects_per_100", rate) else INK},
        )


def unloading(d, norm):
    x = d["x"]
    price = ratio(x.get("unload"), d["doors"])
    confirmed = x.get("confirmed", "acceptance_act" in d["docs"] and "storage_video" in d["docs"])
    missing = x.get("unload") if not confirmed else None
    fewer = (
        x.get("workers") is not None
        and x.get("actual_workers") is not None
        and x["workers"] > x["actual_workers"]
    )
    agreed = x.get("agreed", num(d.get("loadersCost")))
    growth = ratio(x.get("unload"), agreed)
    return dict(
        obj=d["name"],
        team=x.get("team", DASH),
        doors=fmt(d["doors"]),
        price=fmt(price, " ₸"),
        pc=RED if norm and (price or 0) > norm else INK,
        people=fmt(x.get("workers")) + " / " + fmt(x.get("actual_workers")),
        ppc=RED if fewer else INK,
        ppw=700 if fewer else 400,
        noDoc=fmt(ratio(missing, 1000), " тыс ₸"),
        nc=RED if missing else INK,
        ncw=700 if missing else 400,
        unconfirmed=missing,
        hours=x.get("hours"),
        actual_hours=x.get("actual_hours"),
        growth=growth - 1 if growth is not None else None,
    )


def logistics(s, group):
    items = [t for t in trips(s) if not group or t["route"] == group]
    ids = {d["id"] for t in items for d in t["orders"]}
    rows = [d for d in s.deals.values() if not group or d["id"] in ids or city(d) == group]
    orders = [d for d in rows if s.inside(d["shipped"]) or d["id"] in ids]
    for d in orders:
        deadline = stamp(milestones(d)["productionDue"]["initial"] or d.get("factoryReadyDate"))
        d["timely"] = days(deadline, d["shipped"]) <= 0 if deadline and d["shipped"] else None
    timely = valid(d["timely"] for d in orders)
    delivered = [d for d in rows if s.inside(d["delivered"])]
    actual = [d for d in delivered if d["x"].get("unload") is not None]
    cost = total(d["x"]["unload"] for d in actual)
    per_door = ratio(cost, total(d["doors"] for d in actual))
    norm = s.targets.get("unload_per_door")
    dev = pct(per_door - norm, norm) if norm and per_door is not None else None
    shipping = ratio(total(t["cost"] for t in items), total(d["price"] for d in orders))
    k = [
        tile(
            len(items),
            " · ".join(f"{n} {key}" for key, n in Counter(t["route"] for t in items).items()) or DASH,
        ),
        tile(
            fmt(unit(items), " ₸"),
            fmt(shipping * 100, "%", 1) + " от цены поставки" if shipping is not None else DASH,
        ),
        tile(
            percent(avg(timely)),
            f"{sum(timely)} из {len(timely)} заказов · цель " + fmt(s.targets.get("shipment_percent"), "%"),
        ),
        tile(
            fmt(med(t["duration"] for t in items)),
            "медиана · из них граница " + fmt(avg(t["border"] for t in items), " д", 1),
        ),
        tile(
            fmt(per_door, " ₸"),
            "норма " + fmt(norm, " ₸") + " · " + (f"{dev:+}%" if dev is not None else DASH),
        ),
    ]
    carriers = []
    by_carrier = group_by(items, "carrier")
    for name, v in sorted(by_carrier.items(), key=lambda row: -len(row[1])):
        late = valid(t["late"] for t in v)
        bad = exceeds(s, "max_late_percent", pct(avg(late)))
        carriers.append(
            dict(
                name=name,
                n=len(v),
                w=width(len(v), max(map(len, by_carrier.values()))),
                price=million(avg(t["cost"] for t in v), ""),
                late=f"{sum(late)} из {len(late)}" if late else DASH,
                lc=RED if bad else INK,
                lw=700 if bad else 400,
            )
        )
    by_factory = defaultdict(set)
    for t in items:
        for d in t["orders"]:
            by_factory[d.get("factory") or DASH].add(t["id"])
    factories = []
    for name, truck_ids in sorted(by_factory.items(), key=lambda item: -len(item[1])):
        v = [d for d in orders if (d.get("factory") or DASH) == name]
        paid = total(d["x"].get("factory_paid") for d in v)
        factories.append(
            dict(
                name=name,
                city=joined(city(d) for d in v),
                n=len(truck_ids),
                paid=million(paid) + " за двери" if paid is not None else DASH,
                w=width(len(truck_ids), max(map(len, by_factory.values()))),
            )
        )
    load_target = s.targets.get("min_load_percent")
    loads = []
    for t in items[:5]:
        low = t["fill"] is not None and t["fill"] * 100 < (load_target or 0)
        loads.append(
            dict(
                t=f"Рейс {t['at']:%d.%m}" + (" · сборный" if len(t["cargo"]) > 1 else ""),
                route=t["factories"] + " → " + joined(d["name"] for d in t["orders"]),
                v=f"{t['count']} / {t['capacity']}",
                w=width(t["fill"], 1),
                c=BAR_RED if low else BLUE,
                tc=RED if low else INK,
            )
        )
    capacities = sorted(set(t["capacity"] for t in items))
    low = [t for t in items if t["fill"] is not None and t["fill"] * 100 < (load_target or 0)]
    waste = total((1 - t["fill"]) * t["cost"] if t["cost"] is not None else None for t in low)
    note = f"В среднем {fmt(avg(t['count'] for t in items))} дверей на фуру ({percent(avg(t['fill'] for t in items))}). "
    note += f"Рейсов с загрузкой меньше {fmt(load_target, '%')} — {len(low) if load_target else DASH}."
    if waste is not None:
        note += f" Это ≈ {million(waste)} оплаты за пустое место."
    unload = [unloading(d, norm) for d in delivered]
    return dict(
        k=k,
        carriers=carriers,
        routes=list(routes(items)),
        factories=factories,
        loads=loads,
        capacity=" / ".join(map(str, capacities)) or DASH,
        load_note=note if items else DASH,
        rel=list(reliability(s, orders)),
        unload=unload,
        norm=fmt(norm, " ₸"),
        unconfirmed_share=ratio(sum(u["unconfirmed"] or 0 for u in unload), cost),
        milestones={d["id"]: milestones(d) for d in rows},
    )
