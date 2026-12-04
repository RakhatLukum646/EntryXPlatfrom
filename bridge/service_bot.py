"""Card-scoped Dify assistant. It returns answers/task drafts and has no write tools."""
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError


class ServiceQuestion(BaseModel):
    id: UUID
    query: str = Field(min_length=1, max_length=4000)


class TaskDraft(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=8000)
    assignee: str = Field(default="", max_length=200)
    due_date: date | None = None
    urgency: Literal["normal", "urgent"] = "normal"


def card_context(kind, item, history):
    # No credentials, contacts, financial amounts, storage paths or other cards.
    keys = ("id", "title", "description", "assignee", "due_date", "status", "urgency", "work_type", "work_detail",
            "problem", "note", "product", "door_type", "lock_model", "is_replacement", "is_factory_defect",
            "planned_date", "received_at", "created_at", "updated_at", "closed_at",
            "stage_quoted_at", "stage_approved_at", "stage_production_at", "stage_delivered_at")
    result = {k: item[k][:3000] if isinstance(item[k], str) else item[k] for k in keys if item.get(k) is not None}
    if kind == "request":
        result["complex_name"] = (item.get("complex") or {}).get("name")
        result["apartment"] = (item.get("apartment") or {}).get("number")
    result["kind"] = kind
    events = history[:30] if kind == "request" else list(reversed(history))[:30]
    result["history"] = [{"text": str(h.get("body") or h.get("text") or "")[:1500],
                          "at": h.get("created_at") or h.get("at"),
                          "attachment_count": len(h.get("media_paths") or [])} for h in events]
    result["attachment_contents_available"] = False
    return result


def parse_answer(answer):
    if not isinstance(answer, str) or len(answer) > 24000:
        raise HTTPException(502, "Бот вернул некорректный ответ. Повторите вопрос.")
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip(), flags=re.I)
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("answer"), str) or not data["answer"].strip():
            raise ValueError()
        draft = data.get("task")
        if draft is not None:
            draft = TaskDraft.model_validate(draft)
            if not draft.title.strip():
                raise ValueError()
        return {"answer": data["answer"].strip()[:8000], "task": draft.model_dump(mode="json") if draft else None}
    except (ValueError, ValidationError, TypeError):
        raise HTTPException(502, "Бот вернул некорректный ответ. Повторите вопрос.") from None


class ServiceBot:
    def __init__(self, transport=None):
        self.transport = transport

    @property
    def configured(self):
        return bool(os.getenv("DIFY_SERVICE_KEY")) and os.getenv("SERVICE_BOT_ENABLED", "true").lower() not in {"0", "false", "no"}

    def ask(self, login, kind, card_id, question, context, previous):
        key = os.getenv("DIFY_SERVICE_KEY", "")
        if not self.configured:
            raise HTTPException(503, "Бот сервиса ещё не подключён к Dify")
        identity = hashlib.sha256(f"{login}:{kind}:{card_id}".encode()).hexdigest()
        payload = {"inputs": {
            "card_context": json.dumps(context, ensure_ascii=False),
            "chat_history": json.dumps([{"question": t["query"][:1000], "answer": t["answer"][:1500]} for t in previous[-8:]], ensure_ascii=False),
            "today": datetime.now(timezone(timedelta(hours=6))).date().isoformat()},
            "query": question, "response_mode": "blocking", "user": "service-" + identity,
            "auto_generate_name": False}
        try:
            with httpx.Client(timeout=httpx.Timeout(90, connect=10), trust_env=False, transport=self.transport) as client:
                response = client.post(os.getenv("DIFY_SERVICE_API", os.getenv("DIFY_API", "http://localhost/v1")).rstrip("/") + "/chat-messages",
                                       headers={"Authorization": "Bearer " + key}, json=payload)
            if response.status_code == 429:
                raise HTTPException(429, "Лимит бота временно исчерпан. Попробуйте позже.")
            response.raise_for_status()
            return parse_answer(response.json().get("answer"))
        except httpx.TimeoutException:
            raise HTTPException(504, "Бот не успел ответить. Попробуйте ещё раз.") from None
        except (httpx.HTTPError, ValueError, AttributeError):
            raise HTTPException(502, "Dify временно недоступен. Попробуйте позже.") from None
