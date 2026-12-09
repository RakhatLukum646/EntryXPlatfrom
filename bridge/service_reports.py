"""DoorApp work evidence: private Storage objects and native media/history records."""
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field
from typing import Literal

MAX_MEDIA = 25 * 1024 * 1024
MEDIA_FIELDS = "id,request_id,kind,stage,storage_path,mime_type,size_bytes,created_at"


class WorkReport(BaseModel):
    id: UUID
    comment: str = Field(min_length=1, max_length=4000)
    cause: Literal["installation", "factory", "resident", "unknown"] = "unknown"
    media_ids: list[UUID] = Field(min_length=1, max_length=8)
    close: bool = False
    expected_updated_at: str


def media_type(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "photo", "image/jpeg", "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "photo", "image/png", "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "photo", "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "photo", "image/webp", "webp"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "photo", "image/heic", "heic"
        if brand in (b"avif", b"avis"):
            return "photo", "image/avif", "avif"
        if brand == b"qt  ":
            return "video", "video/quicktime", "mov"
        if brand in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"MSNV", b"dash"):
            return "video", "video/mp4", "mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in data[:4096]:
        return "video", "video/webm", "webm"
    raise HTTPException(422, "Выберите фото JPEG, PNG, WebP, HEIC или видео MP4, MOV, WebM")


def upload_media(client, request_id, data, stage='after'):
    if stage not in {'before', 'after'}:
        raise HTTPException(422, 'Неверный тип вложения')
    row = client.get(request_id)
    if row["status"] in {"closed", "cancelled"}:
        raise HTTPException(409, "Сначала откройте заявку заново")
    if not data:
        raise HTTPException(422, "Файл пуст")
    if len(data) > MAX_MEDIA:
        raise HTTPException(413, "Один файл — не больше 25 МБ")
    kind, mime, extension = media_type(data)
    media_id = str(uuid4())
    prefix = str(row['complex_id'])+'/' if row.get('complex_id') else ''
    path = f"{prefix}{request_id}/{stage}/{media_id}.{extension}"
    client.storage("POST", "object/request-media/" + quote(path, safe="/"), content=data,
                   headers={"Content-Type": mime, "x-upsert": "false"})
    try:
        rows = client.call("POST", "media", body={"id": media_id, "request_id": str(request_id), "complex_id": row.get('complex_id'),
                           "kind": kind, "stage": stage, "storage_path": path,
                           "mime_type": mime, "size_bytes": len(data)})
        return rows[0]
    except Exception:
        # Only remove the new object from this attempt; never touch existing evidence.
        try:
            client.storage("DELETE", "object/request-media", body={"prefixes": [path]})
        except HTTPException:
            pass
        raise


def save_report(client, request_id, report, login):
    from service import StatusChange
    if not report.comment.strip():
        raise HTTPException(422, "Опишите выполненную работу")
    row = client.get(request_id)
    causes = {"installation": "Монтаж", "factory": "Завод", "resident": "Жилец", "unknown": "Не определена"}
    body = "Фото/видеоотчёт\nРезультат: " + report.comment.strip() + "\nПричина: " + causes[report.cause]
    evidence = client.call("GET", "media", params={"request_id": f"eq.{request_id}", "stage": "eq.after",
                           "id": "in.(" + ",".join(str(x) for x in report.media_ids) + ")", "select": MEDIA_FIELDS})
    if {m["id"] for m in evidence} != {str(x) for x in report.media_ids}:
        raise HTTPException(422, "Фото и видео должны быть сохранены в этой заявке")
    previous = client.call("GET", "request_history", params={"id": f"eq.{report.id}", "select": "*"})
    paths = sorted(m["storage_path"] for m in evidence)
    if previous:
        old = previous[0]
        if (old.get("request_id") != str(request_id) or old.get("actor_name") != login or
                old.get("body") != body or sorted(old.get("media_paths") or []) != paths):
            raise HTTPException(409, "Этот идентификатор отчёта уже использован")
    else:
        if row["status"] in {"closed", "cancelled"}:
            raise HTTPException(409, "Заявка уже закрыта. Обновите карточку.")
        if row["updated_at"] != report.expected_updated_at:
            raise HTTPException(409, "Заявка изменилась. Обновите карточку перед сохранением отчёта.")
        ordered = sorted(evidence, key=lambda m: m["storage_path"])
        client.call("POST", "request_history", body={"id": str(report.id), "request_id": str(request_id),
                    "kind": "comment", "body": body, "actor_name": login,
                    "media_paths": [m["storage_path"] for m in ordered],
                    "media_kinds": [m["kind"] for m in ordered],
                    "event_key": "entryx-report:" + str(report.id), "created_at": datetime.now(timezone.utc).isoformat()})
    # Evidence and the report survive an unsuccessful close, so retry never loses work.
    if report.close and row["status"] != "closed":
        row = client.change_status(request_id, StatusChange(status="closed", expected_updated_at=report.expected_updated_at), login)
    return {"item": row, "report_id": str(report.id), "saved": True}
