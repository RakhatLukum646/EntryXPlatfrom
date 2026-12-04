"""Manual service tasks, isolated from both Supabase requests and the CRM flow."""
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field


class NewServiceTask(BaseModel):
    id: UUID
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=8000)
    assignee: str = Field(default="", max_length=200)
    due_date: date | None = None
    urgency: Literal["normal", "urgent"] = "normal"


class TaskStatusChange(BaseModel):
    status: Literal["open", "in_progress", "closed", "cancelled"]
    version: int = Field(ge=1)


class ServiceTasks:
    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS service_tasks (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
            assignee TEXT NOT NULL, due_date TEXT, urgency TEXT NOT NULL,
            status TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, closed_by TEXT, closed_at TEXT,
            version INTEGER NOT NULL, history TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS service_chat (
            id TEXT PRIMARY KEY, login TEXT NOT NULL, kind TEXT NOT NULL, card_id TEXT NOT NULL,
            query TEXT NOT NULL, answer TEXT NOT NULL, task TEXT, created_at TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS service_chat_card ON service_chat(login,kind,card_id,created_at)")
        return db

    def conversation(self, login, kind, card_id):
        db = self.connect()
        try:
            rows = db.execute("""SELECT * FROM service_chat WHERE login=? AND kind=? AND card_id=?
                ORDER BY created_at DESC,id DESC LIMIT 30""", [login, kind, str(card_id)]).fetchall()
            return [{**dict(r), "task": json.loads(r["task"]) if r["task"] else None} for r in reversed(rows)]
        finally:
            db.close()

    def save_turn(self, login, kind, card_id, question, response):
        db = self.connect()
        try:
            with db:
                db.execute("INSERT OR IGNORE INTO service_chat VALUES (?,?,?,?,?,?,?,?)", (
                    str(question.id), login, kind, str(card_id), question.query.strip(), response["answer"],
                    json.dumps(response["task"], ensure_ascii=False) if response["task"] else None,
                    datetime.now(timezone.utc).isoformat()))
        finally:
            db.close()

    @staticmethod
    def unpack(row):
        if row is None:
            raise HTTPException(404, "Задача не найдена")
        result = dict(row)
        result["history"] = json.loads(result["history"])
        return result

    def list(self, status="active", offset=0):
        clause, args = "", []
        if status == "active":
            clause = "WHERE status IN ('open','in_progress')"
        elif status != "all":
            clause, args = "WHERE status=?", [status]
        db = self.connect()
        try:
            rows = db.execute(f"SELECT * FROM service_tasks {clause} ORDER BY created_at DESC,id DESC LIMIT 51 OFFSET ?", [*args, offset]).fetchall()
            return {"items": [self.unpack(r) for r in rows[:50]], "has_more": len(rows) > 50}
        finally:
            db.close()

    def get(self, task_id):
        db = self.connect()
        try:
            return self.unpack(db.execute("SELECT * FROM service_tasks WHERE id=?", [str(task_id)]).fetchone())
        finally:
            db.close()

    def create(self, task, login):
        if not task.title.strip():
            raise HTTPException(422, "Введите название задачи")
        now = datetime.now(timezone.utc).isoformat()
        history = json.dumps([{"text": "Задача создана", "actor": login, "at": now}], ensure_ascii=False)
        db = self.connect()
        try:
            with db:
                existing = db.execute("SELECT * FROM service_tasks WHERE id=?", [str(task.id)]).fetchone()
                if existing:
                    if existing["created_by"] != login:
                        raise HTTPException(409, "Идентификатор задачи уже используется")
                    return self.unpack(existing)
                db.execute("INSERT INTO service_tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    str(task.id), task.title.strip(), task.description.strip(), task.assignee.strip(),
                    task.due_date.isoformat() if task.due_date else None, task.urgency, "open", login,
                    now, now, None, None, 1, history))
            return self.get(task.id)
        finally:
            db.close()

    def change_status(self, task_id, change, login):
        now = datetime.now(timezone.utc).isoformat()
        db = self.connect()
        try:
            with db:
                row = self.unpack(db.execute("SELECT * FROM service_tasks WHERE id=?", [str(task_id)]).fetchone())
                if row["version"] != change.version:
                    raise HTTPException(409, "Задача уже изменилась. Обновите карточку.")
                if row["status"] == change.status:
                    return row
                labels = {"open": "Задача открыта", "in_progress": "Задача взята в работу", "closed": "Задача закрыта", "cancelled": "Задача отменена"}
                row["history"].append({"text": labels[change.status], "actor": login, "at": now})
                result = db.execute("""UPDATE service_tasks SET status=?,updated_at=?,closed_at=?,closed_by=?,
                    version=version+1,history=? WHERE id=? AND version=?""", (
                    change.status, now, now if change.status == "closed" else None,
                    login if change.status == "closed" else None, json.dumps(row["history"], ensure_ascii=False),
                    str(task_id), change.version))
                if result.rowcount != 1:
                    raise HTTPException(409, "Задача уже изменилась. Обновите карточку.")
            return self.get(task_id)
        finally:
            db.close()
