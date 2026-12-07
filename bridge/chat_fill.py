"""Поля карточки текстом в чате: «двери технические, аванс не нужен, оплата 20 дней» — без модели.

Мост сам разбирает сообщение по полям открытой карточки человека (подпись поля и варианты ответа из
process/stages.yaml). Нашёл значения — записывает их в карточку (черновик до отправки) или, если карточке
больше ничего не нужно, закрывает шаг. Не нашёл ни одного поля — сообщение уходит ассистенту как раньше.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from doc_table import MONTHS
from engine import BUSINESS_TZ

STOP = {"по", "до", "в", "на", "после", "через", "дней", "срок", "оплатить", "ссылка", "наша"}
NUM = re.compile(r"(\d[\d\s]*(?:[.,]\d+)?)")
DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
D_MONTH = re.compile(r"\b(\d{1,2})\s+([а-яё]{3,})(?:\s+(\d{4}))?", re.I)
ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
RELATIVE = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
WEEKDAYS = ("понедельник[ау]?", "вторник[ау]?", "сред[ауые]", "четверг[ау]?", "пятниц[ауыеи]", "суббот[ауые]",
            "воскресень[еяю]")
WORD = "(" + "|".join([*RELATIVE, *WEEKDAYS]) + ")"
# Слово вместо числа берём, только если им фраза кончается: «аванс до пятницы», но не «завтра узнаю про аванс».
SPOKEN = re.compile(rf"\b{WORD}\s*[.!]?$", re.I)
BARE = re.compile(rf"^(?:(?:оплатить|оплата|срок|до|в|во|на|к|ко|следующ\w+)\s+)*{WORD}\s*[.!]?$", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
URL = re.compile(r"https?://\S+")
NEG = re.compile(r"\b(?:не|нет|без)\b", re.I)


def stems(label: str) -> list[str]:
    """Ключевые слова подписи: «Аванс по договору» → [«аванс», «догов»] (первые 5 букв)."""
    words = [w for w in re.findall(r"[а-яёa-z0-9]+", label.lower()) if w not in STOP and len(w) > 2]
    return [w[:5] for w in words]


def clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[,;\n]|\.(?!\d)|\s+и\s+(?=[а-яё]+\s)", text) if c.strip()]


def about(clause: str, f: dict) -> bool:
    low = clause.lower()
    date_words = {"borderDate": r"границ", "readyDate": r"достав|прибыт", "productionDue": r"погруз|готовност|изготовлен"}
    if f.get("key") in date_words and re.search(date_words[f["key"]], low):
        return True
    return any(s in low for s in stems(f["label"])[:1]) or any(
        c.lower()[:5] in low for c in f.get("choices") or [] if not NEG.match(c))


def pick_choice(clause: str, choices: list[str]) -> str | None:
    """Вариант из списка по тексту. «Не нужен», «без аванса», «аванса нет» — вариант с «Не», если он есть."""
    low = clause.lower()
    negative = next((c for c in choices if NEG.match(c)), None)
    if negative and NEG.search(low):
        return negative
    for choice in choices:
        if choice != negative and all(w[:5] in low for w in choice.lower().split()):
            return choice
    return None


def spoken_date(clause: str, today: date) -> str | None:
    """«Завтра», «до пятницы»: день недели — ближайший после сегодня. «В следующую пятницу» — пятница следующей
    календарной недели. «Не завтра» не угадываем."""
    if not (m := SPOKEN.search(clause)) or re.search(r"\bне\b", clause, re.I):
        return None
    word = m.group(1).lower()
    following = re.search(r"\bследующ", clause, re.I)
    if following and (word in RELATIVE or not re.search(rf"\bследующ\w+\s+{word}", clause, re.I)):
        return None
    if word in RELATIVE:
        return (today + timedelta(days=RELATIVE[word])).isoformat()
    weekday = next(i for i, pattern in enumerate(WEEKDAYS) if re.fullmatch(pattern, word))
    if following:
        return (today + timedelta(days=7 - today.weekday() + weekday)).isoformat()
    return (today + timedelta(days=(weekday - today.weekday()) % 7 or 7)).isoformat()


# Похоже на срок («в следующую пятницу», «в конце декабря», «15-го», «32.13»), но числом не названо.
DATEISH = re.compile(r"вчера|завтра|сегодня|понедельник|вторник|\bсред[ауые]\b|четверг|пятниц|суббот|воскресен|"
                     r"недел|месяц|\bконц[еау]\b|\bначал[еау]\b|январ|феврал|март|апрел|\bма[яйе]\b|июн|июл|август|"
                     r"сентябр|октябр|ноябр|декабр|\d{1,2}-?го\b|\b\d{1,2}[./]\d{1,2}\b|\bдо\s+\d{1,2}$", re.I)
REQUEST = re.compile(r"\s*(?:напомни|уточни|проверь|покажи|напиши|расскажи|составь|подскажи|узнай|спроси|дай|сделай)",
                     re.I)


def unread_dates(text: str, fields: list[dict], found: dict, today: date | None = None) -> list[dict]:
    """Поля-даты, про которые в сообщении написали срок, а разобрать его не вышло. Такое нельзя отдавать
    ассистенту: он отвечает, будто записал, хотя в карточке ничего не изменилось."""
    if REQUEST.match(text):
        return []
    today = today or datetime.now(BUSINESS_TZ).date()
    out = []
    for f in fields:
        if f.get("type") != "date" or f["key"] in found:
            continue
        key = (stems(f["label"]) or [f["label"].lower()[:5]])[0]  # у «Оплатить до» все слова служебные
        if any(key in c.lower() and DATEISH.search(c) and not (parse_date(c, today) or spoken_date(c, today))
               for c in clauses(text)):
            out.append(f)
    return out


def parse_date(clause: str, today: date) -> str | None:
    if (m := ISO.search(clause)):
        y, mth, d = m.group(1), int(m.group(2)), int(m.group(3))
    elif (m := DMY.search(clause)):
        d, mth, y = int(m.group(1)), int(m.group(2)), m.group(3)
    elif (m := D_MONTH.search(clause)) and (mth := next((v for k, v in MONTHS.items()
                                                         if m.group(2).lower().startswith(k)), 0)):
        d, y = int(m.group(1)), m.group(3)
    else:
        return None
    try:
        year = int(y) + (2000 if y and len(y) == 2 else 0) if y else today.year
        day = date(year, mth, d)
        if not y and (today - day).days > 60:  # «15.01» в декабре — это следующий январь
            day = date(year + 1, mth, d)
        return day.isoformat()
    except ValueError:
        return None


def parse(text: str, fields: list[dict], today: date | None = None) -> dict:
    """Значения полей, которые явно названы в тексте. Ключ — поле, значение — как его ждёт карточка."""
    today = today or datetime.now(BUSINESS_TZ).date()  # сервер живёт по UTC: «завтра» считаем по Астане
    found: dict = {}
    parts = clauses(text)
    for f in fields:
        kind = f.get("type") or "text"
        mine = [c for c in parts if about(c, f)]
        if kind in ("bool", "select"):
            for c in mine:
                if (v := pick_choice(c, f["choices"])):
                    found[f["key"]] = v
                    break
            yes = [ch for ch in f["choices"] if not NEG.match(ch)]
            if f["key"] not in found and len(yes) == 1 and len(f["choices"]) == 2 and any(
                    re.search(r"\d", c) or spoken_date(c, today) for c in mine):
                found[f["key"]] = yes[0]  # «аванс 30% за 5 дней» — раз есть условия, аванс нужен
        elif kind == "date":
            dates = [v for c in parts if (v := parse_date(c, today) or (BARE.match(c) and spoken_date(c, today)))]
            single = len(dates) == 1 and sum((o.get("type") == "date") for o in fields) == 1
            for c in mine:
                if (v := parse_date(c, today) or spoken_date(c, today)):
                    found[f["key"]] = v
                    break
            else:
                if single:  # «…, оплатить до 20 декабря» отдельной фразой: дата одна и поле даты одно
                    found[f["key"]] = dates[0]
        elif kind == "number":
            # «оплата 20 дней», «20 дней после поставки»: у поля «…, дней» число рядом со словом «дн»
            days = "дн" in f["label"].lower()
            others = [o for o in fields if o is not f]
            loose = [c for c in parts if re.search(r"\d+\s*(?:раб\w*\s+|банк\w*\s+|кал\w*\s+)?дн", c)
                     and not any(about(c, o) for o in others)] if days else []  # «аванс 5 дней» — не это поле
            for c in mine + loose:
                if parse_date(c, today):
                    continue  # «оплатить до 20 декабря» — это дата, а не число дней
                if (m := NUM.search(c)):
                    found[f["key"]] = re.sub(r"\s", "", m.group(1)).replace(",", ".")
                    break
        elif f.get("link"):
            if (m := URL.search(text)):
                found[f["key"]] = m.group(0)
        elif "почт" in f["label"].lower() or "email" in f["key"].lower():
            if (m := EMAIL.search(text)):
                found[f["key"]] = m.group(0)
        else:
            # Текстовое поле — только «подпись: значение», иначе не угадываем.
            stem = (stems(f["label"]) or [""])[0]
            m = re.search(rf"{re.escape(stem)}[а-яё]*(?:\s+[а-яё]+){{0,3}}?\s*[:—–-]\s*([^;\n]+)", text, re.I) if stem else None
            if m:
                found[f["key"]] = m.group(1).strip(" .,")
    return found


def looks_like_question(text: str) -> bool:
    return "?" in text or bool(re.match(r"\s*(?:как|что|когда|почему|зачем|где|кто|сколько|какой|какие|можно)\b",
                                        text, re.I))
