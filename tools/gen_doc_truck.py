"""Собирает воркфлоу Dify «Документы машины» в dify-apps/doc-truck.yml.

Мост отправляет фото или pdf из шага 3/5 (техпаспорт, удостоверение водителя, реквизиты перевозчика),
модель смотрит на файл, называет, что это за документ, и переписывает из него данные для договора и доверенности.
Запуск:  python tools/gen_doc_truck.py [--provider langgenius/gemini/google --model gemini-3.5-flash-lite]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from gen_doc_seal import build as build_seal

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dify-apps" / "doc-truck.yml"
APP_NAME = "doc-truck"

PROMPT = """Посмотри на приложенный файл. Это должен быть один из документов перевозчика: техпаспорт
(свидетельство о регистрации) тягача или прицепа, водительское удостоверение либо удостоверение личности водителя,
реквизиты перевозчика.

Сначала определи, что это. Если это другой документ (меню, договор, счёт, случайное фото) — "other".
Если снимок размыт, обрезан и понять нельзя — "unclear".

Потом перепиши данные ровно так, как они напечатаны. Не угадывай и не дополняй: чего не видно — пустая строка.

Ответь строго JSON, без пояснений вокруг:
{
  "doc_type": "truck_passport" | "driver_license" | "carrier_requisites" | "other" | "unclear",
  "plates": ["госномера тягача и прицепа"],
  "vin": "VIN",
  "vehicle": "марка и модель",
  "driver_name": "ФИО водителя",
  "driver_iin": "ИИН водителя, 12 цифр",
  "license_number": "номер удостоверения",
  "license_until": "срок действия ДД.ММ.ГГГГ",
  "bin": "БИН или ИИН перевозчика",
  "bank": "банк",
  "iik": "счёт (IBAN)",
  "bik": "БИК",
  "address": "адрес перевозчика"
}"""


def build(provider: str, model_name: str) -> dict:
    """Тот же граф, что у doc-seal (файл → модель с vision → ответ), другой запрос и имя выхода."""
    app = build_seal(provider, model_name)
    app["app"].update({"name": APP_NAME, "icon": "🚚", "description":
                       "Что за документ машины или водителя и данные из него. Вызывает мост Entryx. "
                       "Сгенерировано tools/gen_doc_truck.py."})
    nodes = {n["id"]: n["data"] for n in app["workflow"]["graph"]["nodes"]}
    nodes["start"]["variables"][0]["label"] = "Документ (pdf или фото)"
    nodes["seal"]["title"] = "Документ машины"
    nodes["seal"]["prompt_template"][0]["text"] = PROMPT
    nodes["end"]["outputs"][0]["variable"] = "truck"
    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="langgenius/gemini/google")
    ap.add_argument("--model", default="gemini-3.5-flash-lite")
    args = ap.parse_args()
    OUT.write_bytes(yaml.safe_dump(build(args.provider, args.model), allow_unicode=True, sort_keys=False,
                                   width=1000).encode("utf-8"))
    print("wrote", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
