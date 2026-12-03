"""Меняет модель Gemini в уже импортированных приложениях entryx-* и doc-reader, не перезаписывая их из dify-apps/.

Берёт приложение из Dify как есть (экспорт DSL), заменяет только имя модели, загружает обратно и публикует.
Прежняя версия каждого приложения сохраняется в .secrets/dify-model-backup/.

Запуск:  .venv/bin/python tools/dify_set_model.py [--from gemini-flash-latest --to gemini-3.5-flash-lite]
"""

from __future__ import annotations

import argparse
import re

import dify_setup as d

BACKUP = d.ROOT / ".secrets" / "dify-model-backup"


def swap(dsl: str, old: str, new: str) -> tuple[str, int]:
    return re.subn(rf"^(\s*name:\s*){re.escape(old)}[ \t]*$", rf"\g<1>{new}", dsl, flags=re.M)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="old", default="gemini-flash-latest")
    ap.add_argument("--to", dest="new", default="gemini-3.5-flash-lite")
    args = ap.parse_args()
    c = d.Console(d.ACC["DIFY_URL"], d.ACC["DIFY_EMAIL"], d.ACC["DIFY_PASSWORD"])
    BACKUP.mkdir(parents=True, exist_ok=True)
    for a in c.req("GET", "/apps", params={"page": 1, "limit": 100})["data"]:
        if not (a["name"].startswith("entryx-") or a["name"] == "doc-reader"):
            continue
        dsl = c.req("GET", f"/apps/{a['id']}/export", params={"include_secret": "true"})["data"]
        changed, count = swap(dsl, args.old, args.new)
        if not count:
            print(f"{a['name']}: без изменений")
            continue
        backup = BACKUP / f"{a['name']}-{a['id'][:8]}.yml"
        if not backup.exists():
            backup.write_text(dsl, encoding="utf-8")
            backup.chmod(0o600)
        res = c.req("POST", "/apps/imports", json={"mode": "yaml-content", "yaml_content": changed, "app_id": a["id"]})
        if res.get("status") == "pending":
            res = c.req("POST", f"/apps/imports/{res['id']}/confirm")
        if res.get("status") not in ("completed", "completed-with-warnings"):
            print(f"{a['name']}: не загрузилось ({res.get('status')}) {res.get('error') or ''}")
            continue
        c.req("POST", f"/apps/{a['id']}/workflows/publish", json={"marked_name": "", "marked_comment": ""})
        print(f"{a['name']}: модель заменена ({count}), опубликовано")


if __name__ == "__main__":
    main()
