"""Собирает воркфлоу Dify «Разбор документа» в dify-apps/doc-reader.yml.

Мост отправляет документ сделки, воркфлоу возвращает полный текст и короткую выжимку (JSON).
Две ветки по входу:
  файл (xlsx/xls/docx/pdf) — Document Extractor и код bridge/doc_table.py: таблица позиций, итоги,
    номер, дата, стороны. Без модели, доли секунды. Если pdf оказался сканом (текста почти нет),
    выжимка говорит need_ocr=true — мост распознаёт его Google Vision и присылает текст второй веткой;
  текст (OCR от моста) — тот же код; модель зовётся, только если в распознанном тексте таблица
    не нашлась (Vision отдаёт таблицу скана построчно, без колонок).

Байты файла Dify в узел Code не передаёт (File не сериализуется), поэтому OCR делает мост.
Каждый запуск виден в Dify: Логи → по узлам.
Запуск:  python tools/gen_doc_reader.py [--provider langgenius/gemini/google --model gemini-3.5-flash-lite]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from gen_dify_apps import edge, node

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dify-apps" / "doc-reader.yml"
TABLE_CODE = ROOT / "bridge" / "doc_table.py"  # тот же код проверяют тесты моста
# Имя без «entryx-»: dify_setup.py считает entryx-* чатами агентов и переименовывает прочие в архив.
APP_NAME = "doc-reader"
MAX_TEXT = 300_000

SUMMARY_PROMPT = """Ты разбираешь документ сделки Entryx (поставка и монтаж дверей).
Тип документа в сделке: {{#start.kind#}}. Файл: {{#start.name#}}. Текст распознан OCR со скана или фото:
таблицы в нём идут построчно, ячейки могут быть разорваны по строкам.

Верни ТОЛЬКО JSON без пояснений и без ```:
{
  "doc_type": "что это за документ по содержанию (спецификация, КП, счёт, накладная, договор, акт, платёжка, другое)",
  "number": "номер документа или null",
  "date": "дата документа ДД.ММ.ГГГГ или null",
  "parties": ["организации и ИП из документа: продавец, покупатель, перевозчик"],
  "items": [{"name": "наименование", "size": "размер или null", "qty": число или null, "unit": "шт/м2/компл или null", "price": число или null, "sum": число или null}],
  "totals": {"positions": число строк-позиций, "qty": общее количество изделий или null, "sum": итоговая сумма или null, "currency": "KZT/RUB/... или null"},
  "notes": ["до 3 коротких фраз: что важно для сделки (сроки, условия оплаты, расхождения, неразборчивые места)"],
  "readable": true или false,
  "method": "ocr"
}

Правила:
- Бери только то, что есть в тексте. Чего нет — null. Не придумывай и не пересчитывай.
- В items — позиции-изделия, не справочники и не варианты выбора. Больше 150 позиций — первые 150, totals по всему документу.
- Если текст пустой или это не документ — readable: false, items: [].

Текст документа:
{{#start.text#}}"""


def model_cfg(provider: str, name: str, thinking: str) -> dict:
    # У gemini-3.5+ нет температуры, зато есть thinking_level; у 2.5 — наоборот.
    params: dict = {} if name.startswith("gemini-3.") else {"temperature": 0.1}
    if name.startswith("gemini-3") or name.endswith("-latest"):
        params["thinking_level"] = thinking
    return {"completion_params": params, "mode": "chat", "name": name, "provider": provider}


def llm(title: str, prompts: list[tuple[str, str]], model: dict) -> dict:
    return {
        "context": {"enabled": False, "variable_selector": []},
        "model": model,
        "prompt_template": [{"role": role, "text": text} for role, text in prompts],
        "title": title, "type": "llm", "variables": [],
        # Gemini иногда отвечает 503 «high demand»: Dify сам повторит узел.
        "retry_config": {"retry_enabled": True, "max_retries": 5, "retry_interval": 5000},
        "vision": {"enabled": False},
    }


def cond(var: list[str], op: str, value: str, cid: str, kind: str = "string") -> dict:
    return {"comparison_operator": op, "id": cid, "value": value, "varType": kind, "variable_selector": var}


def code_node(title: str, text_selector: list[str], ext_selector: list[str]) -> dict:
    return {
        "title": title, "type": "code", "code_language": "python3", "code": TABLE_CODE.read_text(encoding="utf-8"),
        "variables": [{"variable": "text", "value_selector": text_selector},
                      {"variable": "ext", "value_selector": ext_selector}],
        "outputs": {k: {"type": t, "children": None}
                    for k, t in (("chars", "number"), ("positions", "number"), ("summary", "string"))},
    }


def build(provider: str, model_name: str) -> dict:
    def var(name: str, label: str, kind: str = "text-input", max_length: int = 256) -> dict:
        return {"label": label, "max_length": max_length, "options": [], "required": False, "type": kind, "variable": name}

    nodes = [
        node("start", 30, 280, {"title": "Start", "type": "start", "variables": [
            {"label": "Файл (xlsx, pdf…)", "variable": "file", "type": "file", "required": False,
             "allowed_file_types": ["document"], "allowed_file_extensions": [],
             "allowed_file_upload_methods": ["local_file", "remote_url"]},
            var("text", "Текст после OCR (присылает мост для сканов и фото)", "paragraph", MAX_TEXT),
            var("ext", "Расширение без точки: xlsx, pdf; ocr — для текста"),
            var("kind", "Тип документа в сделке (spec, dispatch_invoice…)"),
            var("name", "Имя файла"),
        ]}),
        node("route", 330, 280, {"title": "Файл или текст OCR?", "type": "if-else", "cases": [
            {"case_id": "ocr", "id": "ocr", "logical_operator": "and",
             "conditions": [cond(["start", "text"], "not empty", "", "c_text")]},
        ]}),
        # Ветка файла
        node("extract", 630, 420, {"title": "Текст из файла", "type": "document-extractor",
                                   "variable_selector": ["start", "file"], "is_array_file": False}),
        node("parse", 930, 420, code_node("Таблица без модели", ["extract", "text"], ["start", "ext"])),
        # Ветка OCR-текста
        node("parse_ocr", 630, 140, code_node("Таблица в тексте OCR", ["start", "text"], ["start", "ext"])),
        node("found", 930, 140, {"title": "Таблица нашлась?", "type": "if-else", "cases": [
            {"case_id": "yes", "id": "yes", "logical_operator": "and",
             "conditions": [cond(["parse_ocr", "positions"], ">", "0", "c_pos", "number")]},
        ]}),
        node("summary", 1230, 40, llm("Выжимка текста OCR (модель)", [("system", SUMMARY_PROMPT), ("user", "Верни JSON.")],
                                      model_cfg(provider, model_name, "Low"))),
        # Агрегатор берёт первую переменную, чей узел выполнялся: порядок важен.
        node("text_out", 1530, 280, {"title": "Текст документа", "type": "variable-aggregator", "output_type": "string",
                                     "variables": [["extract", "text"], ["start", "text"]]}),
        node("summary_out", 1830, 280, {"title": "Выжимка", "type": "variable-aggregator", "output_type": "string",
                                        "variables": [["summary", "text"], ["parse_ocr", "summary"], ["parse", "summary"]]}),
        node("end", 2130, 280, {"title": "End", "type": "end", "outputs": [
            {"variable": "text", "value_selector": ["text_out", "output"]},
            {"variable": "summary", "value_selector": ["summary_out", "output"]},
        ]}),
    ]
    edges = [
        edge("start", "start", "route", "if-else"),
        edge("route", "if-else", "parse_ocr", "code", "ocr"),
        edge("route", "if-else", "extract", "document-extractor", "false"),
        edge("extract", "document-extractor", "parse", "code"),
        edge("parse", "code", "text_out", "variable-aggregator"),
        edge("parse_ocr", "code", "found", "if-else"),
        edge("found", "if-else", "text_out", "variable-aggregator", "yes"),
        edge("found", "if-else", "summary", "llm", "false"),
        edge("summary", "llm", "text_out", "variable-aggregator"),
        edge("text_out", "variable-aggregator", "summary_out", "variable-aggregator"),
        edge("summary_out", "variable-aggregator", "end", "end"),
    ]
    return {
        "app": {
            "description": "Разбор документа сделки: таблицы и текст кодом без модели; сканы и фото — OCR Google Vision "
                           "в мосте, затем сюда текстом. Вызывает мост Entryx. Сгенерировано tools/gen_doc_reader.py.",
            "icon": "📄", "icon_background": "#E6EBFB", "icon_type": "emoji", "mode": "workflow",
            "name": APP_NAME, "use_icon_as_answer_icon": False,
        },
        "dependencies": [],
        "kind": "app",
        "version": "0.7.0",
        "workflow": {
            "conversation_variables": [], "environment_variables": [],
            "features": {
                "file_upload": {"enabled": False}, "opening_statement": "", "retriever_resource": {"enabled": False},
                "sensitive_word_avoidance": {"enabled": False}, "speech_to_text": {"enabled": False},
                "suggested_questions": [], "suggested_questions_after_answer": {"enabled": False},
                "text_to_speech": {"enabled": False, "language": "", "voice": ""},
            },
            "graph": {"edges": edges, "nodes": nodes, "viewport": {"x": 0, "y": 0, "zoom": 0.6}},
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="langgenius/gemini/google")
    ap.add_argument("--model", default="gemini-3.5-flash-lite")
    args = ap.parse_args()
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(yaml.safe_dump(build(args.provider, args.model), allow_unicode=True, sort_keys=False, width=1000),
                   encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
