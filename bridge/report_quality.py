"""Потери на уровне проблемы, сверка на уровне позиции, первая попытка на уровне слота."""

from collections import Counter

from engine import DOC_TYPES
from report_data import (
    AMBER,
    BAR_RED,
    BLUE,
    DASH,
    INK,
    RED,
    avg,
    counted,
    days,
    elapsed,
    fmt,
    group_by,
    million,
    pct,
    percent,
    ratio,
    stamp,
    tile,
    total,
    width,
)
from report_people import first_checks
from report_supply import exceeds, milestones


def counts(labels):
    counter = Counter(labels)
    return [dict(l=key, v=n, w=width(n, max(counter.values()))) for key, n in counter.most_common()]


def loss_bars(issues, key):
    groups = [(k, len(v), total(r.get("cost") for r in v)) for k, v in group_by(issues, key).items()]
    groups.sort(key=lambda row: row[2] or 0, reverse=True)
    return [
        dict(
            l=k,
            v=million(cost, " млн"),
            n=counted(n, "проблема", "проблемы", "проблем"),
            w=width(cost, groups[0][2]),
        )
        for k, n, cost in groups
    ]


def quality(s, group):
    issues = [r for r in s.period_facts("issue", "claim") if not group or r["source"] == group]
    claims = [r for r in issues if r["kind"] == "claim"]
    deal_ids = {r["deal_id"] for r in issues}
    rows = [r for r in s.deals.values() if not group or r["id"] in deal_ids]
    ids = {r["id"] for r in rows}
    delivered = [r for r in rows if s.inside(r["delivered"])]
    otif = []
    for d in delivered:
        deviation = milestones(d)["readyDate"]["variance"]
        full = d["x"].get("full")
        if full is None and "acceptance_act" in d["docs"] and d.get("hasDefect") is not None:
            full = not d["hasDefect"]
        if deviation is not None and full is not None:
            otif.append(deviation <= 0 and full)
    doors = total(d["doors"] for d in delivered)
    lost = total(r.get("cost") for r in issues)
    share = ratio(lost, total(d["price"] for d in rows if d["finished"] and d["stage"] == "OPLACHENO"))
    resolved = sum(bool(r.get("resolved")) for r in issues)
    claim_count = counted(len(claims), "рекламация", "рекламации", "рекламаций")
    close_days = avg(days(stamp(c["day"]), stamp(c.get("resolved"))) for c in claims)
    # Сверка и позиция должны совпадать внутри одной сделки. Повторная
    # рекламация на ту же позицию не добавляет вторую ошибку в знаменатель.
    linked = group_by([c for c in s.facts["claim"] if c.get("review")], "review")
    positions = []
    for r in s.period_facts("position"):
        if r["deal_id"] not in ids:
            continue
        matches = [
            c for c in linked[r["review"]] if c["deal_id"] == r["deal_id"] and c["position"] == r["position"]
        ]
        if matches and not r.get("caught"):
            r = dict(r, caught="missed", cost=total(c.get("cost") for c in matches))
        positions.append(dict(r))
    errors = [r for r in positions if r.get("caught")]
    missed = [r for r in errors if r["caught"] == "missed"]
    missed_cost = total(r.get("cost") for r in missed)
    k = [
        tile(million(lost), "≈ " + fmt(share * 100, "% оборота", 1) if share is not None else DASH),
        tile(
            len(issues) if issues else DASH,
            f"{resolved} решено · {len(issues) - resolved} открыты" if issues else DASH,
        ),
        tile(percent(avg(otif)), "вовремя и в полном составе"),
        tile(
            fmt(ratio(len(claims) * 100, doors), "", 1) if claims else DASH,
            f"{claim_count} · закрытие {fmt(close_days, ' д', 1)}" if claims else DASH,
        ),
        tile(
            percent(len(errors) - len(missed), len(errors)),
            f"до отгрузки · {len(missed)} из {len(errors)} прошли" if errors else DASH,
        ),
    ]
    top = []
    for r in sorted(issues, key=lambda r: r.get("cost", -1), reverse=True)[:6]:
        done = bool(r.get("resolved"))
        top.append(
            dict(
                p=r["title"],
                note=r.get("note", ""),
                deal=s.deals[r["deal_id"]]["name"],
                src=r["source"],
                stage=r["stage"],
                days=fmt(r.get("delay"), " д"),
                loss=million(r.get("cost"), " млн"),
                st="Решено" if done else "Открыто",
                sbg="#E4F2E8" if done else "#FBE7E4",
                sc="#1E7A3E" if done else RED,
            )
        )
    caught = []
    for category in ("bot", "human", "missed"):
        count = sum(r["caught"] == category for r in errors)
        v = f"{count} · {percent(count, len(errors))}" if errors else DASH
        if category == "missed" and count:
            v += " · " + million(missed_cost)
        caught.append(dict(w=width(count, len(errors)), v=v))
    for r in positions:
        r["factory"] = s.deals[r["deal_id"]].get("factory")
    rates = {
        factory: 100 * sum(bool(r.get("caught")) for r in items) / len(items)
        for factory, items in group_by(positions, "factory").items()
    }
    rec = [
        dict(
            l=name,
            v=fmt(rate, "", 1),
            w=width(rate, max(rates.values())),
            c=BAR_RED if exceeds(s, "max_mismatches_per_100", rate) else BLUE,
        )
        for name, rate in rates.items()
    ]
    esc = [e for e in s.metrics if e["kind"] == "escalation" and s.inside(e["at"]) and e["deal_id"] in ids]
    hours = avg(elapsed(e["at"], s.task_by_id.get(e["task_id"], {}).get("closed")) for e in esc)
    checks = [e for e in first_checks(s.tasks) if s.inside(e["at"]) and e["deal_id"] in ids]
    target = s.targets.get("documents_percent")
    docs = []
    for slot, attempts in group_by(checks, "slot").items():
        rate = pct(avg(a["ok"] for a in attempts))
        docs.append(
            dict(
                l=DOC_TYPES.get(slot, slot),
                v=fmt(rate, "%"),
                w=width(rate),
                c=BLUE if not target or rate >= target else AMBER if rate >= target - 15 else BAR_RED,
                tc=RED if target and rate < target - 15 else INK,
            )
        )
    compensation = total(c.get("compensation") for c in claims)
    reviews = group_by([dict(p, ref=(p["deal_id"], p["review"])) for p in positions], "ref")
    attributed = [r for r in errors if r.get("source")]
    decisions = [
        {
            "deal_id": e["deal_id"],
            "reason": e["reason"],
            "at": e["at"].isoformat(),
            "decision": s.task_by_id[e["task_id"]]["label"] if e["task_id"] in s.task_by_id else None,
        }
        for e in esc
    ]
    comparisons = [
        dict(deal_id=e["deal_id"], task_id=e["task_id"], positions=e["positions"])
        for e in s.metrics
        if e["kind"] == "comparison" and e["deal_id"] in ids and s.inside(e["at"])
    ]
    returns = Counter(s.task_by_id[e["task_id"]]["role"] for e in checks if not e["ok"])
    return dict(
        k=k,
        document_target=fmt(target, "%"),
        decisions=decisions,
        comparisons=comparisons,
        review_claims=[c for c in claims if c.get("review")],
        src=loss_bars(issues, "source"),
        types=loss_bars(issues, "reason"),
        top=top,
        rec=rec,
        caught=caught,
        mismatch_count=len(errors) if positions else DASH,
        bill=percent(sum(r["source"] == "Счёт завода" for r in attributed), len(attributed)),
        spec=percent(sum(r["source"] == "Спецификация заказчика" for r in attributed), len(attributed)),
        claim_note=f"{claim_count} по позициям, компенсации {million(compensation)}." if claims else DASH,
        claims=counts(r["reason"] for r in claims),
        guilty=counts(r["source"] for r in claims),
        escalations=len(esc) if esc else DASH,
        resolution=fmt(ratio(hours, 24), " д", 1),
        esc=counts(e["reason"] for e in esc),
        docs=docs,
        returns=dict(returns),
        escalations_per_100=ratio(100 * len(esc), len(rows)) if esc else None,
        mismatch_share=avg(any(r.get("caught") for r in g) for g in reviews.values()),
        missing_fields=avg(
            any(not d.get(k) for k in ("managerLogin", "customerCompany", "factory", "doorsCount"))
            for d in rows
            if d["active"]
        ),
    )
