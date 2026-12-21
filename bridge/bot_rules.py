"""Распознавание запросов ассистенту по правилам: 35 функций из ТЗ «Бот Entryx AI».

Порядок проверки — сверху вниз, срабатывает первое подошедшее правило: поручения коллегам, возможности и новости,
«чей шаг», «кто отвечает», всё про заказы CRM, «где груз», сводка, проекты, неделя, мои дела, документы, статус,
приветствие. Не подошло ничего — запрос уходит в модель.

Модуль не читает ни базу, ни CRM: ему дают названия проектов и имена людей, он возвращает, что спросили.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

KAZAKH = str.maketrans("әқңөұүіғһё", "акноууигхе")
DEAL_PREFIX = re.compile(r"^\s*по сделке «([^»]*)»\s*:\s*", re.I)

# Имя в любой форме: роль → регулярка по нормализованному слову.
PEOPLE = {
    "manager": r"данил\w{0,2}",
    "yulia": r"юл(?:ия|ии|ию|ией|е|я|ю|и|ечк\w+)",
    "zhenya": r"жен(?:я|и|е|ю|ей)",
    "madina": r"мадин\w{0,2}",
    "anara": r"анар\w{0,2}",
    "sveta": r"свет(?:а|ы|е|у|ой|лан\w{0,2})",
    "ruslan": r"руслан\w{0,2}",
    "erkanat": r"ерканат\w{0,2}",
    "alex": r"александр\w{0,2}|саш(?:а|и|е|у)",
    "sultan": r"султан\w{0,2}",
    "lawyer": r"юрист\w{0,2}",
    "igor": r"игор(?:ь|я|ю|ем|е)",
    "samal": r"самал\w{0,2}",
    "buh": r"бухгалтери\w{1,2}",
}

STAGE_WORDS = [  # (этап воронки, как о нём спрашивают); порядок: сначала более длинные названия
    ("AVANS_ZAVOD", r"аванс\w* завод"),
    ("PODGOTOVKA", r"подготовк\w*(?: к)? отгруз|на подготовке"),
    ("PODPIS", r"подпис\w* и запуск|на запуске"),
    ("NAKLADNYE", r"подпис\w* накладн|на накладн"),
    ("OZHIDAET_OPLATU", r"ожида\w* оплат|жд\w+ оплат|на оплате"),
    ("IZGOTOVLENIE", r"изготовлени|на производстве"),
    ("POGRUZKA", r"на погрузк|\bпогрузк"),
    ("RAZGRUZKA", r"разгрузк"),
    ("GRANICA", r"границ\w* пройден|на границе|прошл\w* границу"),
    ("V_PUTI", r"\bв пути\b"),
    ("SVERKA", r"на сверке|\bсверк"),
    ("DOGOVOR", r"на договоре|этап\w* договор|на этапе договор"),
    ("OPLACHENO", r"на этапе оплачен"),
]

DOC_WORDS = [  # (что назвали, виды документов в процессе или слова в названии, как написать в ответе)
    (r"спецификац", ("спецификац",), "спецификацию"),
    (r"доверенност", ("доверенност",), "доверенность"),
    (r"накладн", ("накладн",), "накладную"),
    (r"плат[её]жк|платежн", ("платеж", "платежк"), "платёжку"),
    (r"\bсч[её]т", ("счет",), "счёт"),
    (r"договор", ("договор",), "договор"),
    (r"\bснт\b", ("снт",), "СНТ"),
    (r"\bcmr\b|\bсмр\b|\bцмр\b", ("cmr", "смр"), "CMR"),
    (r"\bакт(?:а|ы|у)?\b", ("акт",), "акт"),
    (r"\bгпр\b|график", ("гпр", "график"), "график работ"),
    (r"раскладк", ("раскладк",), "раскладку"),
    (r"заявк", ("заявк",), "заявку"),
    (r"техпаспорт", ("техпаспорт",), "техпаспорт"),
    (r"удостоверени", ("удостоверени",), "удостоверение"),
    (r"реквизит", ("реквизит",), "реквизиты"),
    (r"видео", ("видео",), "видео"),
    (r"ведомост", ("ведомост",), "ведомость"),
    (r"рекламац", ("рекламац",), "рекламацию"),
    (r"биот|журнал\w* инструктаж", ("биот",), "документы БиОТ"),
]
DOC_ANY = re.compile(r"документ|файл|\bскан")

# Спрашивают не файл, а что в нём или просят помочь с текстом — это к модели.
CONTENT = re.compile(r"услови|о чем (?:этот |этом )?(?:договор|документ)|что (?:написано|сказано) в|расскажи|объясни|"
                     r"составь|сочини|переведи|проанализируй")

MONTH_WORDS = ["январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр"]
WEEKDAYS = [r"понедельник\w*", r"вторник\w*", r"сред[аыуе]", r"четверг\w*", r"пятниц\w*", r"суббот\w*", r"воскресень\w*"]


def norm(text: str) -> str:
    """Нижний регистр, без ё и казахских букв, кавычки и лишние пробелы убраны. Длина слов не меняется."""
    value = (text or "").lower().translate(KAZAKH)
    return re.sub(r"\s+", " ", re.sub(r"[«»\"“”]", " ", value)).strip()


@dataclass
class Ask:
    kind: str
    deals: list[str] = field(default_factory=list)  # id названных проектов (или проекта этого чата)
    named: bool = False  # проект назван в самой фразе
    role: str = ""  # коллега, о котором или которому фраза
    text: str = ""  # суть поручения
    due: date | None = None
    extra: dict = field(default_factory=dict)


# --- проекты -------------------------------------------------------------------

def _name_tokens(name: str) -> list[str]:
    base = name.split(" · ")[0]
    value = re.sub(r"\bжк[\s\-№]*(\d+\w*)", r"жк\1", norm(base))
    return [t for t in re.findall(r"[a-zа-я0-9]+", value) if t not in ("жк", "тоо", "тц", "бц", "жилой", "комплекс")]


def _token_in(token: str, words: list[str]) -> bool:
    if any(ch.isdigit() for ch in token) or len(token) <= 3:
        return token in words
    stem = token[:max(4, len(token) - 2)]
    return any(w.startswith(stem) and len(w) <= len(token) + 3 for w in words)


def find_deals(text: str, names: dict[str, str]) -> list[str]:
    """Проекты, названные в тексте, в любой форме («по Северному»). Части одного заказа находятся все."""
    value = re.sub(r"\bжк[\s\-№]*(\d+\w*)", r"жк\1", norm(text))
    words = re.findall(r"[a-zа-я0-9]+", value)
    full: dict[str, int] = {}
    partial: dict[str, int] = {}
    for deal_id, name in names.items():
        number = re.search(r"enx[\s\-]?(\d+)", norm(name))
        if number and re.search(rf"enx[\s\-]?{number[1]}\b", value):
            full[deal_id] = 100
            continue
        tokens = [t for t in _name_tokens(name) if t != "enx"]
        if not tokens:
            continue
        hits = [t for t in tokens if _token_in(t, words)]
        if len(hits) == len(tokens):
            full[deal_id] = len(tokens)
        else:
            # «жк-1» из «ДЕМО ЖК-1» или «Достык» из «Достык Плаза»: хватает одной приметной части названия.
            strong = [t for t in hits if (any(c.isdigit() for c in t) and not t.isdigit()) or len(t) >= 5]
            if strong:
                partial[deal_id] = len(strong)
    best = full or partial
    if not best:
        return []
    top = max(best.values())
    return [deal_id for deal_id, score in best.items() if score == top]


def find_person(text: str, skip: str = "") -> tuple[str, int, int] | None:
    """Первый названный сотрудник: (роль, начало, конец) в нормализованном тексте."""
    found = []
    for role, pattern in PEOPLE.items():
        for match in re.finditer(rf"(?<![a-zа-я])(?:{pattern})(?![a-zа-я])", text):
            if role != skip:
                found.append((match.start(), role, match.end()))
    if not found:
        return None
    start, role, end = min(found)
    return role, start, end


# --- срок поручения --------------------------------------------------------------

def parse_due(text: str, today: date) -> tuple[date | None, str]:
    """Срок из фразы («до пятницы», «завтра», «до 15 декабря») и фраза без него."""
    value = norm(text)

    def cut(match) -> str:
        raw = re.sub(r"\s+", " ", text).strip()
        low = norm(raw)
        piece = match.group(0)
        at = low.find(piece)
        return (raw[:at] + raw[at + len(piece):]).strip(" ,.;—-") if at >= 0 else raw

    for word, days in (("послезавтра", 2), ("завтра", 1), ("сегодня", 0)):
        if match := re.search(rf"(?:(?:до|к) )?\b{word}\b", value):
            return today + timedelta(days=days), cut(match)
    for index, pattern in enumerate(WEEKDAYS):
        if match := re.search(rf"\b(?:до|к|в|во) (?:{pattern})\b", value):
            ahead = (index - today.weekday()) % 7 or 7
            return today + timedelta(days=ahead), cut(match)
    if match := re.search(r"\b(?:до|к) (\d{1,2})[.](\d{1,2})(?:[.](\d{2,4}))?\b", value):
        year = int(match[3]) if match[3] else today.year
        year += 2000 if year < 100 else 0
        try:
            day = date(year, int(match[2]), int(match[1]))
        except ValueError:
            return None, text.strip()
        if not match[3] and day < today:
            day = day.replace(year=year + 1)
        return day, cut(match)
    months = "|".join(MONTH_WORDS)
    if match := re.search(rf"\b(?:до|к) (\d{{1,2}})(?:-?(?:го|е|ое|му))? ((?:{months})[а-я]*)", value):
        month = next(i for i, stem in enumerate(MONTH_WORDS, 1)
                     if match[2].startswith(stem) and (stem != "ма" or match[2][:3] in ("мая", "маю", "май")))
        try:
            day = date(today.year, month, int(match[1]))
        except ValueError:
            return None, text.strip()
        return (day if day >= today else day.replace(year=today.year + 1)), cut(match)
    return None, text.strip()


def sentence(text: str, end: str = ".") -> str:
    value = (text or "").strip(" ,:;—–-")
    if not value:
        return ""
    value = value[0].upper() + value[1:]
    return value if value[-1] in ".!?" or not end else value + end


def _tail(raw: str, end: int) -> str:
    """Текст после имени. norm() не меняет длину слов, поэтому режем по числу слов."""
    clean = re.sub(r"\s+", " ", re.sub(r"[«»\"“”]", " ", raw)).strip()
    return clean[end:].lstrip(" ,:;—–-")


# --- главное правило ---------------------------------------------------------------

def errand(raw: str, tx: str, me: set[str], today: date) -> Ask | None:
    """Поручения коллегам: спросить, тегнуть, поставить задачу, письмо наружу, передать."""
    person = find_person(tx)
    other = person if person and person[0] not in me else None
    if re.match(r"(?:узнай|спроси|уточни)(?: у)? ", tx) and other:
        return Ask("ask", role=other[0], text=_tail(raw, other[2]))
    if (re.match(r"(?:тегни|отметь|позови|напомни) ", tx) or tx.startswith("@")) and other:
        return Ask("mention", role=other[0], text=re.sub(r"^(?:что|чтобы)\s+", "", _tail(raw, other[2]), flags=re.I))
    if re.match(r"(?:пожалуйста )?(?:создай|поставь|добавь|запиши|сделай|поручи|дай) ", tx) and "задач" in tx:
        people = [role for role, pattern in PEOPLE.items()
                  if re.search(rf"(?<![a-zа-я])(?:{pattern})(?![a-zа-я])", tx)]
        yourself = bool(re.search(r"(?<![a-zа-я])(?:себе|мне|себя)(?![a-zа-я])", tx)) or any(r in me for r in people)
        others = [r for r in people if r not in me]
        if not (len(others) == 1 and not yourself):  # одному коллеге — прямое поручение ниже, иначе — карточка с правкой
            body = re.sub(r"\s+", " ", re.sub(r"[«»\"“”]", " ", raw)).strip()
            body = re.sub(r"^\s*(?:пожалуйста\s+)?(?:создай|поставь|добавь|запиши|сделай|поручи|дай)\b", "", body, flags=re.I)
            body = re.sub(r"\bновую\s+|\bзадач[уиае]?\b", "", body, flags=re.I)
            for pattern in PEOPLE.values():
                body = re.sub(rf"(?<![a-zA-Zа-яА-ЯёЁ])(?:{pattern})(?![a-zA-Zа-яА-ЯёЁ])", " ", body, flags=re.I)
            body = re.sub(r"(?<![a-zA-Zа-яА-ЯёЁ])(?:себе|мне|себя|нам|всем)(?![a-zA-Zа-яА-ЯёЁ])", " ", body, flags=re.I)
            body = re.sub(r"\s+", " ", body).strip(" ,:;—–-.")
            body = re.sub(r"^(?:(?:для|и|а также|ещё|еще|на)\s+)+", "", body, flags=re.I).strip(" ,:;—–-.")
            due, body = parse_due(body, today) if body else (None, "")
            return Ask("taskdraft", text=body, due=due, extra={"roles": others, "self": yourself or not others})
    if re.match(r"(?:пожалуйста )?(?:поставь|поручи|дай|создай) ", tx) and other and (
            "задач" in tx or tx.startswith("поручи")):
        clean = re.sub(r"\s+", " ", re.sub(r"[«»\"“”]", " ", raw)).strip()
        body = clean[:other[1]] + " " + clean[other[2]:]
        body = re.sub(r"^\s*(?:пожалуйста\s+)?(?:поставь|поручи|дай|создай)\b", "", body, flags=re.I)
        body = re.sub(r"\bзадач[уиае]?\b", "", body, flags=re.I)
        body = re.sub(r"\s+", " ", body).strip(" ,:;—–-.")
        due, body = parse_due(body, today) if body else (None, "")
        return Ask("task", role=other[0], text=body, due=due)
    if match := re.match(r"(?:напиши|ответь|отправь) (?:письмо )?(заказчику|снабженцу|заводу|на завод)", tx):
        rest = re.sub(r"\s+", " ", re.sub(r"[«»\"“”]", " ", raw)).strip()[match.end():]
        rest = re.sub(r"^[\s,:—–-]*(?:что|чтобы)\s+", "", rest, flags=re.I).strip(" ,:;—–-")
        return Ask("letter", text=rest, extra={"to": "factory" if "завод" in match[1] else "customer"})
    if re.match(r"(?:скажи|передай|сообщи|напиши|ответь) ", tx) and other:
        text = re.sub(r"^(?:что|чтобы)\s+", "", _tail(raw, other[2]), flags=re.I)
        if text:
            return Ask("tell", role=other[0], text=text)
    return None


def recognize(query: str, *, names: dict[str, str], managers: list[str], factories: list[str], me: set[str],
              scope: list[str] | None = None, today: date) -> Ask | None:
    """Что спросили. None — правила не подошли, запрос уходит в модель.

    names — доступные человеку проекты (id → название), scope — проект этого чата, me — роли спрашивающего.
    """
    prefix = DEAL_PREFIX.match(query or "")
    raw = (query[prefix.end():] if prefix else query or "").strip()
    tx = norm(raw)
    if not tx:
        return None
    named = find_deals(raw, names)
    deals = named or list(scope or [])

    def ask(kind: str, **kw) -> Ask:
        return Ask(kind, deals=deals, named=bool(named), **kw)

    if found := errand(raw, tx, me, today):
        found.deals, found.named = deals, bool(named)
        if found.text:
            _, stripped = _strip_deal(found.text, names, named)
            # «по Атланту, что ждём отгрузку»: после названия проекта остаётся союз.
            found.text = re.sub(r"^[\s,:—–-]*(?:что|чтобы)\s+", "", stripped, flags=re.I)
        return found
    if CONTENT.search(tx):
        return None
    if re.search(r"что (?:ты )?(?:умеешь|можешь|знаешь)\b|чем (?:ты )?(?:поможешь|можешь помочь|занимаешься)|"
                 r"твои возможности|^возможности|^помощь\b|^help\b", tx):
        return ask("capabilities")
    if re.search(r"что нового|новост|что (?:там )?происходит в (?:проект|групп)|\bлент[аеуы]\b|что слышно", tx):
        return ask("news")
    if re.search(r"\bчь?(?:ей|я|е|и)\b.*(?:шаг|ход|очеред)|на ком (?:сейчас|висит|стоит(?! заказ))|"
                 r"кто (?:сейчас )?(?:должен|тормозит|ждет|на очереди)", tx):
        return ask("turn")
    if named and re.search(r"кто (?:у нас )?(?:отвечает|ведет|занимается|ответствен|менеджер|закупщик|логист|в команде)|"
                           r"ответственн|менеджер|закупщик|команда|кто ведет", tx) and not re.search(r"заказ|сделк|загрузк", tx):
        return ask("team")
    if found := _crm(tx, deals, named, managers, factories):
        return found
    if re.search(r"\bгруз(?!чик)|машин|\bфур[аыуе]?\b|задержк|задержив|водител|\bедет\b|\bедут\b|приед|привез|прибыв", tx):
        return ask("where")
    if re.search(r"сводк", tx):
        return ask("summary")
    if re.search(r"\bпроекты\b|\bмои проект|покажи проект|список проект", tx):
        return ask("projects")
    if re.search(r"недел", tx):
        return ask("week")
    if re.search(r"от меня|мои задач|мои дела|что мне\b|что делать|что дальше|мои задани|^задачи\b", tx):
        return ask("mine")
    words = next((d for d in DOC_WORDS if re.search(d[0], tx)), None)
    looking = re.match(r"(?:а )?(?:найди|покажи|дай|скинь|открой|пришли|вышли|где|нуж(?:ен|на|но|ны))\b", tx)
    if DOC_ANY.search(tx) or (words and (looking or len(tx.split()) <= 4)):
        if words and not re.search(r"документ\w* (?:по|есть)|какие|список|все", tx):
            return ask("doc_find", extra={"match": words[1], "label": words[2]})
        return ask("docs")
    if re.search(r"статус|\bэтап|стади|как дела|\bкогда\b|границ|\bзаказ\b", tx) or (named and len(tx.split()) <= 4):
        return ask("status")
    if re.match(r"(?:привет|здравств|добр(?:ый|ое|ого)|салем|салам|спасибо|благодар)", tx):
        return ask("thanks" if re.search(r"спасибо|благодар", tx) else "hello")
    return None


def _strip_deal(text: str, names: dict[str, str], named: list[str]) -> tuple[bool, str]:
    """Убирает «по Атланту» из сути поручения: проект и так показан отдельно."""
    if not named:
        return False, text
    tokens = {t for deal_id in named for t in _name_tokens(names.get(deal_id, ""))}

    def is_name(word: str) -> bool:
        value = re.sub(r"\bжк[\s\-№]*(\d+\w*)", r"жк\1", norm(word))
        parts = re.findall(r"[a-zа-я0-9]+", value)
        return bool(parts) and all(p == "жк" or any(_token_in(t, [p]) for t in tokens) for p in parts)

    out = re.sub(r"\s*\bпо\s+(?:жк\s+)?(\S+)", lambda m: "" if is_name(m[1].strip("?.,!")) else m[0], text, flags=re.I)
    return out != text, out.strip(" ,") or text


def _crm(tx: str, deals: list[str], named: list[str], managers: list[str], factories: list[str]) -> Ask | None:
    """Всё про заказы: карточка, менеджеры, заводы, проблемы, деньги, аналитика, журнал, поставки, этапы."""
    def ask(kind: str, **kw) -> Ask:
        return Ask(kind, deals=deals, named=bool(named), **kw)

    orders = bool(re.search(r"заказ(?!чи)|сделк|постав", tx))
    crm_word = bool(re.search(r"\bсрм\b|\bcrm\b|\bцрм\b|воронк|портфел", tx))

    if number := re.search(r"enx[\s\-]?(\d+)", tx):
        return ask("order", extra={"number": number[1]})
    if named and (crm_word or re.search(r"карточк\w* (?:заказ|сделк)|\bпо заказу\b", tx)):
        return ask("order")

    for name in managers:
        stem = norm(name)[:max(4, len(norm(name)) - 1)]
        if re.search(rf"\b{re.escape(stem)}", tx) and (orders or crm_word or re.search(
                rf"что у |как у |как дела у |сколько у |загрузк|\bу {re.escape(stem)}", tx)):
            return ask("manager_orders", extra={"manager": name})
    if "менеджер" in tx and (orders or crm_word or re.search(r"загрузк|по менеджер|сравн|кто из", tx)):
        return ask("managers")

    for name in factories:
        value = norm(name)
        pattern = rf"\b{re.escape(value)}\b" if len(value) <= 4 else rf"\b{re.escape(value[:max(4, len(value) - 1)])}"
        if re.search(pattern, tx) and (orders or crm_word or re.search(r"сколько|что у |как у |загрузк|по заводу|завод", tx)) \
                and not re.search(r"документ|договор|сч[её]т|где |груз|машин", tx):
            return ask("factory_orders", extra={"factory": name})
    if re.search(r"по заводам|сравн\w* завод", tx):
        return ask("factories")

    stuck_people = re.search(r"кто (?:держит|задерживает|завис)|у кого (?:завис|застр|висит)|на ком (?:завис|заказ)|"
                             r"загрузк\w* (?:по )?(?:люд|сотрудник|рол|команд)|чье\w* действи", tx)
    if stuck_people:
        return ask("people_load")

    if re.search(r"отложен|заморожен|на паузе", tx):
        return ask("deferred")
    if re.search(r"отменен|отменил|отказал", tx):
        return ask("cancelled")
    if re.search(r"(?:закрыт|завершен|выполнен)\w* (?:заказ|сделк)", tx):
        return ask("closed")
    if re.search(r"ближайш\w* (?:поставк|заказ|отгрузк)|когда привез|что скоро (?:приед|привез)", tx):
        return ask("upcoming")

    stop = re.search(r"\bстоят\b|стоящ|застрял|остановл|заблок", tx) or (
        re.search(r"\bстоит\b", tx) and (orders or tx.startswith("что стоит")) and "сколько стоит" not in tx)
    late = re.search(r"просроч", tx)
    lag = re.search(r"отстаю|отстает|отстающ", tx)
    if stop or late or lag or re.search(r"горит|проблем|\bриск|срочн|требу\w* внимани", tx):
        only = "stop" if stop else "late" if late else "lag" if lag else ""
        every = bool(re.search(r"(?:какие|все) проблем|^проблем", tx))
        return ask("hot", extra={"only": only, "all": every})

    money = re.search(r"выручк|оборот|на какую сумм|сколько денег|\bмлн\b|тенге|₸|(?:крупн|дорог|больш)\w* (?:заказ|сделк)|топ заказ", tx)
    if money or (re.search(r"\bсумм|стоимост", tx) and (orders or crm_word or "в работе" in tx) and not named):
        return ask("money")
    if re.search(r"аналитик|в среднем|средн\w* (?:срок|время|цикл)|\bцикл\b|эффектив|экономи|сэконом|\bвклад|что (?:ты )?сделал(?: бот)?\b", tx):
        return ask("analytics")
    if re.search(r"последн\w* (?:событи|действи)|\bжурнал\b(?! инструктаж)|что (?:сегодня )?(?:произошло|происходит)|что сделали", tx):
        return ask("journal")

    asking = re.search(r"\bчто\b|\bсколько\b|\bкакие\b|\bкто\b|\bзаказы\b|\bесть\b|покажи", tx)
    if asking and re.search(r"\b(?:на|в|во)\b|ожида|жд[еу]т|прошл", tx):
        for key, pattern in STAGE_WORDS:
            if re.search(pattern, tx):
                return ask("stage_orders", extra={"stage": key})

    if crm_word or re.search(r"(?:сколько|все) .*(?:заказ|сделк)|(?:заказ|сделк)\w* в работе|статус (?:всех )?(?:сделок|заказов)|"
                             r"по всем (?:сделк|заказ)", tx):
        return ask("overview")
    return None
