"""Документы сделки в чате: «какие документы есть», «дай счёт завода по ЖК Элит» — списком ссылок на файлы.

Отвечает мост сам: модель ссылок на файлы не знает. Вопросы по содержимому («о чём договор», «какая дата»)
сюда не попадают — их читает ассистент.
"""

from __future__ import annotations

import re
from typing import Callable

from deal_names import short_name
from engine import DOC_TYPES

PREFIX = re.compile(r"^\s*по сделке «([^»]*)»\s*:\s*", re.I)
LIST = re.compile(r"как(?:ие|ой)\s+(?:у\s+\w+\s+)?(?:есть\s+|загружен\w*\s+)?(?:документ|файл)|"
                  r"список\s+(?:документ|файл)|(?:все|всех)\s+(?:документ|файл)")
ASK = re.compile(r"^\W*(?:(?:а|бот|пожалуйста|можешь|мне)\W+)*(?:дай|дайте|покажи|покажите|скинь|скиньте|открой|"
                 r"откройте|пришли|пришлите|вышли|скачать|где|(?:нужн\w+\s+)?ссылк)")
# Спрашивают не файл, а что в нём или что с ним сделать.
CONTENT = re.compile(r"услови|о\s+ч[её]м|сумм|\bсрок|\bдат[аеуы]\b|расскаж|напиши|черновик|письм|объясни|"
                     r"нужн\w*\s+(?:для|чтобы)|\bнадо\b|требу|должн")
NOUNS = ("договор", "спецификац", "счет", "платежк", "акт", "накладн", "доверенност", "техпаспорт", "удостоверени",
         "реквизит", "раскладк", "гпр", "скан", "видео", "биот", "документ", "файл")


def norm(text: str) -> str:
    return (text or "").lower().replace("ё", "е")


def short(deal: dict) -> str:
    return short_name(deal.get("name"))


def pick_deals(question: str, named: str, scope: str, deals: list[dict]) -> list[dict]:
    """Сделка чата; иначе названная целиком («ЖК Элит 500»); иначе все, чьё название задето («ЖК Элит»)."""
    if scope and (mine := [d for d in deals if d["id"].startswith(scope)]):
        return mine
    text = norm(f"{named} {question}")
    if full := [d for d in deals if re.search(rf"(?<!\w){re.escape(norm(short(d)))}(?!\w)", text)]:
        return full
    out = []
    for deal in deals:
        words = [w for w in re.findall(r"[а-яa-z0-9]{4,}", norm(short(deal))) if w not in ("жилой", "комплекс")]
        if any(w[:5] in text for w in words):
            out.append(deal)
    return out


def wanted(question: str, docs: list[dict], deal: dict) -> list[dict]:
    """Документы, которые назвали: по существительному («счет»), а среди них — по уточнению («завода», «монтаж»)."""
    nouns = [n for n in NOUNS[:-2] if re.search(rf"\b{n}", question)]
    if not nouns:
        return docs
    label = {d["id"]: norm(DOC_TYPES.get(d["kind"], d["name"])) for d in docs}
    hits = [d for d in docs if any(re.search(rf"\b{n}", label[d["id"]]) for n in nouns)]
    skip = set(re.findall(r"\w{4,}", norm(short(deal))))
    stems = {w[:5] for w in re.findall(r"[а-я]{4,}", question)
             if w not in skip and not any(w.startswith(n) for n in nouns) and not ASK.search(w)}
    score = {d["id"]: sum(s in label[d["id"]] for s in stems) for d in hits}
    best = max(score.values(), default=0)
    return [d for d in hits if score[d["id"]] == best]


def line(doc: dict, public_url: str) -> str:
    name = doc["name"].replace("[", "(").replace("]", ")")
    label = DOC_TYPES.get(doc["kind"]) if doc["kind"] != "other" else "Файл из чата"
    return f"- {label or 'Файл'}: [{name}]({public_url}/files/{doc['id']})"


def answer(query: str, scope: str, deals: list[dict], docs_of: Callable[[str], list[dict]],
           public_url: str) -> str | None:
    """Ответ со ссылками или None — тогда сообщение идёт дальше (в поля карточки или ассистенту)."""
    prefix = PREFIX.match(query)
    question = norm(query[prefix.end():] if prefix else query).strip()
    listing = bool(LIST.search(question))
    asking = bool(ASK.search(question)) and any(re.search(rf"\b{n}", question) for n in NOUNS)
    if not (listing or asking) or CONTENT.search(question):
        return None
    chosen = pick_deals(question, prefix.group(1) if prefix else "", scope, deals)
    if not chosen:
        names = [short(d) for d in deals if docs_of(d["id"])]
        return ("По какой сделке показать документы? Напишите название: " + ", ".join(names) + ".") if names else None
    out = []
    for deal in chosen[:4]:
        latest: dict = {}
        for doc in docs_of(deal["id"]):  # по порядку загрузки: у каждого вида остаётся последняя версия
            latest[doc["kind"] if doc["kind"] != "other" else doc["id"]] = doc
        docs = list(latest.values())
        found = wanted(question, docs, deal)
        if found:
            out.append(f"**{short(deal)}**\n" + "\n".join(line(d, public_url) for d in found))
        elif docs:
            out.append(f"**{short(deal)}**: такого документа нет. Загружено:\n" +
                       "\n".join(line(d, public_url) for d in docs))
        else:
            out.append(f"**{short(deal)}**: документов пока нет.")
    return "\n\n".join(out)
