"""Меняет модель Gemini в уже импортированных приложениях entryx-* и doc-reader, не перезаписывая их из dify-apps/.

Берёт черновик приложения так же, как редактор Dify, заменяет только имя модели в узлах, сохраняет и публикует.
Прежний черновик каждого приложения сохраняется в .secrets/dify-model-backup/.
(Экспорт DSL не используем: новые версии Dify отдают его zip-архивом.)

Запуск:  .venv/bin/python tools/dify_set_model.py [--from gemini-flash-latest --to gemini-3.5-flash-lite]
"""

from __future__ import annotations

import argparse
import json

import dify_setup as d

BACKUP = d.ROOT / ".secrets" / "dify-model-backup"


def swap(node, old: str, new: str) -> int:
    """Заменяет имя модели во всех настройках модели графа (`{provider, name}`), возвращает число замен."""
    count = 0
    if isinstance(node, dict):
        if node.get("name") == old and "provider" in node:
            node["name"] = new
            count += 1
        count += sum(swap(v, old, new) for v in node.values())
    elif isinstance(node, list):
        count += sum(swap(v, old, new) for v in node)
    return count


def update(c, app: dict, old: str, new: str) -> str:
    path = f"/apps/{app['id']}/workflows/draft"
    draft = c.req("GET", path)
    before = json.dumps(draft, ensure_ascii=False)
    count = swap(draft["graph"], old, new)
    if not count:
        return "без изменений"
    BACKUP.mkdir(parents=True, exist_ok=True)
    backup = BACKUP / f"{app['name']}-{app['id'][:8]}.json"
    if not backup.exists():
        backup.write_text(before, encoding="utf-8")
        backup.chmod(0o600)
    # Переменные окружения не передаём: без них Dify оставляет прежние.
    c.req("POST", path, json={"graph": draft["graph"], "features": draft["features"], "hash": draft["hash"],
                              "conversation_variables": draft.get("conversation_variables") or []})
    c.req("POST", f"/apps/{app['id']}/workflows/publish", json={"marked_name": "", "marked_comment": ""})
    return f"модель заменена ({count}), опубликовано"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="old", default="gemini-flash-latest")
    ap.add_argument("--to", dest="new", default="gemini-3.5-flash-lite")
    args = ap.parse_args()
    c = d.Console(d.ACC["DIFY_URL"], d.ACC["DIFY_EMAIL"], d.ACC["DIFY_PASSWORD"])
    for app in c.req("GET", "/apps", params={"page": 1, "limit": 100})["data"]:
        if app["mode"] not in ("workflow", "advanced-chat"):
            continue
        if not (app["name"].startswith("entryx-") or app["name"] == "doc-reader"):
            continue
        try:
            print(f"{app['name']}: {update(c, app, args.old, args.new)}")
        except Exception as exc:  # одно приложение не должно останавливать остальные
            print(f"{app['name']}: ошибка — {exc}")


if __name__ == "__main__":
    main()
