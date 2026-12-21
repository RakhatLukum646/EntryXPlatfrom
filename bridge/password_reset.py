"""Забытый пароль: одноразовая ссылка на почту сотрудника, действует 30 минут.

По правке Юсупа (18.12) форма просит только почту и прямо говорит, есть ли такой пользователь."""
import logging
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from core_accounts import ResetRefused

log = logging.getLogger("entryx.password")
MAX_REQUESTS, WINDOW = 5, 600


class Forgot(BaseModel):
    email: str = Field(min_length=3, max_length=160)


class Reset(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


def in_background(job):
    threading.Thread(target=job, daemon=True).start()


def configure_password_reset(app, auth, get_mailer, public_url):
    asked: dict[str, list[float]] = {}

    def page():
        return FileResponse(Path(__file__).with_name("static") / "password.html",
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    app.add_api_route("/forgot", page, methods=["GET"], include_in_schema=False)
    app.add_api_route("/reset", page, methods=["GET"], include_in_schema=False)

    @app.post("/api/password/forgot")
    def forgot(body: Forgot, request: Request):
        ip, moment = auth.client_ip(request), time.time()
        recent = [t for t in asked.get(ip, []) if moment - t < WINDOW]
        if len(recent) >= MAX_REQUESTS:
            raise HTTPException(429, "Слишком много запросов. Подождите 10 минут.")
        asked[ip] = recent + [moment]
        mailer = get_mailer()
        if not mailer:
            raise HTTPException(503, "Почта не подключена. Попросите администратора выдать новый пароль.")

        try:
            email, name, token = auth.accounts.start_reset(body.email)
        except ResetRefused as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        sent = threading.Event()

        def send():
            try:
                # Токен после «#»: браузер не отправляет эту часть на сервер, и она не попадает в журналы nginx.
                mailer.send(email, "Сброс пароля EntryX",
                            f"Здравствуйте, {name}!\n\nЧтобы задать новый пароль EntryX, откройте ссылку:\n"
                            f"{public_url.rstrip('/')}/reset#token={token}\n\n"
                            "Ссылка действует 30 минут и срабатывает один раз.\n"
                            "Если вы не просили сбросить пароль, ничего не делайте.", [])
                sent.set()
            except Exception as exc:  # адрес и ссылку в журнал не пишем
                log.warning("письмо о сбросе пароля не отправлено (%s)", type(exc).__name__)

        in_background(send)
        # Ждём почтовый сервер недолго: обычно письмо уходит за секунду, и мы честно говорим «отправлено».
        if not sent.wait(15):
            raise HTTPException(502, "Не удалось отправить письмо. Попробуйте позже или обратитесь к администратору.")
        return {"message": f"Ссылка отправлена на {email}. Она действует 30 минут.", "email": email}

    @app.post("/api/password/reset")
    def reset(body: Reset):
        try:
            auth.accounts.finish_reset(body.token, body.password)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        auth.refresh()
        return {"ok": True}
