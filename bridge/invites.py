"""Ссылка-приглашение: сотрудник открывает её, указывает свою почту и пароль и сразу входит.

Ссылки выдаёт администратор на странице «Сотрудники» (по одному или всем сразу) и пересылает сам, например в Telegram.
Токен после «#»: браузер не отправляет эту часть на сервер, поэтому она не попадает в журналы nginx.
"""
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

PAGE = '/invite'


class Token(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class Accept(Token):
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=1, max_length=200)


def link(public_url, token):
    return f"{public_url.rstrip('/')}{PAGE}#token={token}"


def configure_invites(app, auth, cookie, session_days, secure):
    @app.get(PAGE, include_in_schema=False)
    def page():
        return FileResponse(Path(__file__).with_name('static') / 'invite.html',
                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.post('/api/invite/check')
    def check(body: Token):
        info = auth.accounts.invite_info(body.token)
        if not info:
            raise HTTPException(404, 'Приглашение недействительно или устарело. Попросите администратора прислать новое.')
        return {'name': info['name'], 'login': info['login'], 'email': info['email'] or ''}

    @app.post('/api/invite')
    def accept(body: Accept, request: Request):
        try:
            login = auth.accounts.accept_invite(body.token, body.email, body.password)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        auth.refresh()
        res = JSONResponse({'ok': True, 'next': '/app'})
        res.set_cookie(cookie, auth.issue(login), max_age=session_days * 86400, httponly=True,
                       samesite='lax', secure=secure(request), path='/')
        return res
