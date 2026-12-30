"""СмартПТО по кнопке в карточке: запуск Entryx (/api/entryx/launches/) на сделку.

Один запуск ведёт спецификацию сделки: v1 — спецификация заказчика (ПТО переводит её в Excel Гладиума),
v2 — КП завода (ПТО сравнивает с v1), v3… — новые версии от завода после замечаний (сравнение с предыдущей).
«Спецификации сходятся» утверждает последнюю версию в ПТО (approve_final).

При заданном SPECFLOW_API_KEY шаг 1/7 автоматически сравнивает исходники через SpecFlow.
Без ключа работает прежний ручной запуск.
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
from specflow_compare import Compare

from engine import PROCESS, STAGES, STEP_CATALOG, Engine, Pending, options_of, step_of

log = logging.getLogger("entryx.pto")

# Что принимает ПТО: спецификация заказчика — любой исходник, КП завода — только Excel Гладиума.
ALLOWED = {"convert": (".xlsx", ".xls", ".pdf", ".jpg", ".jpeg", ".png"), "specification": (".xlsx",)}
SUMMARY_LABELS = {"added": "добавлено", "removed": "удалено", "deleted": "удалено", "changed": "изменено",
                  "modified": "изменено", "unchanged": "без изменений", "total": "всего"}


class Conflict(RuntimeError):
    """409: запуск успел измениться (revision устарел)."""


def _error_text(res: httpx.Response) -> str:
    try:
        body = res.json()
    except ValueError:
        return res.text[:300]
    if isinstance(body, list):
        return "; ".join(map(str, body))[:300]
    if isinstance(body, dict):
        return "; ".join(f"{k}: {v}" if k not in ("detail", "non_field_errors") else str(v)
                         for k, v in body.items())[:300]
    return str(body)[:300]


class Client:
    """Вход по сессии (как в браузере): кука + CSRF."""

    def __init__(self, api: str, login: str, password: str, host: str = "") -> None:
        self.api, self.login, self.password = api.rstrip("/"), login, password
        parts = urlsplit(self.api)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.http = httpx.Client(timeout=120, headers={"Host": host} if host else {})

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
        if res.status_code == 409:
            raise Conflict(_error_text(res))
        if res.status_code >= 400:
            raise RuntimeError(f"ПТО ответил {res.status_code}: {_error_text(res)}")
        return res

    def create(self, title: str, spec: tuple[str, bytes] | None = None,
               factory: tuple[str, bytes] | None = None) -> dict:
        files = {k: v for k, v in (("file", spec), ("factory_file", factory)) if v}
        return self._request("POST", f"{self.api}/entryx/launches/", files=files,
                             data={"title": title[:255], "start_step": "1", "factory": "gladium"}).json()

    def get(self, launch_id: str) -> dict:
        return self._request("GET", f"{self.api}/entryx/launches/{launch_id}/").json()

    def act(self, launch_id: str, action: str, file: tuple[str, bytes] | None = None, **data) -> dict:
        """Действие над запуском. revision берём свежий; при 409 перечитываем и повторяем один раз."""
        for attempt in (1, 2):
            revision = self.get(launch_id)["revision"]
            try:
                return self._request("POST", f"{self.api}/entryx/launches/{launch_id}/",
                                     data={"action": action, "revision": str(revision), **data},
                                     files={"file": file} if file else None).json()
            except Conflict:
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")

    def run(self, run_id: str) -> dict:
        """Обработка (конвертация или сравнение) с её файлами результата."""
        return self._request("GET", f"{self.api}/specflow/runs/{run_id}/").json()

    def download(self, path: str) -> bytes:
        return self._request("GET", self.origin + path).content


def summary_text(summary) -> str:
    """Короткая сводка сравнения из ПТО: «добавлено 4, изменено 7»."""
    if not isinstance(summary, dict):
        return ""
    parts = [f"{SUMMARY_LABELS.get(k, k)} {v}" for k, v in summary.items()
             if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return ", ".join(parts)


class Pto:
    def __init__(self, engine: Engine, client: Client | None, files_dir: Path, public_url: str) -> None:
        self.engine, self.client, self.files_dir, self.public_url = engine, client, files_dir, public_url
        self.compare = Compare.configured(self)
        self._starting = threading.Lock()  # два нажатия одновременно (две вкладки) не должны дать два прогона
        self.on_auto = None  # (task_id, idx) → закрыть задачу, когда авто-перевод готов (подключает app.py)
        engine.before_apply = self.before_answer
        store = engine.store
        with store.lock:
            store.db.execute(
                "create table if not exists pto_run(id text primary key, task_id text, deal_id text, role text,"
                " status text, error text, docs text, at text)")
            have = {r[1] for r in store.db.execute("pragma table_info(pto_run)")}
            for col in ("launch", "version", "kind", "note", "pair", "remote_id"):
                if col not in have:
                    store.db.execute(f"alter table pto_run add column {col} text")
            # Запуск СмартПТО, который ведёт спецификацию сделки.
            store.db.execute("create table if not exists pto_launch(deal_id text primary key, launch_id text)")
            store.db.commit()

    # --- состояние --------------------------------------------------------------
    def launch_of(self, deal_id: str) -> str | None:
        row = self.engine.store.db.execute("select launch_id from pto_launch where deal_id=?", (deal_id,)).fetchone()
        return row[0] if row else None

    def _set_launch(self, deal_id: str, launch_id: str) -> None:
        with self.engine.store.lock:
            self.engine.store.db.execute("insert or replace into pto_launch values (?,?)", (deal_id, launch_id))
            self.engine.store.db.commit()

    def last(self, task_id: str) -> dict | None:
        row = self.engine.store.db.execute(
            "select id, status, error, docs, launch, note from pto_run where task_id=? order by rowid desc limit 1",
            (task_id,)).fetchone()
        if not row:
            return None
        return {"id": row[0], "status": row[1], "error": row[2], "files": json.loads(row[3] or "[]"),
                "note": row[5] or "", "link": launch_link(row[4])}

    def report_notes(self, deal_id):
        rows = self.engine.store.db.execute(
            "SELECT docs,note FROM pto_run WHERE deal_id=? AND status='done'", (deal_id,))
        return {doc['id']: note or '' for docs,note in rows for doc in json.loads(docs or '[]')}

    def result_ids(self, deal_id: str) -> set[str]:
        return {d["id"] for (docs,) in self.engine.store.db.execute(
            "select docs from pto_run where deal_id=? and status='done'", (deal_id,)) for d in json.loads(docs or "[]")}

    # --- ответ на карточку ------------------------------------------------------
    def before_answer(self, row: tuple, idx: int) -> None:
        """`use_pto`: ждём перевод, дальше по процессу идёт переведённый файл.
        `pto_approve`: «Спецификации сходятся» — утвердить последнюю версию в ПТО."""
        step = step_of(row) or {}
        options = options_of(STEP_CATALOG.get(step.get("id")) or step)
        if not 0 <= idx < len(options):
            return
        opt = options[idx]
        if opt.get("pto_approve") and not self.compare and (self.last(row[0]) or {}).get("status") != "manual":
            self._approve(row)
        if not opt.get("use_pto"):
            return
        run = self.last(row[0])
        service = (STEP_CATALOG.get(step.get("id")) or step).get("pto") or {}
        deal = self.engine.crm.get("opportunities", row[1]) or {}
        auto = service.get("auto") and (not service.get("when") or deal.get(service["when"]))
        if auto and (not run or run["status"] == "failed"):
            # «Да, перевести»: файл готовит бот, задача закроется сама, когда версия будет в сделке.
            if not self.client:
                raise ValueError("Сервис ПТО на этом сервере не подключён — попросите администратора. "
                                 "Пока переведите вручную и нажмите «Нет».")
            self.start(row[0], [])
            raise Pending("Перевожу спецификацию в формат Гладиум. Файл появится рядом с оригиналом, "
                          "задача закроется сама.")
        if auto and run["status"] == "running":
            raise Pending("ПТО ещё переводит спецификацию. Задача закроется сама, когда файл будет готов.")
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

    def _approve(self, row: tuple) -> None:
        """Утверждение в ПТО — вдогонку: ответ человека в сделке оно не держит."""
        run = self.last(row[0])
        launch_id = self.launch_of(row[1])
        if not (self.client and run and run["status"] == "done" and launch_id):
            return
        try:
            if self.client.get(launch_id).get("step") == 2:
                self.client.act(launch_id, "approve_final")
                self.engine.store.log(row[1], "pto", "СмартПТО: последняя версия спецификации утверждена.")
        except (RuntimeError, httpx.HTTPError) as exc:
            log.warning("pto approve for deal %s: %s", row[1], exc)

    # --- кнопка «…в ПТО» --------------------------------------------------------
    def manual_compare(self, row: tuple) -> None:
        from uuid import uuid4

        task, deal, _, _, role = row[:5]
        store = self.engine.store
        with self._starting, store.lock, store.db:
            if (step_of(row) or {}).get("id") != "1/7" or task not in store.open_task_ids():
                raise ValueError("Ручная сверка доступна только в открытой задаче сверки спецификаций.")
            store.db.execute("UPDATE pto_run SET status='cancelled' WHERE task_id=? AND status='running'", (task,))
            if (self.last(task) or {}).get("status") != "manual":
                store.db.execute("""INSERT INTO pto_run(id,task_id,deal_id,role,status,error,docs,at,kind)
                    VALUES (?,?,?,?, 'manual','','[]',?,'compare')""",
                    (str(uuid4()), task, deal, role, datetime.now(timezone.utc).isoformat()))

    def start(self, task_id: str, files: list[tuple[str, bytes]]) -> None:
        if self.compare:
            row = self.engine.store.task_row(task_id)
            if row and (step_of(row) or {}).get("id") == "1/7":
                if files:
                    raise ValueError("Сохраните документ кнопкой «Новая версия от завода».")
                self.compare.queue(row, manual=True)
                if os.getenv("CRM_LOCAL_COMPARE")=="1":
                    self.compare.watch_manual(task_id)
                return
        with self._starting:
            self._start(task_id, files)

    def _start(self, task_id: str, files: list[tuple[str, bytes]]) -> None:
        """Спецификация заказчика берётся из сделки, КП завода человек выбирает сам."""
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
        spec = (specs[-1]["name"], path.read_bytes())
        if kind == "specification" and not files:
            # Спецификация завода уже в сделке (шаг 1/6) — сверяем её, выбирать файл заново не нужно.
            final = store.docs(deal_id, "spec_final")
            fpath = next((self.files_dir / deal_id).glob(f"{final[-1]['id']}_*"), None) if final else None
            if fpath:
                files = [(final[-1]["name"], fpath.read_bytes())]
                fresh = False
            else:
                fresh = True
        else:
            fresh = True
        if kind == "specification":
            if len(files) != 1:
                raise ValueError("Выберите файл КП завода.")
            check = [files[0]]
        else:
            check = [spec]
        for name, _ in check:
            if Path(name).suffix.lower() not in ALLOWED[kind]:
                raise ValueError(f"«{name}»: ПТО принимает только {', '.join(ALLOWED[kind])}.")
        title = f"{deal.get('name') or 'Сделка'} — {service['label']}"
        try:
            if kind == "specification":
                launch_id, version = self._compare(deal_id, title, spec, files[0])
            else:
                launch = self.client.create(title, spec=spec)
                launch_id, version = launch["id"], 1
                self._set_launch(deal_id, launch_id)  # новая спецификация — новый запуск сделки
        except (RuntimeError, httpx.HTTPError) as exc:
            raise ValueError(f"Не получилось отправить в ПТО. {exc}") from exc
        if files and fresh:
            # task_id пустой: файл для ПТО не должен считаться ответом на задачу.
            self.engine.save_files(deal_id, "", "pto_factory", files, role, self.files_dir, self.public_url)
        with store.lock:
            store.db.execute(
                "insert into pto_run (id, task_id, deal_id, role, status, error, docs, at, launch, version, kind)"
                " values (?,?,?,?,?,?,?,?,?,?,?)",
                (f"{launch_id}:{version}:{kind}", task_id, deal_id, role, "running", "", "[]",
                 datetime.now(timezone.utc).isoformat(timespec="seconds"), launch_id, str(version), kind))
            store.db.commit()

    def _compare(self, deal_id: str, title: str, spec: tuple[str, bytes], kp: tuple[str, bytes]) -> tuple[str, int]:
        """КП завода в запуск сделки: первое — к спецификации заказчика, следующее — новой версией."""
        launch = None
        if launch_id := self.launch_of(deal_id):
            try:
                launch = self.client.get(launch_id)
            except RuntimeError as exc:
                log.warning("pto launch %s is gone: %s", launch_id, exc)
        versions = (launch or {}).get("versions") or []
        broken = any((v.get("conversion") or {}).get("status") == "failed" for v in versions[:1]) or \
            (launch or {}).get("initial_review", {}).get("state") == "failed"
        if launch and not launch.get("completed_at") and not broken:
            if launch["step"] == 1 and len(versions) == 1:
                self.client.act(launch["id"], "upload_factory", kp)
                return launch["id"], 2
            if launch["step"] == 2:
                self.client.act(launch["id"], "add_version", kp)
                return launch["id"], max(v["number"] for v in versions) + 1
        created = self.client.create(title, spec=spec, factory=kp)
        self._set_launch(deal_id, created["id"])
        return created["id"], 2

    # --- опрос -----------------------------------------------------------------
    def poll(self) -> None:
        """Забрать готовые результаты: файлы кладутся в сделку и показываются в карточке."""
        if self.compare:
            self.compare.poll()
        if not self.client:
            return
        store = self.engine.store
        for run_id, deal_id, role, launch_id, version, kind in store.db.execute(
                "select id, deal_id, role, launch, version, kind from pto_run where status='running' and coalesce(kind,'')!='compare'").fetchall():
            if not launch_id:
                self._finish(run_id, "failed", "Обработка старого вида: запустите ПТО ещё раз.")
                continue
            try:
                outcome = self._check(self.client.get(launch_id), int(version), kind)
            except (RuntimeError, httpx.HTTPError) as exc:
                log.warning("pto run %s: %s", run_id, exc)  # сеть или ПТО недоступны — спросим в следующий раз
                continue
            if outcome is None:
                continue
            status, error, results, note = outcome
            with store.lock:
                if not store.db.execute("SELECT 1 FROM pto_run WHERE id=? AND status='running'", (run_id,)).fetchone():
                    continue
                saved = self.engine.save_files(deal_id, "", "pto_result", results, role, self.files_dir,
                                               self.public_url) if results else []
                self._finish(run_id, status, error, saved, note)
            if status == "done" and note:
                store.log(deal_id, "pto", f"СмартПТО: {note}")
            if status == "done" and kind == "convert":
                self._auto_close(run_id)

    def _auto_close(self, run_id: str) -> None:
        """Перевод, запущенный кнопкой «Да, перевести», готов — закрываем задачу этой же кнопкой."""
        row = self.engine.store.db.execute("select task_id from pto_run where id=?", (run_id,)).fetchone()
        task = self.engine.store.task_row(row[0]) if row and row[0] else None
        if not (task and self.on_auto and row[0] in self.engine.store.open_task_ids()):
            return
        step = step_of(task) or {}
        if not (STEP_CATALOG.get(step.get("id")) or step).get("pto", {}).get("auto"):
            return
        idx = next((i for i, o in enumerate(options_of(STEP_CATALOG.get(step.get("id")) or step)) if o.get("use_pto")), None)
        if idx is not None:
            try:
                self.on_auto(row[0], idx)
            except Exception:
                log.exception("pto: auto-close of task %s failed", row[0])


    def _check(self, launch: dict, number: int, kind: str):
        """None — ещё обрабатывается; иначе (status, error, файлы, сводка)."""
        versions = {v["number"]: v for v in launch.get("versions") or []}
        first, mine = versions.get(1) or {}, versions.get(number)
        conv = first.get("conversion") or {}
        if conv.get("status") == "failed":
            return "failed", conv.get("error") or "ПТО не смог прочитать спецификацию заказчика.", [], ""
        review = launch.get("initial_review") or {}
        if review.get("state") == "failed":
            return "failed", review.get("error") or "ПТО не смог подготовить спецификацию.", [], ""
        if kind == "convert":
            if conv.get("status") != "done" or not first.get("workbook"):
                return None
            wb = first["workbook"]
            issues = review.get("issues") or []
            rows = review.get("row_count")
            note = f"перевёл спецификацию в формат Гладиум{f', строк: {rows}' if rows else ''}" + (
                f", замечаний: {len(issues)}" if issues else "")
            return "done", "", [(wb["name"], self.client.download(wb["url"]))], note
        if not mine:
            return "failed", "В запуске ПТО нет этой версии КП.", [], ""
        comp = mine.get("comparison") or {}
        if comp.get("status") == "failed":
            return "failed", comp.get("error") or "ПТО не смог сравнить версии.", [], ""
        if comp.get("status") != "done":
            return None  # ждём перевода v1 или самого сравнения
        run = self.client.run(comp["id"])
        results = [(a["artifact"]["original_filename"], self.client.download(a["artifact"]["download_url"]))
                   for a in run.get("artifacts") or [] if str(a.get("role", "")).startswith("result:")]
        against = "спецификацией заказчика" if number == 2 else f"версией {number - 1}"
        found = summary_text(comp.get("summary"))
        note = f"сравнил КП завода (версия {number}) со {against}" + (f": {found}" if found else "")
        return "done", "", results, note

    def _finish(self, run_id: str, status: str, error: str, docs: list[dict] | None = None, note: str = "") -> None:
        with self.engine.store.lock:
            self.engine.store.db.execute("update pto_run set status=?, error=?, docs=?, note=? where id=? and status!='cancelled'",
                                         (status, error[:500], json.dumps(docs or [], ensure_ascii=False),
                                          note[:500], run_id))
            self.engine.store.db.commit()


def launch_link(launch_id: str | None) -> str:
    """Страница запуска в СмартПТО (адрес сервиса — `pto_url` в процессе)."""
    url = PROCESS.get("pto_url") or ""
    if not (launch_id and url):
        return ""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/entryx/launches/{launch_id}"


def card_service(pto: Pto | None, task_id: str, step: dict, deal: dict | None = None) -> dict | None:
    """Что показать в карточке задачи про ПТО (или None, если шагу сервис не нужен)."""
    # Берём из процесса, а не из сохранённого шага: кнопка появляется и у уже открытых задач.
    service = (STEP_CATALOG.get(step.get("id")) or step).get("pto")
    if not service or (service.get("when") and not (deal or {}).get(service["when"])):
        return None  # например, перевод в Гладиум — только для технических дверей
    direct = bool(pto and getattr(pto, "compare", None) and service["kind"] == "specification")
    ready = direct or bool(pto and pto.client)
    return {"label": service["label"], "kind": service["kind"], "url": PROCESS.get("pto_url") or "", "auto": bool(service.get("auto")),
            "ready": ready, "direct": direct, "accept": ",".join(ALLOWED[service["kind"]]), "run": pto.last(task_id) if pto else None}
