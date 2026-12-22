"""Названия сделок: «ЖК Атлант · ENX-152» и части разделённой — «ЖК-1 · 200 из 500»."""
import re

PART = re.compile(r"^\d+ из \d+$")


def short_name(name: str | None) -> str:
    """«ЖК Атлант · ENX-152» → «ЖК Атлант». «N из M» остаётся: без него две части заказа не различить."""
    pieces = [p.strip() for p in (name or "Сделка").split(" · ")]
    part = next((p for p in pieces[1:] if PART.match(p)), "")
    return f"{pieces[0]} · {part}" if part else pieces[0]


def part_name(name: str | None, doors: int, total: int) -> str:
    """Название части заказа: прежняя пометка «N из M» заменяется новой."""
    pieces = [p.strip() for p in (name or "Сделка").split(" · ") if not PART.match(p.strip())]
    return " · ".join([pieces[0], f"{doors} из {total}", *pieces[1:]])


# Похожие названия объектов: регистр, пробелы, кавычки и «ЖК» не считаются, кириллица и латиница — одно.
_LATIN = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюяәғқңөұүһі",
                  ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                   "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya",
                   "a", "g", "k", "n", "o", "u", "u", "h", "i"]))
_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}


def _name_parts(name):
    """(основа, уточнения). Цифры, очередь и блок одной буквой сравниваются только точно."""
    words = re.findall(r"\d+|[^\W\d_]+", str(name or "").casefold().replace("ё", "е"))
    words = [w for w in words if w not in ("жк", "zhk")]
    exact = [w.isdigit() or len(w) == 1 or w in _ROMAN for w in words]
    latin = ["".join(_LATIN.get(c, c) for c in w) for w in words]
    return ("".join(w for w, fixed in zip(latin, exact) if not fixed),
            tuple(w for w, fixed in zip(latin, exact) if fixed))


def _distance(a, b):
    """Правки с перестановкой соседних букв как одной."""
    rows = [list(range(len(b) + 1))]
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            best = min(rows[i - 1][j] + 1, row[j - 1] + 1, rows[i - 1][j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                best = min(best, rows[i - 2][j - 2] + 1)
            row.append(best)
        rows.append(row)
    return rows[-1][-1]


def similar_names(first, second):
    a, b = _name_parts(first), _name_parts(second)
    if a[1] != b[1] or not (a[0] or a[1]) or not (b[0] or b[1]):
        return False
    if a[0] == b[0]:
        return True
    if not a[0] or not b[0]:
        return False
    length = min(len(a[0]), len(b[0]))
    allowed = 0 if length < 3 else 1 if length <= 4 else 2
    return _distance(a[0], b[0]) <= allowed
