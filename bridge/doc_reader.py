"""Разбор загруженных документов воркфлоу Dify «doc-reader» (tools/gen_doc_reader.py).

Опрос моста раз в цикл берёт новые документы сделки (таблица doc) и разбирает их в фоне:
  xlsx/docx/pdf → воркфлоу Dify: текст и таблица позиций кодом, без модели;
  pdf, в котором текста нет (скан), и фото → OCR Google Vision здесь, в мосте (у Dify узел Code не получает
  байты файла), затем распознанный текст → тот же воркфлоу.
Результат (полный текст и выжимка JSON) лежит в таблице doc_read; агент видит выжимку в /context.

Загрузка файла и закрытие задачи не ждут разбора: упал Dify или Gemini — документ остаётся в сделке,
агент видит «не удалось прочитать», мост повторит позже (до MAX_ATTEMPTS раз).
Нет ключа GOOGLE_VISION_API_KEY — сканы и фото не распознаются, агент видит, что нужен OCR.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

log = logging.getLogger("doc_reader")

READABLE = {"xlsx", "xls", "xlsm", "ods", "csv", "docx", "doc", "rtf", "odt", "pdf", "jpg", "jpeg", "png",
            "webp", "heic", "heif"}
IMAGES = {"jpg", "jpeg", "png", "webp", "heic", "heif"}
MAX_BYTES = 15 * 1024 * 1024  # лимит загрузки документа в Dify по умолчанию
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=5)
TEXT_LIMIT = 200_000  # полный текст храним с обрезкой: агенту он нужен только по запросу
ITEMS_IN_CONTEXT = 15
PREVIEW_IN_CONTEXT = 600
VISION_API = "https://vision.googleapis.com/v1"
VISION_PAGES_PER_CALL = 5  # files:annotate синхронно берёт до 5 страниц за запрос
MAX_OCR_PAGES = 30


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ext_of(name: str) -> str:
    return Path(name).suffix.lstrip(".").lower()


def parse_summary(raw: str) -> dict | None:
    """Модель иногда оборачивает JSON в ```json … ```, несмотря на просьбу."""
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw or "")
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class Client:
    """Воркфлоу doc-reader через Service API Dify: загрузить файл, запустить, дождаться ответа."""

    def __init__(self, api: str, key: str, timeout: float = 900) -> None:
        self.api, self.key, self.timeout = api.rstrip("/"), key, timeout

    @classmethod
    def from_env(cls) -> Client | None:
        key = os.getenv("DIFY_KEY_DOC_READER")
        if not key:
            return None
        return cls(os.getenv("DIFY_API", "http://localhost/v1"), key, float(os.getenv("DOC_READER_TIMEOUT", "900")))

    def read(self, name: str, data: bytes, kind: str) -> dict:
        """Файл: ветка Document Extractor + код."""
        headers = {"Authorization": f"Bearer {self.key}"}
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with httpx.Client(timeout=self.timeout) as http:
            up = http.post(f"{self.api}/files/upload", headers=headers, data={"user": "bridge"},
                           files={"file": (name, data, mime)})
            up.raise_for_status()
            file = {"type": "document", "transfer_method": "local_file", "upload_file_id": up.json()["id"]}
            return self._run(http, {"file": file, "ext": ext_of(name), "kind": kind, "name": name})

    def read_text(self, name: str, text: str, kind: str) -> dict:
        """Текст после OCR: ветка кода, модель — только если таблица не нашлась."""
        with httpx.Client(timeout=self.timeout) as http:
            return self._run(http, {"text": text, "ext": "ocr", "kind": kind, "name": name})

    def _run(self, http: httpx.Client, inputs: dict) -> dict:
        r = http.post(f"{self.api}/workflows/run", headers={"Authorization": f"Bearer {self.key}"},
                      json={"inputs": inputs, "response_mode": "blocking", "user": "bridge"})
        r.raise_for_status()
        run = r.json().get("data") or {}
        # partial-succeeded: узел упал и прошёл на повторе (503 у Gemini) — результат полный.
        if run.get("status") not in ("succeeded", "partial-succeeded"):
            raise RuntimeError(run.get("error") or f"воркфлоу: {run.get('status')}")
        out = run.get("outputs") or {}
        return {"text": out.get("text") or "", "summary": out.get("summary") or "", "run": run.get("id") or ""}


class Vision:
    """OCR Google Cloud Vision (DOCUMENT_TEXT_DETECTION): фото и pdf-сканы, ключ API проекта Google Cloud."""

    def __init__(self, key: str, timeout: float = 180) -> None:
        self.key, self.timeout = key, timeout

    @classmethod
    def from_env(cls) -> Vision | None:
        key = os.getenv("GOOGLE_VISION_API_KEY")
        return cls(key) if key else None

    def _post(self, http: httpx.Client, path: str, request: dict) -> dict:
        # Ключ — в заголовке, а не в адресе: адреса попадают в логи прокси.
        r = http.post(f"{VISION_API}/{path}", headers={"X-Goog-Api-Key": self.key}, json={"requests": [request]})
        if r.status_code >= 400:
            raise RuntimeError(f"Google Vision {r.status_code}: {r.text[:300]}")
        res = (r.json().get("responses") or [{}])[0]
        if res.get("error"):
            raise RuntimeError(f"Google Vision: {res['error'].get('message')}")
        return res

    @staticmethod
    def _text(response, layout):
        annotation = response.get("fullTextAnnotation") or {}
        plain = annotation.get("text") or ""
        if not layout:
            return plain
        lines = []
        for page in annotation.get("pages") or []:
            words = []
            for block in page.get("blocks") or []:
                for paragraph in block.get("paragraphs") or []:
                    for word in paragraph.get("words") or []:
                        corners = (word.get("boundingBox") or {}).get("vertices") or []
                        if len(corners) != 4:
                            continue
                        x, y = [v.get("x", 0) for v in corners], [v.get("y", 0) for v in corners]
                        token = "".join(symbol["text"] for symbol in word.get("symbols") or [])
                        words.append(((min(y) + max(y)) / 2, min(x), max(x), max(y) - min(y), token))
            if not words:
                continue
            from statistics import median
            height = max(2, median(word[3] for word in words))
            groups = []
            for word in sorted(words):
                if not groups or abs(word[0] - groups[-1][0][0]) > height * .65:
                    groups.append([])
                groups[-1].append(word)
            for group in groups:
                cells, previous = [], None
                for _, left, right, _, token in sorted(group, key=lambda w: w[1]):
                    if previous is None or left - previous > height * 1.2:
                        cells.append(token)
                    else:
                        cells[-1] += " " + token
                    previous = right
                lines.append("| " + " | ".join(cells) + " |")
            lines.append("")
        return plain + "\n\n" + "\n".join(lines)

    def ocr(self, name: str, data: bytes, *, layout=False) -> str:
        content = base64.b64encode(data).decode()
        feature = [{"type": "DOCUMENT_TEXT_DETECTION"}]
        hints = {"languageHints": ["ru", "kk", "en"]}
        with httpx.Client(timeout=self.timeout) as http:
            if ext_of(name) in IMAGES:
                res = self._post(http, "images:annotate",
                                 {"image": {"content": content}, "features": feature, "imageContext": hints})
                return self._text(res, layout)
            pages, first, total = [], 1, None
            while first <= min(total or first, MAX_OCR_PAGES):
                last = min(first + VISION_PAGES_PER_CALL - 1, total or first + VISION_PAGES_PER_CALL - 1, MAX_OCR_PAGES)
                batch = list(range(first, last + 1))
                request = {"inputConfig": {"content": content, "mimeType": "application/pdf"},
                           "features": feature, "imageContext": hints}
                if total:  # первый запрос без списка: Vision сам берёт первые 5 страниц и называет totalPages
                    request["pages"] = batch
                res = self._post(http, "files:annotate", request)
                total = res.get("totalPages") or len(res.get("responses") or [])
                for n, page in zip(batch, res.get("responses") or []):
                    if page.get("error"):
                        raise RuntimeError(f"Google Vision, стр. {n}: {page['error'].get('message')}")
                    pages.append(f"--- страница {n} ---\n" + self._text(page, layout))
                first = last + 1
            if total > MAX_OCR_PAGES:
                pages.append(f"--- распознаны первые {MAX_OCR_PAGES} страниц из {total} ---")
            return "\n\n".join(pages)


class Reader:
    def __init__(self, store, client: Client | None, files_dir: Path, vision: Vision | None = None,
                 workers: int = 2) -> None:
        self.store, self.client, self.files_dir, self.vision = store, client, files_dir, vision
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="doc-reader")
        self._busy: set[str] = set()
        self._busy_lock = threading.Lock()
        with store.lock:
            fresh = not store.db.execute(
                "select 1 from sqlite_master where type='table' and name='doc_read'").fetchone()
            store.db.execute(
                "create table if not exists doc_read(doc_id text primary key, status text, summary text, text text,"
                " error text, attempts integer, at text, run text)")
            if fresh:
                # Включили разбор на живой базе: старые документы не гоним через модель (это токены и время),
                # читаем только загруженные с этого момента.
                store.db.execute("insert into doc_read(doc_id, status, error, attempts, at) "
                                 "select id, 'skipped', 'загружен до включения разбора', 0, ? from doc", (now(),))
            # Мост перезапустили посреди разбора: такой документ — в повтор.
            # Перезапуск — не вина документа: попытку не засчитываем.
            store.db.execute("update doc_read set status='failed', error='прерван перезапуском',"
                             " attempts=max(coalesce(attempts, 1) - 1, 0) where status='running'")
            store.db.commit()

    # --- очередь ------------------------------------------------------------------
    def poll(self) -> int:
        """Отправить в фон новые документы и повторы. Возвращает, сколько поставлено."""
        if not self.client:
            return 0
        db = self.store.db
        new = db.execute("select id, deal_id, kind, name, size from doc where id not in (select doc_id from doc_read)"
                         " order by at").fetchall()
        retry_before = (datetime.now(timezone.utc) - RETRY_AFTER).isoformat(timespec="seconds")
        again = db.execute(
            "select d.id, d.deal_id, d.kind, d.name, d.size from doc d join doc_read r on r.doc_id=d.id"
            " where r.status='failed' and r.attempts<? and r.at<?", (MAX_ATTEMPTS, retry_before)).fetchall()
        queued = 0
        for doc_id, deal_id, kind, name, size in [*new, *again]:
            reason = self._unreadable(name, size)
            if reason:
                self._save(doc_id, "skipped", error=reason)
                continue
            with self._busy_lock:
                if doc_id in self._busy:
                    continue
                self._busy.add(doc_id)
            self._save(doc_id, "running")
            self.pool.submit(self._read, doc_id, deal_id, kind, name)
            queued += 1
        return queued

    @staticmethod
    def _unreadable(name: str, size: int | None) -> str:
        if ext_of(name) not in READABLE:
            return f"формат .{ext_of(name) or '?'} не читаем"
        if (size or 0) > MAX_BYTES:
            return "файл больше 15 МБ"
        return ""

    def _read(self, doc_id: str, deal_id: str, kind: str, name: str) -> None:
        try:
            path = next((self.files_dir / deal_id).glob(f"{doc_id}_*"), None)
            if not path:
                self._save(doc_id, "skipped", error="файл не найден на диске")
                return
            data = path.read_bytes()
            from doc_formats import readable_copy
            name, data = readable_copy(name, data)  # оригинал на диске не меняется
            if ext_of(name) in IMAGES:
                res = self._ocr(name, data, kind)
            else:
                res = self.client.read(name, data, kind)
                if (parse_summary(res["summary"]) or {}).get("need_ocr"):  # pdf без текста — скан
                    res = self._ocr(name, data, kind) or res
            if res is None:  # фото, а OCR не настроен
                res = {"text": "", "summary": json.dumps({"readable": False, "need_ocr": True}), "run": ""}
            self._save(doc_id, "done", summary=res["summary"], text=res["text"][:TEXT_LIMIT], run=res["run"])
            log.info("doc %s (%s) read: %s chars", doc_id, name, len(res["text"]))
        except Exception as exc:  # Dify/Gemini недоступны, 503, таймаут — повторим позже
            log.warning("doc %s (%s) not read: %s", doc_id, name, exc)
            self._save(doc_id, "failed", error=str(exc)[:500])
        finally:
            with self._busy_lock:
                self._busy.discard(doc_id)

    def _ocr(self, name: str, data: bytes, kind: str) -> dict | None:
        if not self.vision:
            return None
        text = self.vision.ocr(name, data)
        return self.client.read_text(name, text, kind) if text.strip() else {
            "text": "", "summary": json.dumps({"readable": False, "method": "ocr"}), "run": ""}

    def _save(self, doc_id: str, status: str, summary: str = "", text: str = "", error: str = "", run: str = "") -> None:
        with self.store.lock:
            row = self.store.db.execute("select attempts from doc_read where doc_id=?", (doc_id,)).fetchone()
            attempts = (row[0] or 0) if row else 0
            if status == "running":
                attempts += 1
            self.store.db.execute(
                "insert or replace into doc_read(doc_id, status, summary, text, error, attempts, at, run)"
                " values (?,?,?,?,?,?,?,?)", (doc_id, status, summary, text, error, attempts, now(), run))
            self.store.db.commit()

    # --- чтение для агента -----------------------------------------------------------
    def result(self, doc_id: str) -> dict | None:
        row = self.store.db.execute("select status, summary, text, error, attempts from doc_read where doc_id=?",
                                    (doc_id,)).fetchone()
        if not row:
            return None
        return {"status": row[0], "summary": parse_summary(row[1] or ""), "raw": row[1] or "", "text": row[2] or "",
                "error": row[3] or "", "attempts": row[4] or 0}

    def brief(self, doc_id: str) -> list[str]:
        """Строки для /context: что в документе. Пусто — разбор выключен или документ старый."""
        res = self.result(doc_id)
        if not res or res["status"] == "skipped":
            return []
        if res["status"] == "running" or (res["status"] == "failed" and res["attempts"] < MAX_ATTEMPTS):
            return ["читаю документ…"]
        if res["status"] == "failed":
            return ["не удалось прочитать документ, откройте файл сами"]
        s = res["summary"]
        if not s:
            return ["прочитан, но выжимка не разобралась: " + res["raw"][:300]]
        if s.get("need_ocr") and s.get("method") != "ocr":
            return ["скан или фото: текст не распознан, OCR не настроен (нет ключа Google Vision)"]
        if s.get("readable") is False:
            return ["текста в файле не нашлось (не документ или неразборчиво)"]
        head = s.get("doc_type") or ("таблица позиций" if s.get("items") else "документ")
        if s.get("number"):
            head += f" № {s['number']}"
        if s.get("date"):
            head += f" от {s['date']}"
        totals = s.get("totals") or {}
        facts = []
        if totals.get("positions"):
            facts.append(f"{totals['positions']} позиций")
        if totals.get("qty") is not None:
            facts.append(f"{fmt(totals['qty'])} шт всего")
        if totals.get("sum") is not None:
            facts.append(f"сумма {fmt(totals['sum'])} {totals.get('currency') or ''}".rstrip())
        out = [head + (": " + ", ".join(facts) if facts else "")]
        if s.get("parties"):
            out.append("стороны: " + "; ".join(map(str, s["parties"]))[:300])
        items = s.get("items") or []
        for it in items[:ITEMS_IN_CONTEXT]:
            line = " ".join(str(it.get(k)) for k in ("name", "size") if it.get(k))
            if it.get("qty") is not None:
                line += f" × {fmt(it['qty'])}"
            out.append("· " + line)
        if len(items) > ITEMS_IN_CONTEXT:
            out.append(f"· … и ещё {len(items) - ITEMS_IN_CONTEXT} позиций")
        if not items and s.get("preview"):  # таблицы нет (договор, письмо): агенту — начало текста
            out.append("начало текста: " + re.sub(r"\s+", " ", s["preview"])[:PREVIEW_IN_CONTEXT])
        notes = s.get("notes")
        if notes:
            out.append("важно: " + ("; ".join(map(str, notes)) if isinstance(notes, list) else str(notes))[:400])
        return out


def fmt(n) -> str:
    """1157220 → «1 157 220», 1.5 → «1.5»."""
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    return f"{n:,}".replace(",", " ") if isinstance(n, int) else str(n)
