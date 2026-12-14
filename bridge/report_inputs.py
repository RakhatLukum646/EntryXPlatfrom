"""Дополнительные поля карточек. Данные по рейсам не перезаписывают друг друга в Twenty."""

from datetime import date, datetime, timedelta, timezone
from math import isfinite

CLAIM_TYPES = ["Брак", "Пересорт", "Недостача", "Повреждение в пути", "Ошибка спецификации"]
SOURCES = ["Завод", "Перевозчик", "Логистика", "ENTRYX", "Заказчик"]
FIELDS = {
    "10/6": [
        ("team", "Бригада грузчиков", "text"),
        ("workers", "Грузчиков по заявке", "count"),
        ("hours", "Часов по заявке", "number"),
    ],
    "11/4": [
        ("actual_workers", "Грузчиков по акту", "count"),
        ("actual_hours", "Часов по акту", "number"),
        ("unload", "Итоговая стоимость разгрузки, ₸", "number"),
    ],
    "12/1": [("waybill", "Дата подписи накладных", "date")],
    "13/8": [
        ("paid", "Дата полной оплаты по выписке", "date"),
        ("revenue", "Итоговая сумма поставки, ₸", "number"),
        ("factory_cost", "Итого заводу, ₸", "number"),
        ("transport", "Перевозка по сделке, ₸", "number"),
        ("unload", "Разгрузка по сделке, ₸", "number"),
        ("compensation", "Компенсации и довоз, ₸", "number"),
    ],
    "claim": [
        ("cost", "Потери по рекламации, ₸", "number"),
        ("compensation", "Компенсация и довоз, ₸", "number"),
        ("delay", "Задержка, дней", "count"),
    ],
}


def key(step):
    return step.get("branch") or step.get("id")


def reviews(store, deal_id):
    """Только завершённые сверки этой сделки, если подключён модуль ПТО."""
    with store.lock:
        if not store.db.execute(
            "select 1 from sqlite_master where type='table' and name='pto_run'"
        ).fetchone():
            return []
        return [
            dict(login=row[0], name=f"СмартПТО · {row[1][:10]} · версия {row[2]}")
            for row in store.db.execute(
                "select id,at,version from pto_run where deal_id=? and status='done' "
                "and kind='specification' order by rowid desc",
                (deal_id,),
            )
        ]


def fields(step):
    return [
        dict(key=k, label=label, type="number" if kind == "count" else kind)
        for k, label, kind in FIELDS.get(key(step), [])
    ]


def clean(step, opt, values):
    """Собираем только данные выбранного шага, не принимаем чужие финансовые поля."""
    if opt.get("keep") or key(step) == "10/6" and not opt.get("save"):
        return {}
    data = {}
    for k, label, kind in FIELDS.get(key(step), []):
        item = values.get("metric:" + k)
        raw = str(item if item is not None else "").strip()
        if not raw:
            continue
        try:
            if kind == "date":
                if date.fromisoformat(raw) > datetime.now(timezone(timedelta(hours=5))).date():
                    raise ValueError
                data[k] = raw
            elif kind == "text":
                data[k] = raw[:160]
            else:
                n = float(raw.replace(",", ".").replace(" ", ""))
                if n < 0 or not isfinite(n) or (kind == "count" and not n.is_integer()):
                    raise ValueError
                data[k] = n
        except ValueError as exc:
            raise ValueError("Проверьте поле «" + label + "».") from exc
    if opt.get("then") == "claim":
        category = values.get("claimReason")
        source = values.get("claimSource")
        position = str(values.get("claimPosition") or "").strip()
        review = values.get("claimReview")
        if any((source, category, position, review)):
            if category not in CLAIM_TYPES or source not in SOURCES or not position:
                raise ValueError("Для рекламации укажите позицию, причину и виновное звено.")
            data.update(position=position[:256], source=source, reason=category)
            if review:
                data["review"] = review
    return data


def collected(events):
    """Связь претензии с ответом завода и довозом через идентификатор исходной задачи."""
    claims, deliveries = {}, []
    for e in events:
        if e["kind"] != "response":
            continue
        data = e.get("extra") or {}
        day = e["at"].date().isoformat()
        if "position" in data:
            claims[e["task_id"]] = dict(
                kind="claim",
                key=e["task_id"],
                day=day,
                deal_id=e["deal_id"],
                truck_id=e.get("truck"),
                title=data["position"],
                stage="Разгрузка",
                **data,
            )
        elif e.get("branch") in ("claim", "claim_delivery"):
            claim = claims.get(e.get("origin"))
            if claim:
                claim.update(data)
                if e.get("next_branch") not in ("claim_delivery", "claim_escalate"):
                    claim["resolved"] = day
        elif data:
            deliveries.append(
                dict(
                    kind="delivery",
                    key=e["task_id"],
                    day=day,
                    deal_id=e["deal_id"],
                    truck_id=e.get("truck"),
                    **data,
                )
            )
    return list(claims.values()) + deliveries
