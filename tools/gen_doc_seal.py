"""Собирает воркфлоу Dify «Подпись и печать» в dify-apps/doc-seal.yml.

Мост отправляет сам файл договора (pdf или фото), модель смотрит на страницы и отвечает только одно:
есть ли подписи сторон и печать заказчика. Текст, условия и таблицы сюда не относятся — их читает doc-reader
кодом. Файл идёт в модель как документ (Gemini читает pdf постранично как изображения).
Запуск:  python tools/gen_doc_seal.py [--provider langgenius/gemini/google --model gemini-3.5-flash-lite]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from gen_dify_apps import edge, node
from gen_doc_reader import llm, model_cfg

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dify-apps" / "doc-seal.yml"
APP_NAME = "doc-seal"

PROMPT = """Посмотри на приложенный документ — договор между нашей компанией (поставщик дверей) и заказчиком.
Нужно только одно: есть ли на нём подписи и печати. Содержание договора не пересказывай.

Ищи на всех страницах, особенно в конце, в блоке «Реквизиты и подписи сторон». Подпись — рукописный росчерк
или отметка ЭЦП; напечатанное «______ / Иванов И.И.» без росчерка — это НЕ подпись. Печать — круглый или
прямоугольный оттиск. Если страница размыта или обрезана и понять нельзя — "unclear", не угадывай.

Ответь строго JSON, без пояснений вокруг:
{
  "customer_signature": "yes" | "no" | "unclear",
  "supplier_signature": "yes" | "no" | "unclear",
  "customer_stamp": "yes" | "no" | "unclear",
  "supplier_stamp": "yes" | "no" | "unclear",
  "comment": "одна короткая фраза по-русски, только если что-то не так (нет подписи, размыто), иначе пустая строка"
}"""


def build(provider: str, model_name: str) -> dict:
    seal = llm("Подпись и печать", [("user", PROMPT)], model_cfg(provider, model_name, "Low"))
    # Файл — в модель как изображение/документ (vision), а не текстом.
    seal["vision"] = {"enabled": True, "configs": {"detail": "high", "variable_selector": ["start", "file"]}}
    nodes = [
        node("start", 30, 280, {"title": "Start", "type": "start", "variables": [
            {"label": "Договор (pdf или фото)", "variable": "file", "type": "file", "required": True,
             "allowed_file_types": ["document", "image"], "allowed_file_extensions": [],
             "allowed_file_upload_methods": ["local_file", "remote_url"]},
        ]}),
        node("seal", 330, 280, seal),
        node("end", 630, 280, {"title": "End", "type": "end", "outputs": [
            {"variable": "seal", "value_selector": ["seal", "text"]}]}),
    ]
    edges = [edge("start", "start", "seal", "llm"), edge("seal", "llm", "end", "end")]
    return {
        "app": {"description": "Есть ли на договоре подписи сторон и печать заказчика: файл смотрит модель. "
                               "Вызывает мост Entryx. Сгенерировано tools/gen_doc_seal.py.",
                "icon": "🖋️", "icon_background": "#E6EBFB", "icon_type": "emoji", "mode": "workflow",
                "name": APP_NAME, "use_icon_as_answer_icon": False},
        "dependencies": [], "kind": "app", "version": "0.7.0",
        "workflow": {
            "conversation_variables": [], "environment_variables": [],
            "features": {
                "file_upload": {"enabled": False}, "opening_statement": "", "retriever_resource": {"enabled": False},
                "sensitive_word_avoidance": {"enabled": False}, "speech_to_text": {"enabled": False},
                "suggested_questions": [], "suggested_questions_after_answer": {"enabled": False},
                "text_to_speech": {"enabled": False, "language": "", "voice": ""},
            },
            "graph": {"edges": edges, "nodes": nodes, "viewport": {"x": 0, "y": 0, "zoom": 0.8}},
        },
    }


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
