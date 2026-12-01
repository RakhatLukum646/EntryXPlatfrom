"""Сервис ПТО по кнопке в карточке: перевод спецификации в формат завода и сравнение спецификации с КП.

Сам по себе ничего не отправляет: файлы уходят в ПТО только когда человек нажал кнопку.
Настройки (bridge/.env): PTO_API (…/api), PTO_LOGIN, PTO_PASSWORD; PTO_HOST — если ПТО ждёт другой Host.
Без них в карточке остаётся только ссылка на сервис.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from engine import PROCESS, STAGES, STEP_CATALOG, Engine, options_of, step_of

log = logging.getLogger("entryx.pto")

# Форматы, которые принимает ПТО для каждого вида обработки.
ALLOWED = {"convert": (".xlsx", ".xls", ".pdf"), "specification": (".xlsx", ".pdf")}
RESULT_NAMES = {"result:comparison_report": "Отчёт сравнения", "result:highlighted_spec": "Спецификация с отметками"}


class Client:
    """Вход по сессии (как в браузере): кука + CSRF."""

    def __init__(self, api: str, login: str, password: str, host: str = "") -> None:
        self.api, self.login, self.password = api.rstrip("/"), login, password
        parts = urlsplit(self.api)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.http = httpx.Client(timeout=60, headers={"Host": host} if host else {})

    @classmethod
    def from_env(cls) -> "Client | None":
        api, login, password = (os.getenv(k, "").strip() for k in ("PTO_API", "PTO_LOGIN", "PTO_PASSWORD"))
        return cls(api, login, password, os.getenv("PTO_HOST", "").strip()) if api and login and password else None

    def _login(self) -> None:
        self.http.cookies.clear()
        res = self.http.post(f"{self.api}/auth/login/", data={"email": self.login, "password": self.password})
        if res.status_code != 200:
            raise RuntimeError(f"ПТО не пустил мост: код {res.status_code}")

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in (1, 2):
            if not self.http.cookies:
                self._login()
            headers = {"X-CSRFToken": self.http.cookies.get("csrftoken", ""), "Referer": self.origin + "/"}
            res = self.http.request(method, url, headers=headers, **kwargs)
            if res.status_code in (401, 403) and attempt == 1:
                self.http.cookies.clear()  # сессия истекла — входим заново
                continue
            break
        if res.status_code >= 400:
            raise RuntimeError(f"ПТО ответил {res.status_code}: {res.text[:300]}")
        return res

    def create(self, kind: str, title: str, files: list[tuple[str, bytes]]) -> dict:
        parts = {role: item for role, item in zip(("primary_file", "secondary_file"), files)}
        return self._request("POST", f"{self.api}/specflow/runs/", files=parts,
                             data={"service_kind": kind, "title": title[:255]}).json()

    def get(self, run_id: str) -> dict:
        return self._request("GET", f"{self.api}/specflow/runs/{run_id}/").json()

    def download(self, path: str) -> bytes:
        return self._request("GET", self.origin + path).content


class Pto:
    def __init__(self, engine: Engine, client: Client | None, files_dir: Path, public_url: str) -> None:
        self.engine, self.client, self.files_dir, self.public_url = engine, client, files_dir, public_url
        self._starting = threading.Lock()  # два нажатия одновременно (две вкладки) не должны дать два прогона
        engine.before_apply = self.before_answer
        store = engine.store
        with store.lock:
            store.db.execute(
                "create table if not exists pto_run(id text primary key, task_id text, deal_id text, role text,"
                " status text, error text, docs text, at text)")
            store.db.commit()

    def last(self, task_id: str) -> dict | None:
        row = self.engine.store.db.execute(
            "select id, status, error, docs from pto_run where task_id=? order by rowid desc limit 1", (task_id,)).fetchone()
        return {"id": row[0], "status": row[1], "error": row[2], "files": json.loads(row[3] or "[]")} if row else None

    def result_ids(self, deal_id: str) -> set[str]:
        return {d["id"] for (docs,) in self.engine.store.db.execute(
            "select docs from pto_run where deal_id=? and status='done'", (deal_id,)) for d in json.loads(docs or "[]")}

    def before_answer(self, row: tuple, idx: int) -> None:
        """Кнопка «использовать перевод» (`use_pto`): ждём результат и дальше по процессу идёт переведённый файл."""
        step = step_of(row) or {}
        options = options_of(STEP_CATALOG.get(step.get("id")) or step)
        if not 0 <= idx < len(options) or not options[idx].get("use_pto"):
            return
        run = self.last(row[0])
        if not run:
            return  # ПТО по желанию: не запускали — идём как раньше
        if run["status"] == "running":
            raise ValueError("ПТО ещё переводит спецификацию. Дождитесь результата и нажмите ещё раз.")
        if run["status"] == "done":
            store = self.engine.store
            with store.lock:
                for doc in run["files"]:
                    store.db.execute("update doc set kind='spec', at=? where id=?",
                                     (datetime.now(timezone.utc).isoformat(timespec="seconds"), doc["id"]))
                store.db.commit()

    def start(self, task_id: str, files: list[tuple[str, bytes]]) -> None:
        with self._starting:
            self._start(task_id, files)

    def _start(self, task_id: str, files: list[tuple[str, bytes]]) -> None:
        """Кнопка «…в ПТО»: спецификация заказчика берётся из сделки, КП завода человек выбирает сам."""
        if not self.client:
            raise ValueError("Мост не настроен на сервис ПТО: нет PTO_API, PTO_LOGIN, PTO_PASSWORD.")
        store = self.engine.store
        row = store.task_row(task_id)
        step = step_of(row) if row else None
        service = (STEP_CATALOG.get((step or {}).get("id")) or step or {}).get("pto")
        if not service:
            raise ValueError("В этой задаче сервис ПТО не нужен.")
        if (self.last(task_id) or {}).get("status") == "running":
            raise ValueError("ПТО уже обрабатывает файлы по этой задаче.")
        deal_id, role, kind = row[1], row[4], service["kind"]
        deal = self.engine.crm.get("opportunities", deal_id) or {}
        if task_id not in store.open_task_ids():
            raise ValueError("Эта задача уже закрыта.")
        if service.get("when") and not deal.get(service["when"]):
            raise ValueError("Для этой сделки сервис ПТО здесь не используется.")
        if STAGES.get(deal.get("stage"), {}).get("service"):
            raise ValueError("Сделка отложена или отменена: файлы в ПТО не отправляю.")
        specs = store.docs(deal_id, "spec")
        path = next((self.files_dir / deal_id).glob(f"{specs[-1]['id']}_*"), None) if specs else None
        if not path:
            raise ValueError("В сделке нет спецификации заказчика: сначала загрузите её.")
        inputs = [(specs[-1]["name"], path.read_bytes())]
        if kind == "specification":
            if len(files) != 1:
                raise ValueError("Выберите файл КП завода.")
            inputs.append(files[0])
        for name, _ in inputs:
            if Path(name).suffix.lower() not in ALLOWED[kind]:
                raise ValueError(f"«{name}»: ПТО принимает только {', '.join(ALLOWED[kind])}.")
        try:
            run = self.client.create(kind, f"{deal.get('name') or 'Сделка'} — {service['label']}", inputs)
        except (RuntimeError, httpx.HTTPError) as exc:
            raise ValueError(f"Не получилось отправить в ПТО. {exc}") from exc
        if files:
            # task_id пустой: файл для ПТО не должен считаться ответом на задачу.
            self.engine.save_files(deal_id, "", "pto_factory", files, role, self.files_dir, self.public_url)
        with store.lock:
            store.db.execute("insert into pto_run values (?,?,?,?,?,?,?,?)",
                             (run["id"], task_id, deal_id, role, "running", "", "[]",
                              datetime.now(timezone.utc).isoformat(timespec="seconds")))
            store.db.commit()

    def poll(self) -> None:
        """Забрать готовые результаты: файлы кладутся в сделку и показываются в карточке."""
        if not self.client:
            return
        store = self.engine.store
        for run_id, deal_id, role in store.db.execute(
                "select id, deal_id, role from pto_run where status='running'").fetchall():
            try:
                run = self.client.get(run_id)
                if run["status"] == "failed":
                    self._finish(run_id, "failed", run.get("error_message") or "ПТО не смог обработать файлы.")
                    continue
                if run["status"] != "done":
                    continue
                results = [(a["artifact"]["original_filename"], self.client.download(a["artifact"]["download_url"]))
                           for a in run["artifacts"] if a["role"].startswith("result:")]
            except (RuntimeError, httpx.HTTPError) as exc:
                log.warning("pto run %s: %s", run_id, exc)  # сеть или ПТО недоступны — спросим в следующий раз
                continue
            if not results:
                self._finish(run_id, "failed", "ПТО закончил без файлов результата.")
                continue
            saved = self.engine.save_files(deal_id, "", "pto_result", results, role, self.files_dir, self.public_url)
            self._finish(run_id, "done", "", saved)

    def _finish(self, run_id: str, status: str, error: str, docs: list[dict] | None = None) -> None:
        with self.engine.store.lock:
            self.engine.store.db.execute("update pto_run set status=?, error=?, docs=? where id=?",
                                         (status, error[:500], json.dumps(docs or [], ensure_ascii=False), run_id))
            self.engine.store.db.commit()


def card_service(pto: Pto | None, task_id: str, step: dict, deal: dict | None = None) -> dict | None:
    """Что показать в карточке задачи про ПТО (или None, если шагу сервис не нужен)."""
    # Берём из процесса, а не из сохранённого шага: кнопка появляется и у уже открытых задач.
    service = (STEP_CATALOG.get(step.get("id")) or step).get("pto")
    if not service or (service.get("when") and not (deal or {}).get(service["when"])):
        return None  # например, перевод в Гладиум — только для технических дверей
    ready = bool(pto and pto.client)
    return {"label": service["label"], "kind": service["kind"], "url": PROCESS.get("pto_url") or "",
            "ready": ready, "accept": ",".join(ALLOWED[service["kind"]]), "run": pto.last(task_id) if ready else None}
