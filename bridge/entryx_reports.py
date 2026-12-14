"""Авторизованные отчёты по всей компании. Уровень доступа как у трекера проектов."""

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal

import report_demo
import report_facts
import report_journal
import report_training
from engine import BUSINESS_TZ, PROCESS
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel
from report_data import Snapshot
from report_money import deals
from report_people import people
from report_quality import quality
from report_supply import city, logistics, trips

ROOT = Path(__file__).with_name("static") / "analytics"
TEMPLATES = Environment(loader=FileSystemLoader(ROOT), autoescape=True, undefined=StrictUndefined)
PAGES = {
    "people": ("Люди", "Все роли", people),
    "deals": ("Сделки и деньги", "Все менеджеры", deals),
    "logistics": ("Заводы и логистика", "Все направления", logistics),
    "quality": ("Качество и потери", "Все источники", quality),
}
PERIODS = (7, 30, 90, 180, 365)
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
WEEK = "Понедельник Вторник Среда Четверг Пятница Суббота Воскресенье".split()
NO_CACHE = {"Cache-Control": "private, no-store"}


def context(s, page, group=""):
    title, label, build = PAGES[page]
    if page == "people":
        choices = {t["role"]: PROCESS["roles"].get(t["role"], {}).get("name", t["role"]) for t in s.tasks}
    elif page == "deals":
        choices = {d["manager"]: s.names[d["manager"]] for d in s.deals.values() if d["manager"]}
    elif page == "quality":
        choices = {r["source"]: r["source"] for r in s.period_facts("issue", "claim")}
    else:
        choices = {t["route"]: t["route"] for t in trips(s)}
        choices.update({city(d): city(d) for d in s.deals.values() if d["delivered"]})
    if group and group not in choices:
        raise HTTPException(400, "Неизвестный фильтр")
    now = s.now
    periods = [(n, f"{now - timedelta(days=n - 1):%d.%m.%Y} – {now:%d.%m.%Y}") for n in PERIODS]
    return dict(
        demo=False,
        training=False,
        page=page,
        title=title,
        all_groups=label,
        days=s.period,
        periods=periods,
        group=group,
        groups=[("", label), *sorted(choices.items(), key=lambda row: row[1])],
        now=f"{WEEK[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}, {now:%H:%M}",
        **build(s, group),
    )


def render(data):
    return TEMPLATES.get_template(data["page"] + ".html").render(data)


def admin(request):
    if request.state.agents is not None:
        raise HTTPException(403, "Общая аналитика доступна администратору")


class Action(BaseModel):
    task_id: str
    agent: str
    action: Literal["open", "wait", "resume"]


# Only rendered examples are cached. No request, authentication or CRM objects enter this path.
DEMO_HEADERS = {"Cache-Control": "public, max-age=300", "X-Robots-Tag": "noindex, nofollow"}


@lru_cache(maxsize=128)
def demo_html(page, days, group, today):
    sample = report_demo.preview(today, days)
    data = context(sample, page, group)
    data["demo"] = True
    return render(data)


def configure_reports(app, engine, crm, own_task):
    @app.get("/demo", include_in_schema=False)
    def demo(page: str = "people", days: int = 90, group: str = ""):
        if page not in PAGES or days not in PERIODS or len(group)>80:
            raise HTTPException(404)
        today = datetime.now(BUSINESS_TZ).replace(hour=12,minute=0,second=0,microsecond=0)
        return HTMLResponse(demo_html(page, days, group, today), headers=DEMO_HEADERS)

    @app.get("/demo/report.css", include_in_schema=False)
    def demo_css():
        css = (ROOT/"report.css").read_text("utf8").replace("/analytics/", "/demo/")
        return HTMLResponse(css, media_type="text/css", headers=DEMO_HEADERS)

    @app.get("/demo/{font}", include_in_schema=False)
    def demo_font(font: str):
        if font not in ("inter-3.woff2","inter-4.woff2","inter-5.woff2"):
            raise HTTPException(404)
        return FileResponse(ROOT / font, headers=DEMO_HEADERS)

    def report(request, page, days, group):
        admin(request)
        if page not in PAGES:
            raise HTTPException(404)
        if days not in PERIODS:
            raise HTTPException(400, "Неизвестный период")
        training = request.query_params.get("training") == "1"
        rows = [d for d in crm.list("opportunities") if (d.get("name") or "").startswith(report_training.PREFIX) == training]
        now = datetime.now(BUSINESS_TZ)
        data = report_training.training_snapshot(rows, now, days) if training else Snapshot(engine, rows, now, days)
        return dict(context(data, page, group), training=training)

    @app.get("/analytics")
    @app.get("/analytics/{page}")
    def analytics(request: Request, page: str = "people", days: int = 90, group: str = ""):
        admin(request)
        if page in ("report.css", "inter-3.woff2", "inter-4.woff2", "inter-5.woff2"):
            return FileResponse(ROOT / page)
        return HTMLResponse(render(report(request, page, days, group)), headers=NO_CACHE)

    @app.get("/api/analytics/{page}")
    def analytics_data(request: Request, page: str, days: int = 90, group: str = ""):
        return JSONResponse(report(request, page, days, group), headers=NO_CACHE)

    @app.post("/api/analytics/facts")
    def import_facts(request: Request, batch: report_facts.Import):
        admin(request)
        deals = {d["id"] for d in crm.list("opportunities")}
        try:
            report_facts.save(
                engine.store,
                batch,
                request.state.user,
                deals,
                {p["login"] for p in report_journal.owners(engine)},
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"saved": len(batch.facts)}

    @app.post("/api/task-activity")
    def activity(request: Request, body: Action):
        own_task(request, body.task_id, body.agent)
        try:
            return {"waiting": report_journal.action(engine.store, body.task_id, body.action)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
