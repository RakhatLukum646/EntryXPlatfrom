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
