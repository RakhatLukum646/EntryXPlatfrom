"""Offline classifier for explicit door orders in the local CRM test stack only."""

import re


def detect_category(sample_rows: list[str]) -> str:
    evidence = re.compile(r"\b(?:двер[ьиная]\w*|дпм|дмп|дсн|door[s]?)\b", re.I)
    if sample_rows and all(evidence.search(s) for s in sample_rows):
        return "steel_doors"
    raise ValueError(
        "Для автономного режима нужны явные наименования дверей во всех позициях образца."
    )
