"""Versioned checks for the customer contract. Only authenticated task owners can record decisions."""

import os, re, json, hashlib, base64, threading
from datetime import datetime, timezone

referral_lock = threading.RLock()
from decimal import Decimal as D
from pathlib import Path
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from delivery_docs import contract_values, total

LABELS = [
    "Сроки совпадают",
    "График реален",
    "Только наш объём",
    "Ответственность",
    "Комплект документов",
    "Подписи",
    "Суммы сходятся",
    "Количество и состав",
    "Наша ТОО и реквизиты",
    "Номер договора",
    "Согласованная редакция",
]
RIGHTS = {"П7/1": [2], "П7/5": [1, 2, 3, 4, 5, 9, 10]}
SLOTS = {
    "П7/1": ["sales_contract_draft", "sales_spec_draft"],
    "П7/5": ["sales_our_signed"],
    "П7/6": ["contract", "spec"],
}
DATES = r"(?<!\d)(?:\d{1,2}[./]\d{1,2}[./]\d{4}|«?\d{1,2}»?\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+\d{4})(?!\d)"


def date_label(value):
    from doc_check import parse_day
    parts = re.findall(r'\d+|[а-я]+', value, re.I)
    parsed = parse_day(*parts) if len(parts) == 3 else None
    return parsed.strftime('%d.%m.%Y') if parsed else ''


def digest(x):
    return hashlib.sha256(
        json.dumps(x, sort_keys=True, default=str, ensure_ascii=False).encode()
    ).hexdigest()


def norm(x):
    return re.sub(r"[^\w]", "", str(x).lower().replace("ё", "е"))


def num(x):
    return D(re.sub(r"\s+", "", str(x)).replace(",", "."))


def contract_advance(text, amount):
    from doc_check import ADVANCE_SUM, PERCENT, advance_terms

    terms = advance_terms(text)
    stated = next((match.group(2) for line in terms if (match := ADVANCE_SUM.search(line))), None)
    percentage = next((match.group(1) for line in terms if (match := PERCENT.search(line))), None)
    if stated is not None:
        return num(stated)
    if amount is not None and percentage is not None and 0 <= num(percentage) <= 100:
        return num(amount) * num(percentage) / 100
    return None


def cash(x):
    return (
        f"{num(x):,.2f} ₸".replace(",", " ").replace(".", ",")
        if x is not None
        else "не найдено"
    )


def find(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m[1].strip() if m else ""


def facts(text):
    from doc_check import advance_terms, contract_facts

    fields = contract_values(text)

    def pick(rx):
        return find(rx, text)

    fields.update(
        date=date_label(pick(r"договор[^\n]{0,100}?\bот\s*(" + DATES + ")")
                        or pick(r"(?m)^(?![^\n]*(?:поставк|действует|изготовлен))[^\n]{0,70}?(" + DATES + ")")),
        expires=date_label(pick(r"(?:действует до|срок действия[^\n]{0,45}?до)\s*(" + DATES + ")")),
        days=pick(
            r"(?:срок\s+)?поставк[аи][^\n\d]{0,38}(\d{1,3})\s*(?:\([^)]*\)\s*)?(?:календ|рабоч|дн|день)"
        ),
        advance=pick(r"(?:аванс|предоплат)\w*[^%\n]{0,36}?(\d+(?:[.,]\d+)?)\s*%")
        if advance_terms(text)
        else "",
        vat=pick(r"ндс\s*[:—-]?\s*(\d+(?:[.,]\d+)?\s*%)"),
        object=pick(r"объект\s*[:—-]\s*([^\n]+)"),
        type=pick(r"договор\s+([^№\n]+)"),
        paymentDays=contract_facts(text, None).get("prefill", {}).get("paymentDays")
        or pick(r"(?:остат\w+|оплат\w+)[^\n\d]{0,35}(\d+)\s*(?:рабоч|календ|дн)"),
        buyerBin=pick(r"(?:покупатель|заказчик)[^\n]{0,125}бин\s*[:№]?\s*(\d{12})"),
        buyer=pick(r"(?:покупатель|заказчик)\s*[:—-]?\s*(ТОО[^\n,;]+)"),
        supplier=pick(
            r"(?:поставщик|подрядчик)\s*[:—-]?\s*(ТОО[^\n,;]+?)(?=\s+(?:и\s+)?(?:покупатель|заказчик|бин|в лице|именуем\w*)\b|[\n,;]|$)"
        ),
    )
    return fields


def org(name):
    return re.sub(r"^тоо", "", norm(name or ""))


def supplier_block(text):
    # Never use the customer's bank details to validate our supplier.
    m = re.search(r"(?i)\b(?:поставщик|подрядчик)\s*[:—-]?\s*ТОО\b", text)
    if not m:
        return ""
    return re.split(
        r"(?im)\b(?:покупатель|заказчик)\s*[:—-]?\s*ТОО\b|^\s*\d+[.)]\s",
        text[m.start() :],
    )[0]


def requisites(text):
    block = supplier_block(text)
    return {
        k: v
        for k, rx in {
            "bin": r"\bБИН\s*[:№]?\s*(\d{12})\b",
            "bank": r"\bБанк\s*[:—-]\s*([^\n,;]+)",
            "iban": r"\b(KZ[A-Z0-9]{18})\b",
            "bic": r"\bБИК\s*[:№]?\s*([A-Z0-9]{8}(?:[A-Z0-9]{3})?)\b",
        }.items()
        if (v := find(rx, block))
    }


def reference(book, company):
    from engine import PROCESS

    rec = book.latest("org:" + org(company), "p7_reference")
    if rec:
        return rec["values"], "Справочник CRM · " + rec["at"][:10]
    for k, v in (PROCESS.get("requisites") or {}).items():
        if org(k) == org(company) and v:
            data = requisites("Поставщик ТОО " + k + "\n" + v)
            if data.get("bin") and data.get("bank"):
                return data, "Реквизиты процесса CRM"
    return {}, ""


def transit(book, deal):
    from engine import PROCESS
    from datetime import date
    import math

    factory = norm(deal.get("factory") or "")
    route = norm(deal.get("transportRoute") or "")
    address = norm(deal.get("objectAddress") or "")
    for field in ("deliveryDays", "salesDeliveryDays"):
        if deal.get(field):
            return deal[field], "Срок из сделки"
    if (
        factory
        and (route or address)
        and book.store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='truck'"
        ).fetchone()
    ):
        trips = {}
        history = {
            r["id"]: r
            for r in book.crm.list("opportunities")
            if r["id"] != deal["id"]
            and not re.search(r"тест|учебн|test\b", r.get("name") or "", re.I)
        }
        for tid, start, payload in book.store.db.execute(
            "SELECT id,load_date,data FROM truck WHERE composed=1 AND load_date IS NOT NULL"
        ):
            for stop in (json.loads(payload or "{}") or {}).get("stops", []):
                past = history.get(stop.get("deal"))
                if not past or norm(past.get("factory") or "") != factory:
                    continue
                if not (
                    (route and route == norm(past.get("transportRoute") or ""))
                    or (
                        address
                        and address
                        == norm(stop.get("address") or past.get("objectAddress") or "")
                    )
                ):
                    continue
                try:
                    end = date.fromisoformat(str(past.get("deliveredDate"))[:10])
                    days = (end - date.fromisoformat(start[:10])).days
                except ValueError:
                    continue
                if days > 0 and end <= date.today():
                    trips[tid] = days
        if trips:
            return (
                math.ceil(sum(trips.values()) / len(trips)),
                f"Среднее по направлению · рейсов {len(trips)} · погрузка → акт, округлено вверх",
            )
    configured = json.loads(os.getenv("P7_TRANSIT_DAYS", "{}")).get(
        str(deal.get("factory"))
    )
    if configured:
        return configured, "Настройка завода"
    return PROCESS.get("transit_days"), "Норматив CRM · нет истории по направлению"


def report(
    contract,
    spec,
    deal,
    calc,
    offer,
    step,
    fields,
    approved="",
    attachments="",
    signatures=None,
):
    c = contract.replace("\xa0", " ")
    s = spec.replace("\xa0", " ")
    f = facts(c)
    rows = []
    if not f["date"]:
        f["date"] = find(r"(\d{1,2}\s+[а-я]+\s+20\d\d)\s*г", c)
    f["supplierDetails"] = requisites(c)
    f["partyDetails"] = [
        v.strip()
        for v in c.splitlines()
        if re.search(r"\b(?:БИН|БИК|ИИК|банк)\b", v, re.I)
    ]
    f["annexes"] = sorted(set(re.findall(r"приложени\w*\s*№?\s*(\d+)", c, re.I)))
    f["positions"] = []
    for l in s.splitlines():
        m = re.match(
            r"(.+?)\s*[-—|]?\s+(\d+)\s*шт\.?\s*(?:[×x*|]\s*([\d ,.\xa0]+))?", l, re.I
        )
        if m:
            price = m[3] and m[3].strip().rstrip(".")
            f["positions"].append(
                dict(
                    name=m[1],
                    quantity=m[2],
                    price=price,
                    amount=str(num(price) * num(m[2]))
                    if price and re.fullmatch(r"\d[\d ]*(?:[.,]\d+)?", price)
                    else None,
                    quote=l[:350],
                )
            )
    f["evidence"] = {
        k: next(
            (
                f"Договор, строка {n} · {l[:350]}"
                for n, l in enumerate(c.splitlines(), 1)
                if str(v) in l
            ),
            "Не найдено",
        )
        for k, v in f.items()
        if isinstance(v, str) and v
    }

    def row(i, state, msg, quotes=()):
        rows.append(
            dict(
                n=i,
                title=LABELS[i - 1],
                state=state,
                reason=msg,
                quotes=list(dict.fromkeys(quotes))[:40],
            )
        )

    def lines(rx, *texts):
        return [
            f"{name}, строка {n} · {line.strip()[:400]}"
            for name, txt in texts
            for n, line in enumerate(txt.splitlines(), 1)
            if re.search(rx, line, re.I)
        ]

    src = [("Договор", c), ("Спецификация", s), ("Приложения", attachments)]
    dates = lines(r"начал|окончан|поставк|блок|до\s+" + DATES, *src)
    valid = [
        l
        for l in dates
        if re.search(DATES, l, re.I)
    ]
    groups = {}
    for l in valid:
        key = "начало" if "начал" in l.lower() else "окончание"
        dates_in_line = re.sub(r"договор[^\n]{0,100}?\bот\s*" + DATES, "", l, flags=re.I)
        groups.setdefault(key, []).extend(filter(None, map(date_label, re.findall(DATES, dates_in_line, re.I))))
    mismatch = any(len(set(v)) > 1 for v in groups.values())
    row(
        1,
        "red"
        if mismatch
        else "green"
        if any(len(v) > 1 for v in groups.values())
        else "yellow",
        "Даты отличаются"
        if mismatch
        else " · ".join(dict.fromkeys(sum(groups.values(), [])))
        or "Нет дат для сверки",
        valid,
    )
    lead = deal.get("salesFactoryLeadDays")
    transit = deal.get("deliveryDays") or deal.get("salesDeliveryDays")
    if lead and transit and f["days"]:
        spare = int(f["days"]) - int(lead) - int(transit)
        row(
            2,
            "red" if spare < 0 else "yellow" if spare < 5 else "green",
            f"Завод {lead} дн. + доставка {transit} дн. = {int(lead) + int(transit)} дн. По договору {f['days']} дн."
            + (" " + deal["transitSource"] if deal.get("transitSource") else ""),
            dates,
        )
    else:
        row(2, "yellow", "Не найден срок завода, доставки или договора", dates)
    foreign = lines(r"окн[аоу]|окон|пвх|балкон|витраж|фасад|сантехник", src[1])
    items = lines(r"двер|зам[ок]|монтаж|шт\.?", src[1])
    row(
        3,
        "red" if foreign else "green" if items else "yellow",
        "Чужой объём"
        if foreign
        else "Позиции спецификации"
        if items
        else "Нет читаемых позиций",
        foreign or items,
    )
    amount = f.get("customerContractSum") or total(c, {})
    sanctions = lines(r"пен[яию]|штраф|неустойк", src[0])
    losses = []
    bad = False
    for l in sanctions:
        rates = re.findall(r"(\d+(?:[.,]\d+)?)\s*%", l)
        limit = find(
            r"(?:не более|не выше|не превыша\w*|предел)\D{0,16}(\d+(?:[.,]\d+)?)\s*%", l
        )
        bad |= not limit or bool(
            re.search(r"(?:сумм|стоимост|цен)\w*\s+(?:всего\s+)?договора", l, re.I)
        )
        losses.append(
            (
                "За день " + cash(num(amount) * num(rates[0]) / 100)
                if rates and amount
                else "Ставка не определена"
            )
            + (
                " · предел " + limit + "% = " + cash(num(amount) * num(limit) / 100)
                if limit and amount
                else " · предел не найден"
            )
        )
    row(
        4,
        "red" if bad else "green" if losses else "yellow",
        "; ".join(losses) or "Санкции не найдены",
        sanctions,
    )
    refs = set(re.findall(r"приложени\w*\s*№?\s*(\d+)", c, re.I))
    attached = set(
        re.findall(r"приложени\w*\s*№?\s*(\d+)", s + "\n" + attachments, re.I)
    ) | ({"1"} if s else set())
    missing = refs - attached
    banks = lines(r"БИН|ИИК|банк|БИК", *src[:1])
    complete = all(
        len(re.findall(rx, c, re.I)) >= 2
        for rx in (r"БИН\D{0,5}\d{12}", r"KZ\w{18}", r"банк")
    )
    row(
        5,
        "red" if missing else "green" if complete else "yellow",
        "Не загружены приложения " + ", ".join(sorted(missing))
        if missing
        else "Реквизиты обеих сторон"
        if complete
        else "Проверьте реквизиты сторон",
        banks,
    )
    signed = step in ("П7/5", "П7/6")
    row(
        6,
        ("green" if signatures is True else "red" if signatures is False else "yellow")
        if signed
        else "green",
        (
            "Подписи подтверждены"
            if signatures
            else "Проверяется подпись поставщика"
            if step == "П7/5"
            else "Проверяются подписи обеих сторон"
        )
        if signed
        else "Подписи проверяются на этапах 5 и 6",
    )
    from doc_table import parse_table, tables
    from sales_quote_reader import customer_position_name
    structured, _ = max(filter(None, map(parse_table, tables(s))), key=lambda parsed: len(parsed[0]), default=([], None))
    spec_total = total(s, {"items": structured})
    sums = [amount, spec_total, offer.get("total"), calc.get("contract")]
    known_sums = {num(x).quantize(D(".01")) for x in sums if x is not None}
    diff = len(known_sums) > 1
    row(
        7,
        "red" if diff else "green" if all(sums) else "yellow",
        " · ".join(
            n + " " + cash(x)
            for n, x in zip(["Договор", "Спецификация", "КП", "Расчёт"], sums)
        ) + (f" · Разница {cash(max(known_sums) - min(known_sums))}" if diff else ""),
        lines(r"итого|всего|сумма договора|стоимость договора", *src[:2]),
    )
    counts = []
    wrong = []
    matched_items = set()
    for r in calc.get("rows", []):
        name = customer_position_name(r["name"]) if not (r.get("input") or {}).get("source_sheet") else r["name"]
        qty = num(r["quantity"])
        code = find(r"([A-Za-zА-Яа-я]{1,8}-?\d{1,5})\b", name)
        if structured:
            available = [item for item in structured if id(item) not in matched_items]
            exact = [item for item in available if norm(item["name"]) == norm(name)]
            if not exact and code:
                exact = [item for item in available if re.search(r"(?<!\w)" + re.escape(code) + r"(?!\w)", item["name"], re.I)]
            if not exact and len(calc["rows"]) == len(structured) == 1 and norm(name) in ("дверь", "двери"):
                exact = [item for item in structured if re.search(r"\bдвер[ьи]\b", item["name"], re.I)]
            if not exact:
                wrong.append(f"{name}: нет в спецификации")
                continue
            if r.get("unit_price") is not None and len(exact) > 1:
                priced = [item for item in exact if item["price"] is not None
                          and abs(num(item["price"]) - num(r["unit_price"])) <= D(".02")]
                single = next((item for item in priced if num(item["qty"]) == qty), None)
                if single is not None:
                    exact = [single]
                elif priced and sum(num(item["qty"]) for item in priced) == qty:
                    exact = priced
            matched_items.update(id(item) for item in exact)
            actual = sum(num(item["qty"]) for item in exact)
            counts.append(f"{name} · {actual} / {qty}")
            if actual != qty:
                wrong.append(f"{name}: {actual} шт. в спецификации, {qty} шт. в расчёте")
            if r.get("unit_price") is not None:
                prices = {num(item["price"]) for item in exact if item["price"] is not None}
                expected = num(r["unit_price"])
                if any(abs(price - expected) > D(".02") for price in prices):
                    wrong.append(f"{name}: цена в спецификации {', '.join(cash(price) for price in sorted(prices))}, в расчёте {cash(expected)}")
            continue
        matched = [
            x
            for x in s.splitlines()
            if norm(name) in norm(x)
            or (
                norm(name) in ("двери", "дверь") and re.search(r"\bдвер[ьи]\b", x, re.I)
            )
            or code
            and re.search(r"(?<!\w)" + re.escape(code) + r"(?!\w)", x, re.I)
        ]
        found = [
            num(x)
            for l in matched
            for x in re.findall(r"(\d+(?:[.,]\d+)?)\s*шт", l, re.I)
        ]
        if not found and re.search(r"кол-?во|количество", s, re.I):
            found = [
                num(m[1])
                for line in matched
                if (m := re.search(r"\|\s*(\d+(?:[.,]\d+)?)\s*\|", line))
            ]
        if found:
            counts.append(name + " · " + str(sum(found)) + " / " + str(qty))
            if sum(found) != qty:
                wrong.append(name)
        elif not matched and items:
            wrong.append(name)
    if calc.get("rows") and structured:
        wrong.extend(f'{item["name"]}: нет в расчёте' for item in structured if id(item) not in matched_items)
    row(
        8,
        "red"
        if wrong
        else "green"
        if counts and len(counts) == len(calc.get("rows", []))
        else "yellow",
        "Не совпадают позиции: " + ", ".join(wrong)
        if wrong
        else ", ".join(counts) or "Сверьте состав вручную",
        items,
    )
    company = (
        fields.get("ourCompany") or deal.get("ourCompanyName") or deal.get("ourCompany")
    )
    lookup = deal.get("p7Reference") or json.loads(os.environ.get("P7_COMPANIES", "{}"))
    ref = next((v for k, v in lookup.items() if org(k) == org(company)), {})
    block = supplier_block(c)
    actual = requisites(c)
    issues = []
    if (
        company
        and f["supplier"]
        and org(company) != org(f["supplier"].split(" БИН")[0])
    ):
        issues.append("ТОО")
    missing = []
    for k, label in (("bin", "БИН"), ("bank", "Банк"), ("iban", "ИИК"), ("bic", "БИК")):
        if not ref.get(k):
            continue
        if actual.get(k):
            if norm(actual[k]) != norm(ref[k]):
                issues.append(label)
        elif k == "bank" and norm(ref[k]) in norm(block):
            continue
        else:
            missing.append(label)
    verified = bool(
        ref.get("bin") and ref.get("bank") and f["supplier"] and not missing
    )
    row(
        9,
        "red" if issues else "green" if verified else "yellow",
        str(company or "ТОО не задано")
        + " · "
        + (
            "Расхождение: " + ", ".join(issues)
            if issues
            else "Не найдено: " + ", ".join(missing)
            if missing
            else "БИН и банк совпадают"
            if verified
            else "Нет подтверждённых реквизитов или поставщика"
        )
        + (" · " + deal["p7Source"] if deal.get("p7Source") else ""),
        banks,
    )
    no = f.get("customerContractNumber")
    entered = fields.get("salesContractRegistry") or deal.get("salesContractRegistry")
    changed = bool(
        no and entered and str(entered).strip().lstrip("№ ").casefold() != no.casefold()
    )
    row(
        10,
        "yellow" if changed or not no else "green",
        f"В файле {no or 'не найден'}"
        + (" · в реестре " + str(entered) if entered else ""),
        lines("№", src[0])[:1],
    )
    if approved and signed:
        old = facts(approved)
        changes = [
            f"{label}: {old[k]} → {f.get(k) or 'не найдено'}"
            for k, label in [
                ("days", "Срок поставки"),
                ("paymentDays", "Срок оплаты"),
                ("advance", "Аванс"),
            ]
            if old.get(k) and str(old[k]) != str(f.get(k))
        ]

        # Compare numbered clauses independently of PDF line wrapping and signature blocks.
        def clauses(text):
            parts = re.split(
                r"(?m)^\s*(\d+(?:\.\d+)*)(?:[.)])?\s+(?=[А-Яа-яA-Za-z])", text
            )
            return {
                k: re.split(
                    r"(?im)^\s*(?:подписано эцп|подписи сторон|реквизиты сторон|покупатель:|поставщик:)",
                    v,
                )[0].strip()
                for k, v in zip(parts[1::2], parts[2::2])
                if len(k) < 10
            }

        before, after = clauses(approved), clauses(c)
        proof = []
        for key in sorted(set(before) | set(after)):
            left, right = before.get(key, ""), after.get(key, "")
            if (
                re.sub(r"\s+", "", left).casefold()
                != re.sub(r"\s+", "", right).casefold()
            ):
                changes.append("п. " + key)
                proof.extend(
                    [
                        "Согласовано, п. " + key + " · " + left[:400],
                        "Подписано, п. " + key + " · " + right[:400],
                    ]
                )
        sanction_rx = r"пен[яию]|штраф|неустойк"

        def rates(text):
            return [
                re.sub(r"\s+", "", l.lower())
                for l in text.splitlines()
                if re.search(sanction_rx, l, re.I)
            ]

        if rates(approved) != rates(c):
            changes.append("Условия ответственности")
        if changes:
            row(
                11,
                "red",
                "Подписанная версия отличается от согласованной. " + ", ".join(changes),
                proof
                + lines(
                    r"срок|аванс|оплат|пеня|неустойк|штраф",
                    ("Согласовано", approved),
                    src[0],
                ),
            )
    no_advance = fields.get("needCustomerAdvance", deal.get("needCustomerAdvance")) in (False, "Не нужен")
    advance = contract_advance(c, amount)
    if advance is None and no_advance:
        advance = D(0)
    factory_costs = [num(x["factory_kzt"]) * num(x["quantity"]) for x in calc.get("rows", []) if x.get("factory_kzt")]
    prepayment = deal.get("factoryPrepaymentPercent")
    factory = sum(factory_costs, D(0)) * num(prepayment) / 100 if prepayment is not None and factory_costs else None
    rate = f'{num(prepayment):g}%' if prepayment is not None else 'процент аванса не указан'
    gap = cash(max(D(0), factory - advance)) if advance is not None and factory is not None else 'не определён'
    f["finance"] = (
        f"Аванс заказчика по договору {cash(advance)} · предоплата заводу {rate}: {cash(factory)} · кассовый разрыв {gap} · остаток через {f['paymentDays'] or '—'} дн."
    )
    return dict(rows=rows, facts=f, changed=changed)


def evaluate(
    book, deal, step, fields, files, root, *, decision=None, actor=None, submitted=False,
    allow_unread=False, signatures_verified=True
):
    key = deal["id"]

    def text_of(name, data):
        try:
            return book.read(name, data)["text"]
        except ValueError as exc:
            from core_context import Advisory
            if not allow_unread:
                if submitted:
                    raise Advisory(str(exc)) from exc
                raise
            return ""

    def read(k):
        for name, data, kind in reversed(files):
            if kind == k:
                sha = hashlib.sha256(data).hexdigest()
                return text_of(name, data), sha
        docs = book.store.docs(key, k)
        if not docs or not root:
            return "", ""
        d = docs[-1]
        p = next((root / key).glob(d["id"] + "_*"), None)
        if not p:
            return "", ""
        data = p.read_bytes()
        return text_of(d["name"], data), hashlib.sha256(data).hexdigest()

    draft, h1 = read("sales_contract_draft")
    spec, h2 = read("sales_spec_draft")
    annex, h3 = read("p7_annex")
    c = draft
    signed = []
    ok = None
    if step in ("П7/5", "П7/6"):
        for k in SLOTS[step]:
            txt, h = read(k) if any(v[2] == k for v in files) else ("", "")
            if txt:
                if k == "spec":
                    spec = txt
                else:
                    c = txt
                signed.append(h)
                if not submitted and getattr(book.engine, "sales_checker", None):
                    name, data, _ = next(v for v in files if v[2] == k)
                    checker = book.engine.sales_checker
                    if checker.seal_client:
                        checker.start_seal(name, data, True)
                        status = checker.seal(h)
                        if status.get("status") == "done":
                            raw = book.store.db.execute(
                                "SELECT result FROM doc_seal WHERE sha=?", (h,)
                            ).fetchone()
                            sig = json.loads(raw[0]) if raw and raw[0] else {}
                            good = (
                                (
                                    sig.get("supplier_signature") == "yes"
                                    or bool(status.get("ok"))
                                )
                                if step == "П7/5"
                                else all(
                                    sig.get(x) == "yes"
                                    for x in [
                                        "customer_signature",
                                        "supplier_signature",
                                    ]
                                )
                            )
                            if not good:
                                ok = False
                            elif ok is None:
                                ok = True
        if submitted:
            ok = signatures_verified
        elif len(signed) < len(SLOTS[step]):
            ok = None
    calc = book.version(key) or {}
    offer = book.latest(key, "offer") or {}
    context = {**deal}
    company = (
        fields.get("ourCompany") or deal.get("ourCompany") or deal.get("ourCompanyName")
    )
    values, source = reference(book, company)
    if values:
        context.update(p7Reference={company: values}, p7Source=source)
    quote = book.selection(key) or {}
    context["factory"] = context.get("factory") or quote.get("factory")
    context["deliveryDays"], context["transitSource"] = transit(book, context)
    context["salesFactoryLeadDays"] = quote.get("calendar_days") or quote.get("lead_days") or context.get("salesFactoryLeadDays")
    context["factoryPrepaymentPercent"] = quote.get("prepayment_percent")
    if context["factoryPrepaymentPercent"] is None:
        previous = find(r"(?:предоплата|аванс)[^\d\n]{0,24}(\d+(?:[.,]\d+)?)\s*%", quote.get("terms") or "")
        if previous and 0 < num(previous) <= 100:
            context["factoryPrepaymentPercent"] = previous
    result = report(
        c,
        spec,
        context,
        calc,
        offer,
        step,
        fields,
        draft,
        attachments=annex,
        signatures=ok,
    )
    if ok is False:
        result["rows"][5]["reason"] = (
            "Не подтверждены подписи в загруженных документах. Замените файл."
        )
    version = digest([h1, h2, h3, calc.get("id"), offer.get("id")])
    evaluations = book.records(key, "p7_review")
    prev = next(
        (v for v in reversed(evaluations) if v["step"] == "П7/1" and v.get("complete")),
        None,
    )
    if prev and prev["version"] == version:
        epoch = prev["epoch"]
    else:
        epoch = digest([version, prev and prev["id"]])
    complete = bool(h1 and h2)
    fingerprint = digest([version, step, signed, result, epoch])
    if complete and (not evaluations or evaluations[-1]["fingerprint"] != fingerprint):
        book.add(
            key,
            "p7_review",
            dict(
                step=step,
                version=version,
                epoch=epoch,
                fingerprint=fingerprint,
                complete=True,
                report=result,
            ),
            actor,
        )
    risks = book.records(key, "p7_risk")
    for r in result["rows"]:
        token = digest([epoch, r])
        r["riskKey"] = token
        r["accepted"] = next((v for v in reversed(risks) if v["token"] == token), None)
        r["can"] = (
            complete
            and r["n"] in RIGHTS.get(step, [])
            and (r["state"] == "red" or r["n"] == 10 and result["changed"])
        )
        if decision and decision.get("n") == r["n"]:
            reason = str(decision.get("reason") or "").strip()
            if (
                not r["can"]
                or len(reason) < 10
                or len(reason) > 1000
                or decision.get("fingerprint") != fingerprint
            ):
                raise ValueError(
                    "Проверьте права, версию файла и причину (от 10 символов)."
                )
            r["accepted"] = book.add(
                key, "p7_risk", dict(token=token, reason=reason, number=r["n"]), actor
            )
        if r["accepted"]:
            r["state"] = "accepted"
    blocked = [r["title"] for r in result["rows"] if r["state"] == "red"]
    if step == "П7/5" and result["changed"] and not result["rows"][9]["accepted"]:
        blocked.append(
            "В файле номер договора "
            + str(result["facts"].get("customerContractNumber"))
            + ". Подтвердите новый номер"
        )
    result["retained"] = (book.latest(key, "p7_package") or {}).get("retained", {})
    result.update(
        blocked=blocked,
        step=step,
        fingerprint=fingerprint,
        version=version,
        history=book.records(key, "p7_history"),
        versions=[
            dict(
                at=v["at"],
                step=v["step"],
                issues=[x["title"] for x in v["report"]["rows"] if x["state"] == "red"],
            )
            for v in evaluations[-12:]
        ],
    )
    return result


def configure(app, engine, root, own_task):
    from engine import step_of
    from sales_book import book_of

    @app.get("/p7.js")
    def script():
        return FileResponse(
            Path(__file__).parent / "static" / "p7.js", media_type="text/javascript"
        )

    @app.post("/api/p7/review")
    def preview(request: Request, body: dict):
        tid = body.get("task_id", "")
        row = own_task(request, tid, body.get("agent", ""))
        step = (step_of(row) or {}).get("id")
        if step == "П7/риск":
            book = book_of(engine)
            with referral_lock:
                review = book.latest(row[1], "p7_referral")
                if not review or review["task"] != tid:
                    raise HTTPException(409, "Запрос устарел")
                data = review["result"]
                dec = body.get("decision") or {}
                if dec and dec.get("fingerprint") != data["fingerprint"]:
                    raise HTTPException(409, "Заново откройте запрос")
                for line in data["rows"]:
                    line["can"] = line["state"] == "red" and line["n"] in RIGHTS["П7/5"]
                    if line["can"] and dec.get("n") == line["n"]:
                        why = str(dec.get("reason", "")).strip()
                        if not 10 <= len(why) <= 1000:
                            raise HTTPException(
                                422, "Введите причину от 10 до 1000 символов"
                            )
                        rec = book.add(
                            row[1],
                            "p7_risk",
                            dict(token=line["riskKey"], reason=why, number=line["n"]),
                            request.state.user,
                        )
                        line.update(accepted=rec, state="accepted", can=False)
                        book.add(row[1], "p7_referral", dict(task=tid, result=data))
                data["blocked"] = []
                return data
        if (
            step not in ("П7/1", "П7/2", "П7/3", "П7/4", "П7/5", "П7/6")
            or tid not in engine.store.open_task_ids()
        ):
            raise HTTPException(409, "Шаг уже закрыт")
        files = []
        try:
            for x in body.get("files", []):
                if x.get("kind") not in SLOTS.get(step, []) or len(files) >= 3:
                    raise ValueError("Неверный тип документа")
                data = base64.b64decode(x["data"], validate=True)
                if len(data) > 25 * 1024**2:
                    raise ValueError("Файл больше 25 МБ")
                files.append((Path(x["name"]).name, data, x["kind"]))
            book = book_of(engine)
            deal = engine.crm.get("opportunities", row[1])
            if body.get("annex") and step == "П7/1":
                x = body["annex"]
                data = base64.b64decode(x["data"], validate=True)
                if len(data) > 25 * 1024**2:
                    raise ValueError("Файл больше 25 МБ")
                name = Path(x["name"]).name
                book.read(name, data)
                engine.save_files(
                    row[1],
                    tid,
                    "p7_annex",
                    [(name, data)],
                    row[4],
                    root,
                    str(request.base_url).rstrip("/"),
                )
            result = evaluate(
                book,
                deal,
                step,
                body.get("fields", {}),
                files,
                root,
                decision=body.get("decision"),
                actor=request.state.user,
            )
            if step == "П7/1" and any(
                l["state"] == "red" and l["n"] in RIGHTS["П7/5"] for l in result["rows"]
            ):
                result["refer"] = True
                if body.get("refer"):
                    from engine import STAGES, Agents

                    with referral_lock:
                        prev = book.latest(row[1], "p7_referral")
                        if prev and prev["task"] in engine.store.open_task_ids():
                            if prev["result"]["fingerprint"] != result["fingerprint"]:
                                raise ValueError("Завершите предыдущий запрос юристу")
                        else:
                            task = dict(
                                id="П7/риск",
                                card="П7/риск",
                                title="Решение по рискам договора",
                                head="Продажи · Юрист",
                                ask="Изучите расхождения. Принятые риски увидит менеджер. Остальные пункты нужно исправить.",
                                role="lawyer",
                                blocking=False,
                                options=[{"label": "Завершить рассмотрение"}],
                            )
                            new = engine._create_task(
                                deal,
                                STAGES["SALES_SIGN"],
                                0,
                                task,
                                Agents._template(task, deal),
                            )
                            if not new:
                                raise ValueError("Не удалось создать задачу юристу")
                            book.add(
                                row[1], "p7_referral", dict(task=new, result=result)
                            )
                        result["referred"] = True
            return result
        except ValueError as e:
            raise HTTPException(422, str(e)) from e


def digest_rows(result, indices):
    f = result["facts"]
    return digest(
        (
            [
                {
                    k: v
                    for k, v in r.items()
                    if k in ("title", "quotes", "reason", "state")
                }
                for r in result["rows"]
                if r["n"] in indices
            ],
            [
                f.get(k)
                for k in (
                    ["paymentDays", "advance", "finance"]
                    if 4 in indices
                    else ["supplier", "vat", "paymentDays", "advance"]
                    if 9 in indices
                    else ["days"]
                )
            ],
        )
    )
