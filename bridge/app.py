"""Мост Entryx: Twenty CRM <-> процесс <-> агенты Dify.

Запуск: в Docker — `docker compose up -d --build` в папке bridge (перезапускается сам, работает без сессии).
Для отладки локально: ..\\.venv\\Scripts\\python -m uvicorn app:app --port 8787
Где сделки и на ком они: http://localhost:8787/status

События приходят двумя путями:
- вебхук Twenty на POST /twenty/webhook (opportunity.*, task.updated);
- опрос CRM раз в POLL_SECONDS — подстраховка, если вебхук не дошёл.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse

load_dotenv(Path(__file__).with_name(".env"))

from role_navigation import ROLE_COOKIE, RoleNavigation, is_service, SERVICE_LEAD
from auth import COOKIE, INTERNAL, PUBLIC, SESSION_DAYS, Auth  # noqa: E402
from engine import (  # noqa: E402
    BUSINESS_TZ,
    DOC_TYPES, PROCESS, STAGES, STEP_CATALOG, Agents, Engine, Pending, Store, chain_next, options_of, slim_deal, spawned,
    checks_of, fill, payment_rest, step_of, upload_kinds,
)
from chat_views import (  # noqa: E402
    CMD_ACTIONS, CMD_CONFIRM, CMD_DRAFT, CMD_OPTION, CMD_PROJECTS, COMMANDS, PENDING_MARK, PUBLIC_URL, ChatViews, kick,
)
from inbox import hot_count, inbox  # noqa: E402
from tracker import all_tasks, tracker  # noqa: E402
import report_journal as metrics
from entryx_reports import configure_reports
from twenty import Twenty  # noqa: E402
import appdata  # noqa: E402
from logistics_request import USE_FORM  # noqa: E402
import carrier  # noqa: E402
from pto import Client, Pto  # noqa: E402
import doc_reader  # noqa: E402
import doc_check  # noqa: E402
from mailer import Mailer  # noqa: E402
from registry import Registry  # noqa: E402
import webchat  # noqa: E402
import chat_docs  # noqa: E402
from bot import ERRANDS, Bot  # noqa: E402
import delivery_docs  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # URL загрузки Twenty содержит временный токен доступа.
log = logging.getLogger("entryx.bridge")

crm = Twenty(os.getenv("TWENTY_URL", "http://localhost:3000"), os.environ["TWENTY_API_KEY"])
DB_PATH = Path(os.getenv("BRIDGE_DB") or Path(__file__).with_name("bridge.db"))
engine = Engine(crm, Agents(os.getenv("DIFY_API", "http://localhost/v1")), Store(DB_PATH))
class TimedLock:
    """Общий замок моста. Если кто-то ждёт его дольше SLOW_WAIT или держит дольше SLOW_HOLD секунд —
    пишем в журнал, кто именно (цикл синхронизации, ответ из карточки, вебхук Twenty…): так видно, что тормозит."""

    SLOW_WAIT, SLOW_HOLD = 1.0, 3.0

    def __init__(self) -> None:
        self._lock, self._held = threading.Lock(), {}
        self._count, self._waiting = threading.Lock(), 0

    def let_waiting_go(self, limit: float = 5.0) -> None:
        """Фоновый обход зовёт это перед очередной сделкой: сначала замок получают те, кто уже ждёт.
        Без этого обход, отпустив замок, тут же забирал бы его снова."""
        until = time.monotonic() + limit
        while self._waiting and time.monotonic() < until:
            time.sleep(0.005)

    def __enter__(self) -> "TimedLock":
        who = sys._getframe(1).f_code.co_name
        asked = time.monotonic()
        with self._count:
            self._waiting += 1
        try:
            self._lock.acquire()
        finally:
            with self._count:
                self._waiting -= 1
        got = time.monotonic()
        self._held[threading.get_ident()] = (who, got)
        if got - asked > self.SLOW_WAIT:
            log.warning("lock: %s ждал замок %.1f с", who, got - asked)
        return self

    def __exit__(self, *exc) -> None:
        who, got = self._held.pop(threading.get_ident(), ("?", time.monotonic()))
        held = time.monotonic() - got
        self._lock.release()
        if held > self.SLOW_HOLD:
            log.warning("lock: %s держал замок %.1f с", who, held)


lock = TimedLock()
sync_pass = threading.Lock()  # обходы CRM идут по одному; замок моста внутри обхода берётся на каждую сделку отдельно
app = FastAPI(title="Entryx bridge", docs_url=None, redoc_url=None, openapi_url=None)
auth = Auth(DB_PATH.parent)
engine.accounts = auth.accounts
import doc_formats
from core_context import task_actor, identity as core_identity, can_see_task, can_see_deal, advisory_ok, Advisory, SignatureReview, signature_reviewed
import installation_switch
from staff import configure_staff
assign_staff_tasks = configure_staff(app,auth,engine,crm,PROCESS)
from analytics_reader import configure_reader, PATH as ANALYTICS_READER_PATH
configure_reader(app,engine,crm,auth)
from analytics_mcp import configure_mcp, PATH as MCP_PATH
configure_mcp(app,engine,crm,auth)


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Вход — в самом приложении (/login), а не Basic Auth в nginx. Внутренние адреса — только изнутри сервера."""
    path = request.url.path
    # This exact read-only endpoint validates its own scoped credential.
    if path == MCP_PATH or (request.method=='GET' and path==ANALYTICS_READER_PATH):
        return await call_next(request)
    if path in PUBLIC:
        return await call_next(request)
    if path in INTERNAL and auth.internal(request.client.host if request.client else None, request.headers):
        if access:=request.query_params.get('access'):
            login=auth.context_user(access,request.query_params.get('agent',''))
            if not login:return JSONResponse({'detail':'Контекст сотрудника недействителен'},status_code=403)
            token=core_identity.set(login)
            actor_token = task_actor.set((login, auth.users[login]["name"]))
            try:
                return await call_next(request)
            finally:
                task_actor.reset(actor_token)
                core_identity.reset(token)
        return await call_next(request)
    login, request.state.operator, request.state.expires = auth.session(request.cookies.get(COOKIE))
    if request.state.operator and request.method not in {'GET', 'HEAD', 'OPTIONS'}:
        if path.startswith('/api/push/'):
            return JSONResponse({'detail':'Уведомления устройства доступны в своём профиле'}, status_code=403)
        log.info("staff session admin=%r employee=%r %s %r", request.state.operator, login, request.method, path)
    if not login:
        if request.method == "GET" and not path.startswith(("/api/", "/files/")) and path not in INTERNAL:
            nxt = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse("/login?next=" + quote(nxt, safe=""), status_code=303)
        return JSONResponse({"detail": "Войдите в приложение"}, status_code=401)
    agents = auth.agents_of(login)
    if not installation_switch.ENABLED:
        if path.startswith(('/installation','/api/installation','/service-install')):
            return JSONResponse({'detail':'Страница не найдена'},status_code=404)
        if agents == ['foreman'] and path not in {'/api/logout','/api/whoami'}:
            return JSONResponse({'detail':'Доступ приостановлен'},status_code=403)
    discussion_path = path in {'/discussions.js','/api/discussions'} or path.startswith('/api/discussions/')
    if agents == ['foreman'] and not discussion_path:
        if path in {'/','/app'}:
            return RedirectResponse('/installation',status_code=303)
        if path not in {'/installation','/app.css','/api/installation','/api/installation-notices','/api/logout','/api/whoami'} and not path.startswith(('/api/installation/','/files/')):
            return JSONResponse({'detail':'Доступен только монтаж'},status_code=403)
    # Адреса для Dify и Twenty из браузера: менять процесс может только админ, читать — каждый только свою роль.
    if path in INTERNAL and agents is not None and (path in {'/sync','/twenty/webhook'} or request.query_params.get('agent') not in agents):
        return JSONResponse({'detail':'Эта роль вам недоступна'}, status_code=403)
    if auth.users[login].get('service_role') and not agents:
        if not (discussion_path or path.startswith('/api/service/') or path.startswith('/api/advances') or path.startswith('/service') or
                path.startswith('/api/payments') or path in {'/payments','/payments.js','/payment-assets/payment-form.js','/form-validation.js'} or
                path in {'/app','/','/api/agents','/api/whoami','/api/session/return','/api/logout','/mobile-shell.js','/mobile-shell.css'}):
            return JSONResponse({'detail': 'Эта роль вам недоступна'}, status_code=403)
    if agents is not None and not auth.users[login].get('service_role') and path in {'/status','/api/tracker','/api/tasks','/tasks'}:
        return JSONResponse({'detail':'Откройте свои задачи в приложении'},status_code=403)
    agent = request.query_params.get('agent', '')
    service_path = path.startswith('/service') or path.startswith('/api/service/')
    referer = urlparse(request.headers.get('referer', ''))
    referer_role = parse_qs(referer.query).get('agent', [''])[0] if referer.netloc == request.url.netloc and referer.path.startswith('/service') else ''
    selected = agent or referer_role or request.cookies.get(ROLE_COOKIE, '')
    if service_path or (path == '/app' and is_service(agent)):
        if not selected or not is_service(selected):
            selected = navigation.default(login)
            if not is_service(selected): selected = SERVICE_LEAD
        try:
            request.state.service_view = navigation.service_view(login, selected)
            request.state.active_role = selected
        except HTTPException as exc:
            return JSONResponse({'detail':exc.detail}, status_code=exc.status_code)
    if is_service(agent) and not service_path and path != '/app':
        return JSONResponse({'detail':'Откройте эту роль в разделе сервиса'},status_code=403)
    if agents is not None and agent and not is_service(agent) and agent not in agents:
        return JSONResponse({'detail': 'Эта роль вам недоступна'}, status_code=403)
    request.state.user, request.state.agents = login, agents
    # Сотрудник видит только назначенное ему; у администратора ограничения по исполнителю нет.
    employee = bool(auth.users[login].get('account_id')) and agents is not None
    token=core_identity.set(login if employee else None)
    actor_token = task_actor.set((login, auth.users[login]["name"]))
    try:
        if employee:
            identifiers=dict(request.query_params)
            if request.method=='POST' and request.headers.get('content-type','').startswith('application/json'):
                try:
                    identifiers.update(await request.json())
                except (ValueError,TypeError):
                    return JSONResponse({'detail':'Некорректный запрос'},status_code=400)
            if identifiers.get('task_id') and not can_see_task(engine,str(identifiers['task_id'])):
                return JSONResponse({'detail':'Задача не найдена'},status_code=404)
            if identifiers.get('deal_id') and not can_see_deal(engine,str(identifiers['deal_id'])):
                return JSONResponse({'detail':'Проект не найден'},status_code=404)
        return await call_next(request)
    finally:
        task_actor.reset(actor_token)
        core_identity.reset(token)


def check_agent(request: Request, agent: str) -> None:
    """POST с ролью в теле: роль должна быть доступна вошедшему (админу — все)."""
    agents = getattr(request.state, "agents", None)
    if agents is not None and agent not in agents:
        raise HTTPException(403, "Эта роль вам недоступна")


def own_task(request: Request, task_id: str, agent: str) -> tuple:
    """Открыть и менять можно только задачу своей роли, назначенную этому человеку."""
    check_agent(request, agent)
    row = engine.store.task_row(task_id)
    if not row or not can_see_task(engine, task_id) or row[4] not in PROCESS["agents"].get(agent, {}).get("roles", []):
        raise HTTPException(404, "Не нашёл эту задачу среди ваших.")
    return row


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "login.html", headers={"Cache-Control": "no-store"})


@app.post("/api/login")
async def login_api(request: Request) -> JSONResponse:
    body = await request.json()
    login = str(body.get("login") or "")
    try:
        ok = auth.check(login, str(body.get("password") or ""), auth.client_ip(request))
    except PermissionError as exc:
        raise HTTPException(429, str(exc)) from exc
    if not ok:
        raise HTTPException(401, "Неверный логин или пароль")
    canonical_login = auth.find(login)
    previous_login = auth.user(request.cookies.get(COOKIE))
    if previous_login and previous_login != canonical_login:
        if device_id := request.cookies.get(DEVICE_COOKIE):
            push_service.store.disconnect(device_id, previous_login)
    res = JSONResponse({"ok": True, "next": "/app"})
    res.delete_cookie(ROLE_COOKIE, path="/")
    res.set_cookie(COOKIE, auth.issue(canonical_login), max_age=SESSION_DAYS * 86400, httponly=True,
                   samesite="lax", secure=_secure(request), path="/")
    return res


@app.post("/api/logout")
def logout_api(request: Request) -> JSONResponse:
    if device_id := request.cookies.get(DEVICE_COOKIE):
        push_service.store.disconnect(device_id, request.state.operator or request.state.user)
    res = JSONResponse({"ok": True})
    res.delete_cookie(COOKIE, path="/")
    res.delete_cookie(ROLE_COOKIE, path="/")
    res.delete_cookie(DEVICE_COOKIE, path="/")
    return res


def switchable(login, user):
    if user.get('agents') is None:
        return False
    key = navigation.default(login)
    return bool(key) and (key != 'foreman' or installation_switch.ENABLED)


def session_response(request, login, operator=None):
    expires = request.state.expires
    session = auth.issue(login, expires=expires, operator=operator)
    if (auth.session(session)[:2] != (login, operator)
            or auth.session(request.cookies.get(COOKIE)) != (request.state.user, request.state.operator, expires)):
        raise HTTPException(403, "Доступ изменился, войдите снова")
    log.info("staff switch from=%r to=%r", request.state.user, login)
    res = JSONResponse({"next": "/app?agent=" + quote(navigation.default(login), safe="") + "#home"},
                       headers={"Cache-Control": "no-store"})
    res.delete_cookie(ROLE_COOKIE, path="/")
    res.set_cookie(COOKIE, session, max_age=max(0, expires - int(time.time())), httponly=True,
                   samesite="lax", secure=_secure(request), path="/")
    return res


@app.post("/api/session/employee")
def enter_employee(request: Request, body: dict):
    if request.state.agents is not None or request.headers.get("X-Entryx-Switch") != "1":
        raise HTTPException(403, "Только для администратора")
    login = str(body.get("login") or "")
    if not switchable(login, auth.users.get(login, {})):
        raise HTTPException(403, "Сотрудник недоступен")
    return session_response(request, login, request.state.user)


@app.post("/api/session/return")
def return_admin(request: Request):
    if not request.state.operator or request.headers.get("X-Entryx-Switch") != "1":
        raise HTTPException(403, "Нет исходной сессии администратора")
    return session_response(request, request.state.operator)


@app.get("/api/whoami")
def whoami(request: Request) -> dict:
    login = request.state.user
    extra = {}
    if request.state.agents is None:
        extra['employees'] = sorted(
            (dict(login=key, name=user['name'], agent=navigation.default(key))
             for key, user in auth.users.items() if switchable(key, user)),
            key=lambda item: (item['name'].casefold(), item['login']))
    elif request.state.operator:
        extra['switched'] = True
    return {**extra, "installation": "/installation" if installation_switch.ENABLED and (request.state.agents is None or bool(set(request.state.agents) & {'montazh','foreman','pto','priemka','manager','rukovoditel','zakupka','biot'})) else None,
            "login": login, "name": auth.users[login]["name"], 'admin':request.state.agents is None,
            'roles':auth.users[login].get('roles',[])}

from push import DEVICE_COOKIE, configure_push
push_service = configure_push(app, crm, engine, DB_PATH, auth=auth)

from advances import configure_advances
advance_store = configure_advances(app, auth, DB_PATH.with_name('advances.db'), push_service)
from payment_requests import configure_payments
configure_payments(app, auth, DB_PATH.with_name('payments.db'),
                   lambda: getattr(getattr(engine, 'document_reviewer', None), 'vision', None), push_service)

from service import configure_service
service_desk = configure_service(app, auth=auth, crm=crm)
navigation = RoleNavigation(auth, webchat.agents, service_desk)

from sales import configure_sales
FILES_DIR = Path(os.getenv("FILES_DIR") or DB_PATH.parent / "files")
configure_sales(app, crm, engine, lock, FILES_DIR)

from flow_console import configure_flow_console
flow_console = configure_flow_console(app, crm, DB_PATH.with_name('flow-console.db'), engine=engine, lock=lock)

from step_feedback import configure_step_feedback
configure_step_feedback(app, auth, crm, engine, lock, DB_PATH)


@app.middleware("http")
async def prevent_callback_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in ("/chat", "/context") or request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def sync_once() -> dict:
    """Обход CRM. Общий замок берётся на каждую сделку и задачу отдельно, чтобы ответы людей не ждали весь обход.
    Пока замок был отпущен, человек мог изменить сделку, поэтому под замком читаем её заново."""
    with sync_pass:
        marks = [("старт", time.monotonic())]
        lock.let_waiting_go()
        with lock:
            try:
                engine.upgrade()  # старые сделки — на карточки нового вида (после переноса шагов в процессе)
            except Exception:
                log.exception("upgrade of old tasks failed")
        lock.let_waiting_go()
        with lock:
            deals = crm.list("opportunities")
            assign_staff_tasks()
            service_desk.business.sync_core(installation_switch.service_snapshot(deals))
        marks.append(("подготовка", time.monotonic()))
        for deal in deals:
            lock.let_waiting_go()
            with lock:
                try:
                    if fresh := crm.get("opportunities", deal["id"]):
                        engine.on_deal(fresh)
                except Exception:
                    log.exception("sync failed for deal %s", deal["id"])
        marks.append(("сделки", time.monotonic()))
        closed = 0
        deal_ids = {d["id"] for d in deals}
        for task_id in engine.store.open_task_ids():
            row = engine.store.task_row(task_id)
            if not row or row[1] not in deal_ids:
                continue
            lock.let_waiting_go()
            with lock:
                try:
                    task = crm.get("tasks", task_id)
                except (RuntimeError, httpx.HTTPError):
                    continue
                if task and task.get("status") == "DONE":
                    try:
                        engine.on_task_done(task_id)  # уже закрытую человеком задачу второй раз не проведёт
                        closed += 1
                    except Exception:
                        log.exception("sync failed for task %s", task_id)
        marks.append(("задачи", time.monotonic()))
        # Поля бота в карточке сделки: обновляем, только если что-то изменилось.
        for deal in deals:
            lock.let_waiting_go()
            with lock:
                try:
                    if not (fresh := crm.get("opportunities", deal["id"])):
                        continue
                    fields = engine.crm_fields(deal["id"], fresh)
                    if fields and any((fresh.get(k) or "") != v for k, v in fields.items()):
                        crm.update("opportunities", deal["id"], fields)
                except Exception:
                    log.exception("failed to update status for deal %s", deal["id"])
        marks.append(("поля", time.monotonic()))
        if marks[-1][1] - marks[0][1] > 3:
            log.warning("sync: по частям: %s", ", ".join(f"{name} {t - marks[i][1]:.1f} с" for i, (name, t) in enumerate(marks[1:])))
        return {"deals": len(deals), "tasks_closed": closed}


def poll_forever() -> None:
    interval = int(os.getenv("POLL_SECONDS", "10"))
    while True:
        began, before = time.monotonic(), dict(getattr(crm, "stats", {}))
        try:
            sync_once()
        except Exception:
            log.exception("sync failed")
        if (spent := time.monotonic() - began) > 3:
            log.warning("sync: проход занял %.1f с", spent)
            if before:
                d = {k: crm.stats[k] - v for k, v in before.items()}
                log.warning("sync: запросов в Twenty %d за %.1f с, отказов по лимиту %d, ожидание %.1f с",
                            d["requests"], d["http"], d["limited"], d["limit_wait"])
        try:
            pto.poll()  # вне lock: ПТО может отвечать долго, а карточки должны работать
        except Exception:
            log.exception("pto poll failed")
        try:
            reader.poll()  # только ставит в фон: разбор документа идёт минуты, опрос не ждёт
        except Exception:
            log.exception("doc reader poll failed")
        try:
            if installation_switch.ENABLED:
                engine.installation_followup.tick(crm.list('opportunities'))
        except Exception:
            log.exception("installation follow-up failed")
        try:
            overdue_posts()
        except Exception:
            log.exception("overdue posts failed")
        time.sleep(interval)


def overdue_posts() -> int:
    """Шаг с `overdue_group` просрочен (сверка у Юлии) — один раз пишем в группу проекта."""
    store, now, posted = engine.store, datetime.now(timezone.utc), 0
    with store.lock:
        store.db.execute("create table if not exists overdue_post(task_id text primary key, at text)")
        store.db.commit()
    for task_id, deal_id, spec, due in store.db.execute(
            "select id, deal_id, spec, due from task where done=0 and due is not null and due != ''"
            " and id not in (select task_id from overdue_post)").fetchall():
        step = STEP_CATALOG.get(json.loads(spec or "{}").get("id")) or {}
        title = step.get("overdue_group")
        try:
            late = title and datetime.fromisoformat(due) < now
        except ValueError:
            late = False
        if not late:
            continue
        with store.lock:
            store.db.execute("insert or ignore into overdue_post values (?,?)", (task_id, now.isoformat(timespec="seconds")))
            store.db.commit()
        metrics.record(store, deal_id, "reminder", task_id)
        store.log(deal_id, "group", f"В группу: {title}")
        posted += 1
    return posted


@app.on_event("startup")
def start_polling() -> None:
    if os.getenv("POLL_SECONDS", "10") != "0":
        threading.Thread(target=poll_forever, daemon=True).start()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


def card_title(step: dict) -> str:
    """«[1/7] Сверить и загрузить спецификацию»: номер тот же, что в карте процесса в промпте агента."""
    if step.get("branch"):
        return f"[ветка] {step['task'].split('.')[0]}"
    return f"[{step.get('id') or step.get('card')}] {step.get('title') or step.get('task', '').split('.')[0]}"


def task_facts(deal: dict, row: tuple, holds: bool) -> list[str]:
    """Факты открытой задачи пользователя: кнопки, подписи, сервис ПТО и что откроется после закрытия."""
    task_id, deal_id, stage_key, wave = row[:4]
    step = step_of(row) or {}
    opts = options_of(step)
    out = ["  кнопки: " + "; ".join(f"«{o['label']}»" for o in opts)]
    for key in sorted({o["sign"] for o in opts if o.get("sign")}):
        signed = engine.store.signed(deal_id, key)
        out.append("  уже подписали: " + (", ".join(PROCESS["roles"][r]["person"] for r in signed) or "никто"))
    if (STEP_CATALOG.get(step.get("id")) or step).get("pto"):
        if not (views.pto and views.pto.client):
            state = "не настроен, в карточке только ссылка"
        else:
            run = views.pto.last(task_id)
            state = {"running": "обрабатывает файлы", "done": "результат готов",
                     "failed": "завершился ошибкой"}[run["status"]] if run else "не запускали"
        out.append(f"  сервис ПТО: {state}")
    nxt = chain_next(step) if step else None
    more = [s for s in ([nxt] if nxt else []) + spawned(step) if engine.needed(deal, s)]
    if more:
        out.append("  после закрытия откроется: " +
                   ", ".join(f"{PROCESS['roles'][s['role']]['person']} — {card_title(s)}" for s in more))
    if holds and not any(s.get("blocking", True) for s in more):
        out.append("  " + engine.forecast(deal, stage_key, wave, task_id))
    return out


def deal_facts(deal: dict) -> list[str]:
    """Что по сделке открыто прямо сейчас у всех ролей, шлюз этапа и какие документы уже есть."""
    deal_id, stage = deal["id"], STAGES.get(deal.get("stage"))
    if not stage:
        return []
    out = [f"{deal.get('name') or 'сделка'} · этап «{stage['label']}»:"]
    ids = engine.store.db.execute("select id from task where deal_id=? and done=0", (deal_id,)).fetchall()
    for (task_id,) in ids:
        row = engine.store.task_row(task_id)
        step = step_of(row) or {"card": row[5], "task": "задача"}
        mark = "держит переход" if views.holds_transition(row) else "переход не держит"
        if not engine.available(step, deal):
            mark += f", запланирована на {engine.available_on(step, deal).strftime('%d.%m.%Y')}"
        out.append(f"  открыто · {PROCESS['roles'][row[4]]['person']}: {card_title(step)} · {mark}")
    if not ids:
        out.append("  открытых задач нет")
    gate = stage.get("gate")
    if gate and engine.flag(deal, gate.get("when")):
        state = "выполнено" if engine.flag(deal, gate["flag"]) else f"НЕ выполнено. {gate['message']}"
        out.append(f"  шлюз на выходе из этапа, отметка «{PROCESS['flags'][gate['flag']]}»: {state}")
    # Деньги считает код: модель не должна вычислять долг и срок сама (замечание к письму-требованию).
    if rest := payment_rest(deal):
        out.append("  расчёт оплаты от системы — в письмах и ответах бери только эти значения, ничего не пересчитывай: "
                   + fill("к оплате {paymentRest} ₸; срок по договору {contractPaymentDue|не задан}; обещал оплатить {promisedPayDate|не называл};счёт № {shipmentCustomerInvoiceNumber|не указан}; "
                          "договор № {customerContractNumber|не распознан}; получатель {ourCompanyName|не указан}; "
                          "реквизиты: {ourRequisites|в счёте, не выдумывай их}",
                          {**deal, **engine.suggested({"autofill": "customer_contract"}, deal), "paymentRest": rest}))
    docs = [d for d in engine.store.docs(deal_id)
            if installation_switch.ENABLED or not d['kind'].startswith('install_')]
    latest = {d["kind"]: d["id"] for d in docs if d["kind"] in DOC_TYPES}
    from_pto = views.pto.result_ids(deal_id) if views.pto else set()
    names = [DOC_TYPES[k] + (" (последняя версия из сервиса ПТО)" if v in from_pto else "") for k, v in latest.items()]
    out.append("  загруженные документы: " + (", ".join(names) or "нет"))
    out += extra_notices.facts(deal_id)
    # Что внутри документов (воркфлоу Dify doc-reader): последняя версия каждого типа и до 3 файлов из чата.
    shown = [(DOC_TYPES[k], i) for k, i in latest.items()]
    shown += [(f"файл «{d['name']}»", d["id"]) for d in docs if d["kind"] not in DOC_TYPES][-3:]
    for label, doc_id in shown:
        lines = reader.brief(doc_id)
        if lines:
            out.append(f"  содержимое · {label}: {lines[0]}")
            out += [f"    {line}" for line in lines[1:]]
    # Подпись и печать договора — что увидела модель по самому файлу (doc-seal).
    if "contract" in latest:
        path = next((FILES_DIR / deal_id).glob(f"{latest['contract']}_*"), None)
        state = checker.seal(doc_check.sha(path.read_bytes())) if path else {"status": "none"}
        if state["status"] == "done":
            out.append(f"  подпись и печать договора: {state['text']}")
    # Договор агент читает целиком (до CONTRACT_IN_CONTEXT знаков): «о чём договор, дата, условия оплаты».
    if "contract" in latest:

        text = ((reader.result(latest["contract"]) or {}).get("text") or "").strip()
        if text:
            out.append(f"  текст договора (первые {min(len(text), CONTRACT_IN_CONTEXT)} знаков):")
            out.append("    " + re.sub(r"\s+", " ", text[:CONTRACT_IN_CONTEXT]))
    return out


def today_line(now: datetime) -> str:
    """Без этой строки модель не знает дату и называет «сегодня» ближайший срок."""
    day = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")[now.weekday()]
    return f"Сегодня: {day}, {now:%d.%m.%Y}. Сроки считай от этой даты."


@app.get("/context", response_class=PlainTextResponse)
def context(agent: str = "") -> str:
    """Живые данные для агента Dify: сделки и открытые задачи ролей агента. Без lock: Dify зовёт это, пока мост ждёт Dify."""
    roles = PROCESS["agents"].get(agent, {}).get("roles", [])
    # Первая строка-метка: флоу Dify по ней отправит следующее сообщение в мост как причину ответа.
    lines = [PENDING_MARK] if engine.store.pending(agent) else []
    lines.append(today_line(datetime.now(BUSINESS_TZ)))
    lines.append("Сделки:")
    deals = [d for d in crm.list("opportunities") if can_see_deal(engine,d['id'])]
    for deal in deals:
        d = slim_deal(deal)
        lines.append("- " + "; ".join(f"{k}: {v}" for k, v in d.items()))
    # Задачи — из базы моста, с названием сделки и пометкой «держит этап / параллельно»: иначе модель
    # видела «Сейчас шаг: Юлия» в сделке и отвечала «твоих задач нет», хотя параллельная задача была.
    by_id = {d["id"]: d for d in deals}
    mine = [r for r in views.live_items(agent)] if roles else []
    lines.append(f"\nОткрытые задачи пользователя (ВСЕ, включая параллельные): {len(mine)}." if roles else "\nОткрытые задачи:")
    if roles and not mine:
        lines.append("- нет")
    for _, _, _, row, task, due_text, holds in mine:
        deal = by_id.get(row[1]) or {"id": row[1]}
        kind = "держит этап" if holds else "параллельно, этап не держит"
        lines.append(f"- {deal.get('name') or 'сделка'}: {card_title(step_of(row) or {'card': row[5], 'task': task.get('title') or ''})} · {kind}"
                     + (f" · {due_text}" if due_text else ""))
        lines += task_facts(deal, row, holds)
    if not roles:
        for task in crm.open_tasks():
            due = f" · срок {task['dueAt'][:10]}" if task.get("dueAt") else ""
            lines.append(f"- {task.get('title') or ''}{due}")
    else:
        lines.append("\nЧто сейчас открыто по сделкам (все роли):")
        for deal in deals:
            lines += deal_facts(deal)
    lines.append("\nЕсли в списке задач пользователя что-то есть — у него есть дела, даже если «Сейчас шаг» в сделке у другого человека.")
    return "\n".join(lines)


@app.get("/", include_in_schema=False)
def tracker_page() -> FileResponse:
    """ТРЕКЕР ДЛЯ АДМИНА (решение Юсупа 18.12): доска по 7 фазам, на ком сделка, что дальше, история.
    Дальше страница развивается под администратора; сотрудники работают в /app."""
    return FileResponse(Path(__file__).with_name("static") / "tracker.html")


configure_reports(app, engine, crm, own_task, service_desk)


@app.get("/api/tracker")
def tracker_api(request: Request) -> dict:
    if request.state.agents is not None:
        raise HTTPException(403)
    return tracker(crm, engine)


@app.get("/tasks", include_in_schema=False)
def tasks_page() -> FileResponse:
    """Вкладка «Задачи»: все открытые задачи и на ком они сейчас."""
    return FileResponse(Path(__file__).with_name("static") / "tasks.html")


@app.get("/api/tasks")
def tasks_api() -> dict:
    return all_tasks(crm, engine)


@app.get("/inbox", include_in_schema=False)
def inbox_page() -> FileResponse:
    """Вкладка «Уведомления» роли: на неё ведёт ссылка из чата агента."""
    return FileResponse(Path(__file__).with_name("static") / "inbox.html")


@app.get("/api/inbox")
def inbox_api(request: Request, agent: str = "manager") -> dict:
    check_agent(request, agent)
    data = inbox(crm, engine, agent)
    data['extra_notices'] = extra_notices(request.state.user)
    data['advance_notices'] = advance_store.notices(request.state.user, agent)
    return data


@app.get("/app", include_in_schema=False)
def chat_page(request: Request):
    """The common application entry opens the permitted flow selected in the role dropdown."""
    login = request.state.user
    key = request.query_params.get('agent') or request.cookies.get(ROLE_COOKIE) or navigation.default(login)
    user = auth.users[login]
    if is_service(key):
        navigation.service_view(login, key)
        response = RedirectResponse('/service?agent='+quote(key, safe=''), status_code=303)
    else:
        allowed = user.get('agents', [])
        if allowed is not None and key not in allowed:
            if request.query_params.get('agent'):
                raise HTTPException(403, 'Эта роль вам недоступна')
            key = navigation.default(login)
            if is_service(key):
                response = RedirectResponse('/app?agent='+quote(key, safe=''), status_code=303)
                response.delete_cookie(ROLE_COOKIE)
                return response
        response = FileResponse(Path(__file__).with_name('static') / 'chat.html')
    response.set_cookie(ROLE_COOKIE, key, httponly=True, samesite='lax', secure=_secure(request), path='/')
    return response



@app.get("/form-validation.js", include_in_schema=False)
def form_validation_js() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "form-validation.js", media_type="text/javascript")


@app.get("/file-viewer.js", include_in_schema=False)
def file_viewer_js() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "file-viewer.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/bot.js", include_in_schema=False)
def bot_js() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "bot.js", media_type="text/javascript")


@app.get("/logistics.js", include_in_schema=False)
def logistics_js() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "logistics.js", media_type="text/javascript")


@app.get("/app.css", include_in_schema=False)
def app_css() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "app.css", media_type="text/css")


@app.get('/sales-intake.js', include_in_schema=False)
@app.get('/mobile-shell.js', include_in_schema=False)
@app.get('/mobile-shell.css', include_in_schema=False)
def mobile_shell_asset(request: Request) -> FileResponse:
    """Static mobile presentation only; permissions and workflow APIs are unchanged."""
    name = request.url.path.rsplit('/', 1)[-1]
    return FileResponse(Path(__file__).with_name('static') / name,
                        media_type='text/javascript' if name.endswith('.js') else 'text/css',
                        headers={'Cache-Control': 'no-store'})


@app.get("/api/me")
def me_api(agent: str, request: Request) -> dict:
    """Экраны приложения: мои дела с вариантами ответа, мои проекты, на ком шаг, журнал сделки."""
    check_agent(request, agent)
    data=appdata.me(views,agent)
    with lock:
        data['errands']=assistant.inbox(agent,request.state.user)
    person=auth.users[request.state.user]
    if person.get('account_id') and request.state.agents is not None:data['people']=[person['name']]
    data['alerts']=[a for a in service_desk.business.alerts() if request.state.agents is None or
                    a.get('owner','').casefold() in {request.state.user.casefold(),person['name'].casefold()}]
    return {**data, 'can_open_today': request.state.agents is None}


@app.get("/api/agents")
def agents_api(request: Request) -> list[dict]:
    return navigation.catalog(request.state.user)


@app.get("/api/history")
def history_api(request: Request, agent: str, conversation_id: str = "", scope: str = "") -> dict:
    check_agent(request, agent)
    login = request.state.user
    if conversation_id == "new" and not scope:
        assistant.clear(agent, login)  # «Новый разговор» — и ответы бота начинаются заново
    own = assistant.history(agent, login, scope)
    try:
        data = webchat.history(agent, conversation_id, scope)
    except KeyError as exc:
        # У роли нет ассистента в Dify: ответы бота по правилам всё равно показываем.
        if agent not in PROCESS["agents"]:
            raise HTTPException(404, str(exc)) from exc
        data = {"opening": "", "conversation_id": "", "messages": []}
    except httpx.HTTPError as exc:
        if not own:
            raise HTTPException(502, f"Dify недоступен: {exc}") from exc
        data = {"opening": "", "conversation_id": "", "messages": []}
    return {**data, "messages": sorted([*data["messages"], *own], key=lambda m: m.get("at") or 0)}


def local_answer(agent: str, query: str) -> Iterator[str]:
    """Кнопка карточки или причина после неё — отвечает мост сам, без Dify: так кнопки работают у любой роли,
    даже если ассистента в Dify у неё нет, и не тратят запрос к модели."""
    with lock:
        text = chat(agent, query)
    yield webchat.sse({"event": "message", "answer": text})
    yield webchat.sse({"event": "message_end"})


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def widget_response(widget: dict) -> StreamingResponse:
    def once() -> Iterator[str]:
        yield webchat.sse({"event": "widget", "widget": widget})
        yield webchat.sse({"event": "message_end"})
    return StreamingResponse(once(), media_type="text/event-stream", headers=SSE_HEADERS)


async def rule_answer(agent: str, login: str, query: str, scope: str, only: set | None = None) -> dict | None:
    """Ответ ассистента по правилам. Сломался — вопрос уходит дальше, как будто правило не подошло."""
    def run() -> dict | None:
        with lock:
            return assistant.answer(agent, login, query, scope, only=only)
    try:
        return await run_in_threadpool(run)
    except Exception:
        log.exception("bot rules %s: %r", agent, query[:200])
        return None


def with_model_mark(stream: Iterator[str]) -> Iterator[str]:
    yield webchat.sse({"event": "model"})
    yield from stream


@app.post("/api/crm-agent/query")
async def crm_agent_query(request: Request):
    """Only informational rules. Never dispatch card fills, commands or errands."""
    body = await request.json()
    agent = str(body.get("agent", ""))
    check_agent(request, agent)
    query = str(body.get("query", "")).strip()[:2000]
    scope = str(body.get("deal_id") or "")[:8]
    info = {"status", "where", "team", "turn", "mine", "week", "docs", "doc_find",
            "summary", "projects", "news", "journal", "order", "hot", "overview",
            "manager_orders", "managers", "factory_orders", "factories", "stage_orders",
            "deferred", "cancelled", "money", "analytics", "people_load", "upcoming", "closed"}
    login = request.state.user
    if widget := await rule_answer(agent, login, query, scope, only=info):
        return widget
    # Правила не подошли — отвечает та же модель, что и в телефоне. Команды моста сюда не пропускаем.
    if not query or query.startswith(COMMANDS) or not webchat.available(agent):
        return {"blocks": []}
    access = auth.context_token(login, agent) if request.state.agents is not None and auth.users[login].get('account_id') else ''
    answer = await run_in_threadpool(webchat.answer_text, webchat.stream(agent, query, "", scope, access=access))
    return {"blocks": [{"t": "text", "text": answer}] if answer else []}


@app.post("/api/chat")
async def chat_api(request: Request) -> StreamingResponse:
    body = await request.json()
    agent, query = body.get("agent", ""), (body.get("query") or "").strip()
    check_agent(request, agent)
    login, scope = request.state.user, body.get("scope") or ""
    free = agent in PROCESS["agents"] and query and not engine.store.pending(agent) and (
        query == CMD_PROJECTS or not query.startswith(COMMANDS))
    # Поручения («поставь задачу до пятницы») проверяем раньше разбора полей карточки: иначе дату заберёт карточка.
    if free and (widget := await rule_answer(agent, login, query, scope, ERRANDS | {"projects"})):
        return widget_response(widget)
    if agent in PROCESS["agents"] and (query.startswith(COMMANDS) or engine.store.pending(agent)):
        return StreamingResponse(local_answer(agent, query), media_type="text/event-stream", headers=SSE_HEADERS)
    if agent in PROCESS["agents"] and query:
        # «Двери технические, аванс не нужен, 20 дней» — поля открытой карточки: мост записывает их сам.
        def fill() -> str | None:
            with lock:
                return views.fill(agent, query)
        try:
            filled = await run_in_threadpool(fill)
        except Exception as exc:  # разбор — помощь: не вышло — вопрос уходит ассистенту как раньше
            log.warning("chat fill %s: %s", agent, exc)
            filled = None
        if filled:
            def once() -> Iterator[str]:
                yield webchat.sse({"event": "message", "answer": filled})
                yield webchat.sse({"event": "message_end"})
            return StreamingResponse(once(), media_type="text/event-stream", headers=SSE_HEADERS)
        # Всё, что узнаётся по правилам: статусы, документы, заказы CRM — без модели.
        if widget := await rule_answer(agent, login, query, scope):
            return widget_response(widget)
        # «Скачать счёт по сделке» и другие просьбы о файле, которые правила не узнали.
        def documents() -> str | None:
            with lock:
                return chat_docs.answer(query, scope, [d for d in crm.list("opportunities") if can_see_deal(engine,d['id'])],
                                        engine.store.docs, PUBLIC_URL)
        try:
            listed = await run_in_threadpool(documents)
        except Exception as exc:
            log.warning("chat docs %s: %s", agent, exc)
            listed = None
        if listed:
            def links() -> Iterator[str]:
                yield webchat.sse({"event": "message", "answer": listed})
                yield webchat.sse({"event": "message_end"})
            return StreamingResponse(links(), media_type="text/event-stream", headers=SSE_HEADERS)
        if not webchat.available(agent):
            widget = assistant.unknown()
            assistant.remember(agent, login, scope, query, widget)
            return widget_response(widget)
    return StreamingResponse(
        with_model_mark(webchat.stream(agent, query, body.get("conversation_id") or "", scope,
                        access=auth.context_token(login,agent) if request.state.agents is not None and auth.users[login].get('account_id') else '')),
        media_type="text/event-stream", headers=SSE_HEADERS,
    )


@app.post("/api/bot/reply")
async def bot_reply(request: Request) -> dict:
    body = await request.json()
    check_agent(request, body.get("agent", ""))

    def run() -> dict:
        with lock:
            return assistant.reply_errand(body.get("agent", ""), int(body.get("id") or 0), str(body.get("text") or "")[:2000])
    try:
        return await run_in_threadpool(run)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/bot/task")
async def bot_task(request: Request) -> dict:
    """Карточка «Создаю задачу»: сохранить поручение себе и/или нескольким людям, с вложением."""
    body = await request.json()
    check_agent(request, body.get("agent", ""))
    saved = None
    upload = body.get("file")
    if isinstance(upload, dict) and upload.get("data"):
        data = base64.b64decode(upload["data"])
        if len(data) > MAX_FILE:
            raise HTTPException(413, "Файл больше 25 МБ.")
        name = re.sub(r"[^\w.\- ()]", "_", Path(str(upload.get("name") or "file")).name)[:120] or "file"
        folder = FILES_DIR / "errands"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{uuid.uuid4().hex}_{name}"
        path.write_bytes(data)
        saved = (name, str(path))

    def run() -> dict:
        with lock:
            return assistant.create_tasks(body.get("agent", ""), request.state.user,
                                          str(body.get("text") or ""), str(body.get("due") or ""),
                                          body.get("roles") or [], str(body.get("deal_id") or ""), saved)
    try:
        return await run_in_threadpool(run)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/bot/file/{errand_id}")
async def bot_file(request: Request, errand_id: int, agent: str = ""):
    check_agent(request, agent)
    try:
        path, name = assistant.errand_file(agent, request.state.user, errand_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(path, filename=name)


@app.post("/api/bot/letter")
async def bot_letter(request: Request) -> dict:
    """Письмо уходит только по кнопке «Отправить» под черновиком."""
    body = await request.json()
    check_agent(request, body.get("agent", ""))

    def run() -> dict:
        with lock:
            return assistant.send_letter(request.state.user, int(body.get("id") or 0), str(body.get("email") or "")[:320],
                                         str(body.get("body") or "")[:8000])
    try:
        return await run_in_threadpool(run)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc



import p7
p7.configure(app,engine,FILES_DIR,own_task)
from installations import configure_installations, access as installation_access
if installation_switch.ENABLED:
    configure_installations(app, crm, engine, FILES_DIR, service_desk)
from open_today import configure_open_today
configure_open_today(app, engine, lock)
from voice import configure_voice
configure_voice(app, webchat.audio_to_text, PROCESS['agents'])
MAX_FILE = 25 * 1024 * 1024


@app.post('/api/task-draft')
async def task_draft_api(request: Request) -> dict:
    body = await request.json()
    task_id, agent = str(body.get('task_id') or ''), str(body.get('agent') or '')
    row = own_task(request, task_id, agent)
    fields = body.get('fields')
    revision = body.get('revision')
    step = step_of(row) or {}
    allowed = {f['key'] for f in step.get('fields') or []}
    if not isinstance(fields, dict) or set(fields) - allowed or any(
            not isinstance(value, str) or len(value) > 6000 for value in fields.values()) or (
            not isinstance(revision, int) or not 0 < revision < 10**16):
        raise HTTPException(400, 'Некорректные поля черновика.')
    if step.get("id") == "П1/1" and "gisLink" in fields:
        link = next(f for f in step["fields"] if f["key"] == "gisLink")
        if not re.fullmatch(link["pattern"], fields["gisLink"]):
            raise HTTPException(422, link["pattern_hint"])
    with lock:
        if task_id not in engine.store.open_task_ids():
            raise HTTPException(409, 'Задача уже закрыта.')
        current = engine.store.draft(task_id)
        if revision > current.get('__revision', 0):
            engine.store.set_draft(task_id, {**current, **fields, '__revision': revision})
    return {'ok': True}


@app.post("/api/answer")
async def answer_api(request: Request) -> dict:
    """Ответ из карточки задачи: кнопка, отметки, поля, файлы (base64). Следующая задача создаётся сразу."""
    body = await request.json()
    task_id, agent = body.get("task_id") or "", body.get("agent") or ""
    row = own_task(request, task_id, agent)
    files = []
    if len(body.get("files") or []) > 20:
        raise HTTPException(400, "Выберите не больше 20 файлов.")
    for f in body.get("files") or []:
        data = base64.b64decode(f.get("data") or "")
        if len(data) > MAX_FILE:
            raise HTTPException(413, f"Файл «{f.get('name')}» больше 25 МБ.")
        files.append((f.get("name") or "file", data, f.get("kind") or ""))  # kind: какой документ из карточки

    try:
        files[:] = one_document_per_photos(row, files)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    def run() -> dict:
        step = step_of(row) or {}
        opts = options_of(step)
        idx = int(body.get("opt") or 0)
        signed_step = step.get('id') in ('П7/5', 'П7/6') and 0 <= idx < len(opts) and opts[idx].get('save')
        manual_signature = bool(signed_step and body.get('signatures_reviewed') is True)
        signature_reviewed.set(manual_signature)
        advisory_ok.set(bool(body.get("confirm_checks")))
        who = f"{auth.users[request.state.user]['name']} ({request.state.user})"

        def advise(fn, *args):
            """Проверка документа рекомендательная: без подтверждения — вопрос человеку, с ним — идём дальше и пишем в журнал,
            где проверка не справилась (копим документы и смотрим, где ИИ ошибается)."""
            try:
                return fn(*args)
            except Advisory:
                raise
            except ValueError as exc:
                if not advisory_ok.get():
                    raise Advisory(str(exc)) from exc
                engine.store.log(row[1], "doc_check_skipped", f"{who}: проверка не пройдена, продолжил сам. {exc}"[:900])

        advise(confirm_summary, row, files)
        advise(verify_files, row, int(body.get("opt") or 0), files)  # до замка: проверка читает файл через Dify
        advise(verify_seal, row, int(body.get("opt") or 0), files, body.get("checks") or [])
        if 0 <= idx < len(opts):
            # Медленное распознавание до замка; engine.answer повторно сверяет факты с актуальной сделкой.
            advise(reviewer.validate, step, opts[idx], {**card_deal(row), **(body.get("fields") or {})},
                   files, body.get("checks") or [], task_id)
            if step.get('sales_workspace'):
                for name, data, kind in files:
                    if kind not in ('sales_render', 'sales_design'):
                        reviewer.read(name, data)  # Preload OCR; sales validates after acquiring the workflow lock.
            if signed_step and not manual_signature:
                # Start both checks together, then wait outside the shared workflow lock.
                # Otherwise the first click always fails while the first document is still being checked.
                expected_kinds = ('sales_our_signed',) if step.get('id') == 'П7/5' else ('contract', 'spec')
                signed = [(name, data) for name, data, kind in files if kind in expected_kinds]
                if signed and not checker.seal_client:
                    raise SignatureReview('Проверка подписей не подключена.')
                digests = [checker.start_seal(name, data, True)['sha'] for name, data in signed]
                deadline = time.monotonic() + 50
                for digest in digests:
                    state = checker.wait_seal(digest, deadline - time.monotonic())
                    if state.get('status') == 'failed':
                        raise SignatureReview('Не удалось проверить подписи в документе.')
                    if state.get('status') != 'done':
                        raise SignatureReview('Проверка подписей ещё идёт. Дождитесь результата или проверьте подписи лично.')
        with lock:
            if engine.requests.uses_form(task_id):
                raise ValueError(USE_FORM)
            if 0 <= idx < len(opts) and opts[idx].get("pto_approve"):
                from crm_ui import check_review
                check_review(engine.store,task_id)
            if 0 <= idx < len(opts) and opts[idx].get("sign"):
                from crm_signature import save_verified
                if request.headers.get('x-entryx')=='crm' or os.getenv('CRM_SIGNATURE_TRUST'):
                    if task_id not in engine.store.open_task_ids():
                        raise ValueError('Задача уже закрыта')
                    save_verified(engine,row,step,body,FILES_DIR,PUBLIC_URL,request.state.user)
            prefill_from_checks(row[1], files)  # что бот нашёл в файлах при выборе — в пустые поля сделки
            res = engine.answer(task_id, int(body.get("opt") or 0), body.get("checks") or [], body.get("fields") or {},
                                files, body.get("reason"), FILES_DIR, PUBLIC_URL)
            if manual_signature:
                engine.store.log(row[1], 'signatures_reviewed', f'{who}: Подписи проверил лично ({step["id"]}).')
            engine.store.log(row[1],'actor',f"{auth.users[request.state.user]['name']} ({request.state.user}): {res['option']['label']}")
            if not res.get("kept"):  # «keep»: задача остаётся у человека, дальше ничего не открываем
                engine.on_task_done(task_id)
            return res

    try:
        res = await run_in_threadpool(run)
    except Pending as exc:  # ответ принят, задачу закроет бот (ПТО готовит файл)
        return {"ok": True, "pending": True, "reply": str(exc), "files": [], "fields": {}}
    except SignatureReview as exc:
        return JSONResponse({'detail': str(exc), 'signature_review': True}, status_code=409)
    except Advisory as exc:
        return JSONResponse({"detail": three_parts(str(exc)), "advisory": True}, status_code=409)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.exception('answer failed for task %s', task_id)
        raise HTTPException(503, 'Не удалось завершить отправку документов. Обновите экран и проверьте статус задачи перед повторной попыткой.') from exc
    return {"ok": True, "label": res["option"]["label"], "reply": res["reply"], "files": res["files"],
            "fields": res["fields"]}


@app.post("/api/truck")
async def truck_api(request: Request) -> dict:
    """Состав фуры с карточки: положить заказ, убрать, поменять порядок выгрузки, добавить или убрать фуру."""
    body = await request.json()
    task_id, agent = body.get("task_id") or "", body.get("agent") or ""
    row = own_task(request, task_id, agent)

    def run() -> None:
        with lock:
            step = step_of(row) or {}
            trucks = engine.trucks
            if not step.get("truck") or task_id not in engine.store.open_task_ids() or not trucks.card(step):
                raise ValueError("Состав фуры меняют на открытой карточке фуры.")
            truck, deal, action = step["truck"], str(body.get("deal") or ""), body.get("action")
            if action == "up":
                trucks.move_up(truck, deal)
                return
            if step.get("id") != "3/6":
                raise ValueError("Состав меняют на карточке «Заполнить фуру».")
            if action == "put":
                trucks.put(truck, deal, body.get("doors"))
            elif action == "out":
                trucks.take_out(truck, deal)
            elif action == "capacity":
                trucks.set_capacity(truck, body.get("doors"))
            elif action == "add":
                trucks.add_truck(truck)
            elif action == "drop":
                trucks.drop_truck(truck)
            else:
                raise ValueError("Неизвестное действие.")

    try:
        await run_in_threadpool(run)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


def request_task(request: Request, task_id: str, agent: str) -> tuple:
    row = own_task(request, task_id, agent)
    if (step_of(row) or {}).get("id") != "3/1":
        raise HTTPException(400, "Заявку собирают из задачи «Отправить заявку на логистику».")
    return row


async def locked(work) -> dict:
    def run() -> dict:
        with lock:
            return work()

    try:
        return await run_in_threadpool(run)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/logistics-request")
async def logistics_request_form(request: Request, task_id: str, agent: str) -> dict:
    """Новая заявка на машину: текущий заказ, заводы и заказы, которые ждут логистику."""
    request_task(request, task_id, agent)
    return await locked(lambda: engine.requests.form(task_id))


@app.post("/api/logistics-request/{action}")
async def logistics_request_api(action: str, request: Request) -> dict:
    """check — итог, порядок разгрузки и что мешает отправить; send — «Отправить Руслану»;
    ask-gis — попросить менеджера сделки добавить ссылку 2ГИС."""
    if action not in ("check", "send", "ask-gis"):
        raise HTTPException(404, "Неизвестное действие.")
    body = await request.json()
    task_id, agent = body.get("task_id") or "", body.get("agent") or ""
    request_task(request, task_id, agent)
    if action == "ask-gis":
        return await locked(lambda: engine.requests.ask_gis(task_id, str(body.get("deal") or "")))
    draft = body.get("draft")
    if not isinstance(draft, dict):
        raise HTTPException(400, "Нет данных заявки.")
    if action == "check":
        return await locked(lambda: engine.requests.check(task_id, draft))
    return await locked(lambda: engine.requests.send(task_id, draft, agent, FILES_DIR, PUBLIC_URL))


def one_document_per_photos(row: tuple, files: list[tuple]) -> list[tuple]:
    """Несколько фото документа продажи, выбранные за раз, — один PDF в порядке выбора. Рендеры не склеиваем."""
    if not str(row[2]).startswith("SALES_"):
        return files
    groups: dict[str, list] = {}
    for name, data, kind in files:
        groups.setdefault(kind, []).append((name, data))
    out = []
    for kind, group in groups.items():
        if kind not in ("sales_render", "sales_design") and doc_formats.all_images(group):
            group = [doc_formats.merge_images(group)]
        out += [(name, data, kind) for name, data in group]
    return out


def three_parts(message: str) -> str:
    """Замечание проверки: что не так, на что это влияет, что посоветовать."""
    if "Совет:" in message:
        return message
    return (f"{message.rstrip('.')}. Данные из файла могут быть неполными или неверными. "
            "Совет: сверьте файл и поля сами или загрузите другой файл.")


def confirm_summary(row: tuple, files: list[tuple]) -> None:
    """Фото и скан ТЗ: сводку распознавания человек подтверждает или продолжает без проверки."""
    if (step_of(row) or {}).get("id") != "П2/1":
        return
    from sales_intake import preview
    for name, data, kind in files:
        if kind not in ("", "sales_tz"):
            continue
        result = preview(name, data, convert=False, vision=getattr(reviewer, "vision", None))
        if result.get("needsConfirm"):
            raise ValueError(f"Распознано со снимка или скана: {result['summary']}. "
                             "Ошибка распознавания попадёт в просчёт. Совет: сверьте сводку с документом.")


def card_deal(row: tuple) -> dict:
    """Сделка такой, какой её видит человек в карточке: у шага фуры — машина, водитель и счета всех заказов.
    Проверки файлов и галочек сверяются с ней, иначе пункты карточки не совпадают с проверяемыми."""
    return engine.trucks.view(crm.get("opportunities", row[1]) or {}, step_of(row) or {})


# Здесь не тот файл закрывает шаг и двигает деньги: проверяем не только при выборе, но и при ответе.
VERIFIED = ("factory_payment", "customer_advance_payment", "customer_invoice", "customer_payment", *doc_check.OWN, *doc_check.SIGNS)


def verify_files(row: tuple, idx: int, files: list[tuple]) -> None:
    opts = options_of(step_of(row))
    kinds = upload_kinds(opts[idx]) if 0 <= idx < len(opts) else []
    deal = None
    for name, data, kind in files:
        kind = kind or (kinds[0] if len(kinds) == 1 else "")
        if kind not in VERIFIED:
            continue
        deal = deal or card_deal(row)
        try:
            out = checker.run(name, data, kind, deal)
        except Exception as exc:  # проверка не ответила — не запираем задачу
            log.warning("verify %s: %s", kind, exc)
            continue
        if not out["ok"]:
            raise ValueError(out["message"])


def verify_seal(row: tuple, idx: int, files: list[tuple], checks: list[str]) -> None:
    """Кнопка с `seal_check`: файл без видимых подписей не принимаем, пока человек сам не отметил пункты."""
    step = step_of(row)
    opts = options_of(step)
    if not files or not 0 <= idx < len(opts) or not opts[idx].get("seal_check"):
        return
    left = [c for c in checks_of(step, card_deal(row)) if c not in checks]
    for _, data, _ in files:
        if problem := doc_check.seal_refusal(checker.seal(doc_check.sha(data)), left, opts[idx].get("seal_strict", False)):
            raise ValueError(problem)


def prefill_from_checks(deal_id: str, files: list[tuple]) -> None:
    """Поля сделки, которые бот нашёл в файлах при проверке (адрес, ТОО, дверей, сумма счёта), — только в пустые.
    Поля самой карточки (тип дверей, аванс) приходят из формы: их человек уже подтвердил."""
    deal = crm.get("opportunities", deal_id) or {}
    update = {}
    for name, data, kind in files:
        hit = checker.cached(data)
        if not hit:
            continue
        res = doc_check.check(hit["text"], hit["summary"], doc_check.EXPECT.get(kind), kind)
        for key, value in res.get("prefill", {}).items():
            if key in PROCESS["fields"] and not deal.get(key) and key not in update:
                update[key] = value
    if update:
        crm.update("opportunities", deal_id, update)


def doors_vs_deal(deal_id: str, out: dict) -> str:
    """Тип дверей в выбранном файле против того, что уже есть в сделке: договор ↔ спецификация.
    Оба файла в одной карточке сверяет сама карточка; здесь — с документами, загруженными раньше.
    С отметкой «Двери» в сделке не сверяем: у пустой галочки в CRM значение false, это не «квартирные»."""
    mine = out.get("doors")
    if not mine or out.get("found") not in ("contract", "spec"):
        return ""
    other_kinds = ("spec_final", "spec") if out["found"] == "contract" else ("contract",)
    for kind in other_kinds:
        docs = engine.store.docs(deal_id, kind)
        path = next((FILES_DIR / deal_id).glob(f"{docs[-1]['id']}_*"), None) if docs else None
        hit = checker.cached(path.read_bytes()) if path else None
        if hit and (theirs := doc_check.door_kind(hit["text"])):
            contract, spec = (mine, theirs) if out["found"] == "contract" else (theirs, mine)
            return doc_check.doors_conflict(contract, spec)
    return ""


@app.post("/api/check")
async def check_api(request: Request) -> dict:
    """Файл выбран в слоте карточки: что это за документ, подходит ли он и что из него подставить в поля."""
    body = await request.json()
    task_id, agent = body.get("task_id") or "", body.get("agent") or ""
    row = own_task(request, task_id, agent)
    def supplied():
        items = body.get("files") or [{"name": body.get("name"), "data": body.get("data")}]
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise HTTPException(400, "Выберите от 1 до 20 файлов.")
        files = []
        for item in items:
            try:
                raw = base64.b64decode(item.get("data") or "", validate=True)
            except (ValueError, AttributeError) as exc:
                raise HTTPException(400, "Файл передан с ошибкой.") from exc
            if len(raw) > MAX_FILE:
                raise HTTPException(413, "Файл больше 25 МБ.")
            files.append((item.get("name") or "file", raw))
        return files
    files = supplied()
    if body.get("kind") == "sales_tz" and (step_of(row) or {}).get("id") == "П2/1":
        from sales_book import book_of
        from sales_intake import preview

        def one_photo_set(items):
            return [doc_formats.merge_images(items)] if doc_formats.all_images(items) else items

        def review_tz():
            deal = card_deal(row)
            summaries, ok = [], True
            for name, data in one_photo_set(files):
                result = preview(name, data, convert=False, vision=getattr(reviewer, "vision", None))
                facts = result["fields"]
                if problem := result.get("warning") or result.get("question"):
                    summaries.append(problem)
                    ok = False
                else:
                    book_of(engine).verify("sales_tz", name, data, deal)
                if result.get("summary"):
                    summaries.append(result["summary"])
                if facts.get("doorsCount") and deal.get("doorsCount") and int(facts["doorsCount"]) != float(deal["doorsCount"]):
                    summaries.append(f"В сделке {deal['doorsCount']} шт, в ТЗ {facts['doorsCount']} шт. Какое верное?")
            return {"ok": ok, "message": " ".join(summaries)}
        try:
            return await run_in_threadpool(review_tz)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
    if body.get("kind") in delivery_docs.SLOTS:
        deal = await run_in_threadpool(card_deal, row)
        def review():
            reads = [reviewer.read(name, data) for name, data in files]
            read = reviewer.bundle(reads) if body["kind"] in delivery_docs.BUNDLED else reads[0]
            return reviewer.file_review(body["kind"], read, deal)
        result = await run_in_threadpool(review)
        metrics.checked(engine.store, row, body["kind"], result)
        return result
    try:
        data = base64.b64decode(body.get("data") or "", validate=True)
    except ValueError as exc:
        raise HTTPException(400, "Файл передан с ошибкой.") from exc
    if len(data) > MAX_FILE:
        raise HTTPException(413, f"Файл «{body.get('name')}» больше 25 МБ.")
    try:
        deal = await run_in_threadpool(card_deal, row)
        out = await run_in_threadpool(checker.run, body.get("name") or "file", data, body.get("kind") or "", deal)
        if body.get('kind') == 'sales_our_signed' and checker.seal_client and out.get('ok'):
            out['seal'] = checker.start_seal(body.get('name') or 'file', data, True)
        if body.get('kind') == 'sales_offer':
            from doc_table import meta
            read = checker.cached(data) or {}
            issued = meta(read.get('text') or '').get('date')
            if issued:
                try:
                    out.setdefault('prefill', {})['salesOfferDate'] = datetime.strptime(issued, '%d.%m.%Y').date().isoformat()
                except ValueError:
                    pass
        if (warn := doors_vs_deal(row[1], out)):
            out["ask"] = [*out.get("ask", []), warn]
        if body.get("kind") == "mont_invoice" and out["ok"]:
            note, same = doc_check.mont_invoice_note((checker.cached(data) or {}).get("text") or "",
                                                     await run_in_threadpool(doc_text, row[1], "mont_contract"))
            if note and same:
                out["message"] = note
            elif note:
                out["ask"] = [*out.get("ask", []), note]
        metrics.checked(engine.store, row, body.get("kind"), out)
        return out
    except Exception as exc:  # проверка — помощь, а не замок: не вышло — файл всё равно можно отправить
        log.warning("doc check %s: %s", body.get("name"), exc)
        return {"ok": True, "found": None, "facts": [], "prefill": {}, "ask": [],
                "message": "Не успел проверить файл: проверьте его сами."}


@app.post("/api/document-review")
async def document_review_api(request: Request) -> dict:
    body = await request.json()
    agent, task_id = body.get("agent") or "", body.get("task_id") or ""
    row = own_task(request, task_id, agent)
    if (step_of(row) or {}).get("document_review") != "invoice_spec":
        raise HTTPException(400, "На этом шаге сверка документов не предусмотрена.")
    try:
        result = await run_in_threadpool(reviewer.review_task, task_id, row[1])
        metrics.record(engine.store, row[1], "comparison", task_id, positions=result.get("positions", []),
                       problems=result.get("problems", []), unknown=result.get("unknown", []))
        return result
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/carrier-draft")
def carrier_draft_api(request: Request, agent: str, task_id: str) -> Response:
    """Типовой черновик договора перевозки по данным сделки и реквизитам из файла Руслана (шаг 4/1)."""
    row = own_task(request, task_id, agent)
    deal = crm.get("opportunities", row[1]) or {}
    whole = engine.trucks.view(deal, step_of(row) or {})
    shown = {**whole, **engine.suggested(step_of(row) or {}, whole)}
    return Response(carrier.contract(lambda text: fill(text, shown) or ""),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": "attachment; filename=\"carrier-contract-draft.docx\""})


@app.get("/api/seal")
def seal_api(request: Request, agent: str, task_id: str, sha: str) -> dict:
    """Карточка ждёт проверку подписи и печати договора (модель отвечает десятки секунд)."""
    row = own_task(request, task_id, agent)
    return checker.seal(sha)


@app.post("/api/docs")
async def docs_api(request: Request) -> dict:
    """Файл из чата сделки или из карточки старого вида: сохраняется в сделке, задача не закрывается."""
    body = await request.json()
    agent, deal_id, task_id = body.get("agent") or "", body.get("deal_id") or "", body.get("task_id") or ""
    check_agent(request, agent)
    roles = PROCESS["agents"].get(agent, {}).get("roles", [])
    row = own_task(request, task_id, agent) if task_id else None
    if row and row[1] != deal_id:
        raise HTTPException(404, "Не нашёл эту задачу среди ваших.")
    if not can_see_deal(engine, deal_id):
        raise HTTPException(404, "Эта сделка не ваша: в ней нет ваших задач.")
    mine = engine.store.db.execute(
        f"select role from task where deal_id=? and role in ({','.join('?' * len(roles)) or 'null'})", (deal_id, *roles)
    ).fetchone()
    if not mine:
        raise HTTPException(404, "Эта сделка не ваша: в ней нет ваших задач.")
    files = []
    for f in body.get("files") or []:
        data = base64.b64decode(f.get("data") or "")
        if len(data) > MAX_FILE:
            raise HTTPException(413, f"Файл «{f.get('name')}» больше 25 МБ.")
        files.append((f.get("name") or "file", data))
    if not files:
        raise HTTPException(400, "Нет файла.")
    role = row[4] if row else mine[0]
    saved = await run_in_threadpool(engine.save_files, deal_id, task_id, "other", files, role, FILES_DIR, PUBLIC_URL)
    return {"ok": True, "files": saved}


@app.post("/api/pto")
async def pto_api(request: Request) -> dict:
    """Кнопка «…в ПТО» в карточке: отправить файлы сделки в сервис. Результат заберёт опрос."""
    body = await request.json()
    task_id, agent = body.get("task_id") or "", body.get("agent") or ""
    row = own_task(request, task_id, agent)
    if body.get("mode") == "manual":
        try:
            await run_in_threadpool(pto.manual_compare, row)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}
    files = []
    for f in body.get("files") or []:
        try:
            data = base64.b64decode(f.get("data") or "", validate=True)
        except ValueError as exc:
            raise HTTPException(400, f"Файл «{f.get('name')}» передан с ошибкой.") from exc
        if len(data) > MAX_FILE:
            raise HTTPException(413, f"Файл «{f.get('name')}» больше 25 МБ.")
        files.append((f.get("name") or "file", data))
    try:
        await run_in_threadpool(pto.start, task_id, files)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


def office_preview(name: str, data: bytes, mode: str):
    if mode == 'word':
        from io import BytesIO
        import doc_formats
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        if doc_formats.ext_of(name) not in doc_formats.TEXTS:
            raise HTTPException(415, "Предпросмотр доступен для документов Word")
        try:
            doc_formats.inspect(name, data)
            _, converted = doc_formats.readable_copy(name, data)
            document = Document(BytesIO(converted))
            blocks = []
            limited = len(document.element.body) > 201
            for child in list(document.element.body)[:200]:
                if isinstance(child, CT_P):
                    paragraph = Paragraph(child, document).text
                    limited |= len(paragraph) > 4000
                    blocks.append({"text": paragraph[:4000]})
                elif isinstance(child, CT_Tbl):
                    table = Table(child, document)
                    limited |= len(table.rows) > 100 or len(table.columns) > 24
                    blocks.append({"rows": [[cell.text[:500] for cell in row.cells[:24]]
                                            for row in table.rows[:100]]})
        except Exception as exc:
            raise HTTPException(422, "Документ Word не открылся") from exc
        return JSONResponse({"blocks": blocks, "limited": limited}, headers={"Cache-Control": "private, no-store"})
    from io import BytesIO
    from openpyxl import load_workbook
    import doc_formats

    if doc_formats.ext_of(name) not in ('xlsx', 'xls', 'xlsm', 'ods', 'csv'):
        raise HTTPException(415, "Предпросмотр доступен для таблиц")
    try:
        doc_formats.inspect(name, data)
        _, data = doc_formats.readable_copy(name, data)
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheets = []
            limited = len(workbook.worksheets) > 10
            for sheet in workbook.worksheets[:10]:
                rows = [[str(cell)[:500] if cell is not None else "" for cell in row]
                        for row in sheet.iter_rows(max_row=min(sheet.max_row or 151, 151),
                                                   max_col=min(sheet.max_column or 25, 25), values_only=True)]
                limited |= any(any(row[24:]) for row in rows) or any(any(row) for row in rows[150:])
                limited |= (sheet.max_row or 0) > 150 or (sheet.max_column or 0) > 24
                sheets.append({"name": sheet.title, "rows": [row[:24] for row in rows[:150]]})
        finally:
            workbook.close()
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (doc_formats.Unreadable, ValueError)) else "Таблица не открылась"
        raise HTTPException(422, detail) from exc
    return JSONResponse({"sheets": sheets, "limited": limited}, headers={"Cache-Control": "private, no-store"})


@app.post("/api/task-file-preview", include_in_schema=False)
async def task_file_preview(request: Request):
    body = await request.json()
    own_task(request, body.get("task_id") or "", body.get("agent") or "")
    mode = body.get("mode")
    if mode not in ("word", "excel"):
        raise HTTPException(415, "Предпросмотр доступен для Word и Excel")
    encoded = body.get("data")
    if not isinstance(encoded, str) or len(encoded) > ((MAX_FILE + 2) // 3) * 4:
        raise HTTPException(413, "Файл слишком большой для предпросмотра")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise HTTPException(400, "Файл передан с ошибкой") from exc
    if len(data) > MAX_FILE:
        raise HTTPException(413, "Файл слишком большой для предпросмотра")
    return await run_in_threadpool(office_preview, str(body.get("name") or "")[:250], data, mode)


@app.get("/files/{doc_id}", include_in_schema=False)
def file_api(doc_id: str, request: Request, preview: str = ""):
    doc = engine.store.doc(doc_id)
    if doc and not can_see_deal(engine,doc['deal_id']):
        raise HTTPException(404,'Файл не найден')
    path = next((FILES_DIR / doc["deal_id"]).glob(f"{doc_id}_*"), None) if doc else None
    if not path:
        raise HTTPException(404, "Файл не найден")
    if request.state.agents == ['foreman'] and doc['kind'] not in ('layout','gpr','site_act','biot_docs','acceptance_act') and not doc['kind'].startswith('install_'):
        raise HTTPException(404,'Файл не найден')
    if doc['kind'].startswith('install_'):
        if not installation_switch.ENABLED:
            raise HTTPException(404, 'Файл не найден')
        installation_access(request, engine, doc['deal_id'])
    if preview in ('excel', 'word'):
        if path.stat().st_size > MAX_FILE:
            raise HTTPException(413, "Файл слишком большой для предпросмотра")
        return office_preview(doc['name'], path.read_bytes(), preview)
    if doc['kind'].startswith('install_'):
        return FileResponse(path, filename=doc["name"], media_type="application/octet-stream",
                            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
    if doc['kind'] == 'pto_result' and path.suffix.lower() == '.xlsx':
        return FileResponse(path, filename=doc['name'], content_disposition_type='attachment',
                            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                            headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
    return FileResponse(path, filename=doc["name"], content_disposition_type="inline")


@app.get("/status", include_in_schema=False)
def status(request: Request):
    if request.state.agents is not None:
        raise HTTPException(403)
    return RedirectResponse("/#check", status_code=303)


views = ChatViews(crm, engine, kick(sync_once), lambda agent: hot_count(crm, engine, agent))
assistant = Bot(crm, engine, views)
pto = views.pto = Pto(engine, Client.from_env(), FILES_DIR, PUBLIC_URL)
from extra_files import configure_extras
extra_notices = configure_extras(app, engine, auth, FILES_DIR, doc_reader.Vision.from_env())
from discussions import configure_discussions
configure_discussions(app, engine, crm, auth, DB_PATH, FILES_DIR, push_service, PROCESS["roles"])

from crm_ui import configure_crm
configure_crm(app,engine,crm,auth,lock,pto)
reader = doc_reader.Reader(engine.store, doc_reader.Client.from_env(), FILES_DIR, doc_reader.Vision.from_env())
checker = doc_check.Checker(engine.store, doc_reader.Client.from_env(), doc_check.SealClient.from_env(),
                            doc_check.TruckClient.from_env())
engine.sales_checker = checker
reviewer = engine.document_reviewer = delivery_docs.Reviewer(engine.store, FILES_DIR, doc_reader.Vision.from_env(),
                                                           doc_check.DeliveryClient.from_env())
from document_aliases import configure_aliases
configure_aliases(app,engine,reviewer,check_agent)
from unloading import configure_unloading
configure_unloading(app,engine,crm)


def doc_text(deal_id: str, kind: str) -> str:
    """Текст документа этого вида, который бот уже прочитал при загрузке. Подписанная копия — новый файл без
    прочитанного текста, поэтому идём от последней версии к первой."""
    for doc in reversed(engine.store.docs(deal_id, kind)):
        path = next((FILES_DIR / deal_id).glob(f"{doc['id']}_*"), None)
        if path and (hit := checker.cached(path.read_bytes())):
            return hit.get("text") or ""
        if (read := reader.result(doc["id"])) and read.get("status") == "done" and read.get("text"):
            return read["text"]
    return ""


def doc_model(deal_id: str, kind: str) -> dict:
    """Что модель прочитала в последнем разобранном документе этого вида (фото техпаспорта, удостоверения)."""
    for doc in reversed(engine.store.docs(deal_id, kind)):
        path = next((FILES_DIR / deal_id).glob(f"{doc['id']}_*"), None)
        if path and (res := checker.truck(path.read_bytes())):
            return res
    return {}


engine.doc_text, engine.doc_model = doc_text, doc_model
engine.mailer, engine.registry = Mailer.from_env(), Registry.from_env()
CONTRACT_IN_CONTEXT = 6000
from password_reset import configure_password_reset
configure_password_reset(app, auth, lambda: engine.mailer, PUBLIC_URL)
from invites import configure_invites  # noqa: E402
configure_invites(app, auth, COOKIE, SESSION_DAYS, _secure)


def auto_answer(task_id: str, idx: int) -> None:
    """ПТО закончил перевод по кнопке «Да, перевести» — закрываем задачу той же кнопкой."""
    with lock:
        res = engine.answer(task_id, idx, files_dir=FILES_DIR, public_url=PUBLIC_URL)
        if not res.get("kept"):
            engine.on_task_done(task_id)


pto.on_auto = auto_answer



@app.get("/chat", response_class=PlainTextResponse)
def chat(agent: str, q: str = "") -> str:
    """Ответы чата агента Dify без LLM: «Сегодня», варианты ответа, «Черновик», «Мои проекты», причина, «готово» текстом."""
    try:
        return chat_reply(agent, q.strip())
    except ValueError as exc:  # ответ сейчас принять нельзя — говорим почему, задача остаётся открытой
        return str(exc)


def chat_reply(agent: str, q: str) -> str:
    if q == CMD_ACTIONS:
        return views.actions(agent)
    if engine.store.pending(agent):
        if not q.startswith(COMMANDS):
            return views.reason(agent, q)
        engine.store.set_pending(agent, None)  # нажали другую кнопку — причину больше не ждём
    if q.startswith(CMD_OPTION):
        return views.option(agent, q)
    if q.startswith(CMD_CONFIRM):
        return views.confirm(agent, q)
    if q.startswith(CMD_DRAFT):
        return views.draft(agent, q)
    if q.startswith(CMD_PROJECTS):
        return views.projects(agent)
    if q and not q.startswith(COMMANDS):
        # Поля карточки текстом; иначе «Готово», «подтверждаю» — закрываем, если понятно, какое дело.
        return views.fill(agent, q) or views.free_text(agent, q)
    return views.today(agent)


@app.post("/sync")
def sync() -> dict:
    return sync_once()


@app.post("/twenty/webhook")
def webhook(event: dict) -> dict:
    name = event.get("eventName", "")
    record = event.get("record") or {}
    with lock:
        if name.startswith("opportunity.") and record.get("id"):
            crm.refresh("opportunities")  # CRM сообщила об изменении — снимок уже устарел
            engine.on_deal(crm.get("opportunities", record["id"]))
        elif name == "task.updated" and record.get("status") == "DONE":
            crm.refresh("tasks")
            engine.on_task_done(record["id"])
    return {"ok": True}
