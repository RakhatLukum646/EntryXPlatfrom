"""Тонкий клиент REST API Twenty CRM (только то, что нужно мосту).

У Twenty лимит на API-ключ: 100 запросов в минуту. Мост читает сделки и задачи из опроса, экранов /app,
уведомлений, трекера и инструментов агентов. Чтобы нагрузка не росла с числом задач и открытых вкладок:
- снимок: все сделки и все открытые задачи читаются целиком (по 200 за запрос) не чаще раза в SNAPSHOT_SECONDS;
  get/list сделок и задач отвечают из снимка, к Twenty идёт только то, чего в снимке нет (например, закрытая задача);
- записи моста сразу попадают в снимок — свои изменения видны без перечитывания;
- прочие чтения (GET) кэшируются на CACHE_SECONDS;
- на 429 ждём, сколько сказал Twenty, и повторяем — вместо ошибки «мост недоступен».
"""

from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any

import httpx

CACHE_SECONDS = 5
SNAPSHOT_SECONDS = 8
RETRIES_429 = 8
# Сколько помним, что записи в CRM нет (удалена). Без этого мост спрашивал про задачи удалённых сделок на каждом
# проходе, упирался в лимит Twenty и ждал по полминуты, держа общий замок.
MISSING_SECONDS = 3600
# Twenty отказал по лимиту (429), а данные не старше STALE_SECONDS есть — отдаём их сразу, а не заставляем экран ждать.
# Список после отказа заново не спрашиваем LIMITED_PAUSE секунд, чтобы не тратить лимит на новые отказы.
STALE_SECONDS = 120
LIMITED_PAUSE = 5
PAGE = 200
# Что держим в снимке: объект -> фильтр REST. Задачи — только открытые: закрытых со временем тысячи.
SNAPSHOT = {"opportunities": None, "tasks": "status[neq]:DONE"}
# Поле attachment.file стандартного приложения Twenty (одинаковое во всех рабочих пространствах).
ATTACHMENT_FILE_FIELD = "20202020-15db-460e-8166-c7b5d87ad4be"


class TwentyError(RuntimeError):
    def __init__(self, method: str, path: str, response: httpx.Response) -> None:
        self.status_code = response.status_code
        super().__init__(f"Twenty {method} {path} -> {response.status_code}: {response.text[:500]}")


class Twenty:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=30,
        )
        self._cache: dict[str, tuple[float, Any]] = {}
        self._snap: dict[str, tuple[float, dict[str, dict]]] = {}
        self._lock = threading.RLock()
        self._missing: dict[tuple[str, str], float] = {}
        self._paused: dict[str, float] = {}
        # Для журнала: сколько запросов ушло в Twenty и сколько из времени съел его лимит (429).
        self.stats = {"requests": 0, "http": 0.0, "limited": 0, "limit_wait": 0.0}

    # --- helpers -------------------------------------------------------------
    def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            return self.http.request(method, path, **kw)
        except (httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError):
            # Соединение из пула закрыто сервером (простой, перезапуск Twenty) — один повтор.
            return self.http.request(method, path, **kw)

    def _req(self, method: str, path: str, cache: bool = True, wait_limit: bool = True, **kw: Any) -> Any:
        key, hit = "", None
        if method == "GET" and cache:
            key = path + "?" + json.dumps(kw.get("params") or {}, sort_keys=True)
            with self._lock:
                hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return copy.deepcopy(hit[1])  # копия: вызывающий может менять словарь
        elif method != "GET":
            with self._lock:
                self._cache.clear()
        for attempt in range(RETRIES_429 + 1):
            began = time.monotonic()
            r = self._send(method, path, **kw)
            self.stats["requests"] += 1
            self.stats["http"] += time.monotonic() - began
            if r.status_code != 429 or attempt == RETRIES_429 or not wait_limit:
                break
            if hit and time.monotonic() - hit[0] < STALE_SECONDS:
                self.stats["limited"] += 1
                return copy.deepcopy(hit[1])
            try:
                wait = float(r.headers.get("Retry-After") or r.json().get("retryAfterSeconds") or 1)
            except ValueError:
                wait = 1.0
            pause = min(max(wait, 1.0), 10.0) * (1 + attempt / 2)
            self.stats["limited"] += 1
            self.stats["limit_wait"] += pause
            time.sleep(pause)
        if r.status_code >= 400:
            raise TwentyError(method, path, r)
        data = r.json() if r.content else None
        if key:
            with self._lock:
                if len(self._cache) > 2000:
                    self._cache.clear()
                self._cache[key] = (time.monotonic(), copy.deepcopy(data))
        return data

    @staticmethod
    def _unwrap(payload: Any) -> Any:
        """REST отвечает {"data": {"<имя>": ...}}; возвращаем значение под единственным ключом."""
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        if isinstance(data, dict) and len(data) == 1:
            return next(iter(data.values()))
        return data

    def _fetch_all(self, plural: str, params: dict | None, cache: bool = True, wait_limit: bool = True) -> list[dict]:
        out: list[dict] = []
        cursor = None
        while True:
            q = {"limit": 60, **(params or {})}
            if cursor:
                q["starting_after"] = cursor
            payload = self._req("GET", f"/rest/{plural}", cache=cache, wait_limit=wait_limit, params=q)
            items = self._unwrap(payload) or []
            out.extend(items)
            info = payload.get("pageInfo") or {}
            if not info.get("hasNextPage") or not items:
                return out
            cursor = info.get("endCursor")

    # --- снимок сделок и открытых задач ----------------------------------------
    def _snapshot(self, plural: str) -> dict[str, dict]:
        with self._lock:
            hit = self._snap.get(plural)
            if hit and time.monotonic() - hit[0] < SNAPSHOT_SECONDS:
                return hit[1]
            old = hit if hit and time.monotonic() - hit[0] < STALE_SECONDS else None
            if old and time.monotonic() < self._paused.get(plural, 0):
                return old[1]
            params = {"limit": PAGE, **({"filter": SNAPSHOT[plural]} if SNAPSHOT[plural] else {})}
            try:
                snap = {r["id"]: r for r in self._fetch_all(plural, params, cache=False, wait_limit=old is None)}
            except TwentyError as exc:
                if old is None or exc.status_code != 429:
                    raise
                self.stats["limited"] += 1
                self._paused[plural] = time.monotonic() + LIMITED_PAUSE
                return old[1]  # время снимка не обновляем: старше STALE_SECONDS он не станет
            self._snap[plural] = (time.monotonic(), snap)
            return snap

    def _remember(self, plural: str, record: dict | None, body: dict | None = None) -> None:
        """Своя запись — сразу в снимок (если он уже есть), чтобы экраны и опрос видели её без перечитывания."""
        if plural not in SNAPSHOT or not record or not record.get("id"):
            return
        with self._lock:
            hit = self._snap.get(plural)
            if hit:
                old = hit[1].get(record["id"], {})
                hit[1][record["id"]] = {**old, **(body or {}), **record}

    def refresh(self, plural: str | None = None) -> None:
        """Забыть снимок: следующее чтение возьмёт свежие данные (вебхук об изменении в CRM)."""
        with self._lock:
            for p in [plural] if plural else list(self._snap):
                self._snap.pop(p, None)

    def open_tasks(self) -> list[dict]:
        return copy.deepcopy(list(self._snapshot("tasks").values()))

    # --- records -------------------------------------------------------------
    def list(self, plural: str, params: dict | None = None) -> list[dict]:
        if plural == "opportunities" and not params:
            return copy.deepcopy(list(self._snapshot(plural).values()))
        return self._fetch_all(plural, params)

    def get(self, plural: str, record_id: str) -> dict:
        try:
            if plural in SNAPSHOT:
                rec = self._snapshot(plural).get(record_id)
                if rec is not None:
                    return copy.deepcopy(rec)
            gone = self._missing.get((plural, record_id))
            if gone is not None and time.monotonic() - gone < MISSING_SECONDS:
                return {}
            rec = self._unwrap(self._req("GET", f"/rest/{plural}/{record_id}"))
            if plural == "opportunities":
                self._remember(plural, rec)  # новая сделка, которой ещё нет в снимке
            return rec
        except TwentyError as exc:
            if exc.status_code == 404:
                self._missing[(plural, record_id)] = time.monotonic()
                return {}
            raise

    def create(self, plural: str, body: dict) -> dict:
        rec = self._unwrap(self._req("POST", f"/rest/{plural}", json=body))
        self._remember(plural, rec, body)
        return rec

    def update(self, plural: str, record_id: str, body: dict) -> dict:
        rec = self._unwrap(self._req("PATCH", f"/rest/{plural}/{record_id}", json=body))
        self._remember(plural, {**(rec or {}), "id": record_id}, body)
        return rec

    def delete(self, plural: str, record_id: str) -> None:
        """В корзину Twenty (мягкое удаление): запись можно вернуть из интерфейса."""
        self._req("DELETE", f"/rest/{plural}/{record_id}", params={"soft_delete": "true"})
        with self._lock:
            if plural in self._snap:
                self._snap[plural][1].pop(record_id, None)

    # --- files ---------------------------------------------------------------
    def _gql(self, query: str, variables: dict) -> dict:
        res = self._req("POST", "/metadata", json={"query": query, "variables": variables})
        if res.get("errors"):
            raise RuntimeError(f"Twenty /metadata: {res['errors'][0].get('message')}")
        return res["data"]

    def attach(self, name: str, data: bytes, opportunity_id: str) -> dict:
        """Файл — во вкладку «Файлы» сделки: createFileUpload → PUT байтов → completeFileUpload → attachment."""
        target = self._gql(
            "mutation($f:String!,$s:Float!,$u:String){createFileUpload(filename:$f,size:$s,fileFolder:FilesField,"
            "fieldMetadataUniversalIdentifier:$u){fileId uploadUrl contentType}}",
            {"f": name, "s": len(data), "u": ATTACHMENT_FILE_FIELD})["createFileUpload"]
        url = httpx.URL(target["uploadUrl"])
        if url.path.startswith("/file-upload/"):
            # Ссылка строится от SERVER_URL Twenty, а из контейнера моста он может быть недоступен — идём по своему адресу.
            url = self.http.base_url.copy_with(path=url.path, query=url.query)
        r = httpx.put(url, content=data, headers={"Content-Type": target["contentType"]}, timeout=120)
        if r.status_code >= 400:
            raise RuntimeError(f"Twenty PUT file -> {r.status_code}: {r.text[:300]}")
        self._gql("mutation($id:String!){completeFileUpload(fileId:$id){id}}", {"id": target["fileId"]})
        return self.create("attachments", {"name": name, "targetOpportunityId": opportunity_id,
                                           "file": [{"fileId": target["fileId"], "label": name}]})

    # --- metadata ------------------------------------------------------------
    def objects(self) -> list[dict]:
        return self._unwrap(self._req("GET", "/rest/metadata/objects"))

    def create_field(self, body: dict) -> dict:
        return self._unwrap(self._req("POST", "/rest/metadata/fields", json=body))

    def update_field(self, field_id: str, body: dict) -> dict:
        return self._unwrap(self._req("PATCH", f"/rest/metadata/fields/{field_id}", json=body))
