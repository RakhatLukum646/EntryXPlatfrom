"""Вход в приложение Entryx: логин и пароль на своей странице /login вместо Basic Auth в nginx.

У каждого сотрудника своя учётная запись (core_accounts.py): должностной логин или почта и пароль, в базе только хеш.
Администратор видит все сделки. Админ из .env (APP_ADMIN_LOGIN, APP_ADMIN_PASSWORD) — запасной: через него
заводят первые учётки, им же деплой проверяет, что приложение пускает.
Сессия — подписанная cookie (HttpOnly, SameSite=Lax, Secure за HTTPS) на SESSION_DAYS дней.
Пароль в .env хранится как есть, в памяти — только хеш PBKDF2; сравнение — постоянное по времени.

Без входа открыты только /health, страница входа и сброс пароля. Адреса для Dify и Twenty (/context, /chat, вебхук, /sync)
открыты лишь для запросов изнутри сервера: с внутреннего адреса и без заголовков прокси (X-Forwarded-For и т.п.).
Всё, что пришло через nginx, проходит проверку входа — поэтому nginx должен передавать X-Forwarded-For.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import time
from service_accounts import load_accounts, check_password
from pathlib import Path
from core_accounts import CoreAccounts

log = logging.getLogger("entryx.auth")

COOKIE = "entryx_session"
SESSION_DAYS = 30
PUBLIC = {"/demo", "/demo/report.css", "/demo/inter-3.woff2", "/demo/inter-4.woff2", "/demo/inter-5.woff2",
          "/health", "/login", "/api/login", "/app.css",
          "/forgot", "/reset", "/api/password/forgot", "/api/password/reset",
          "/invite", "/api/invite/check", "/api/invite"}
INTERNAL = {"/context", "/chat", "/twenty/webhook", "/sync"}  # зовут Dify и Twenty изнутри сервера
PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
MAX_FAILS, LOCK_SECONDS = 5, 300

_salt = secrets.token_bytes(16)
_fails: dict[str, list[float]] = {}


def _hash(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), _salt, 200_000)


def _secret(data_dir: Path) -> bytes:
    """Ключ подписи cookie: APP_SECRET из .env или случайный, сохранённый рядом с базой (переживает перезапуск)."""
    if os.getenv("APP_SECRET"):
        return os.environ["APP_SECRET"].encode()
    path = data_dir / "app_secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text(encoding="utf-8").strip().encode()


class Auth:
    def __init__(self, data_dir: Path) -> None:
        self.key = _secret(data_dir)
        login, password = os.getenv("APP_ADMIN_LOGIN", "admin").strip(), os.getenv("APP_ADMIN_PASSWORD", "")
        # Пользователь → роли, которые ему видны (None — все). Потом сюда добавятся люди со своими ролями.
        self.users: dict[str, dict] = {}
        if password:
            self.users[login] = {"hash": _hash(password), "agents": None, "name": "MCPG Digital",
                                 "session_version": hmac.new(self.key,password.encode(),hashlib.sha256).hexdigest()}
        else:
            log.warning("APP_ADMIN_PASSWORD не задан в bridge/.env: войти в приложение нельзя")
        service_users = load_accounts(os.getenv('SERVICE_ACCOUNTS_FILE') or data_dir / 'service-accounts.json')
        if set(service_users) & set(self.users):
            raise ValueError('Логин сервиса совпадает с логином администратора')
        self.users.update(service_users)
        for user in service_users.values():
            user['session_version'] = hashlib.sha256(user['encoded_password'].encode()).hexdigest()
        self.accounts = CoreAccounts(data_dir / 'core-accounts.db')
        self._core_logins = set()
        self.refresh()

    def refresh(self):
        from engine import PROCESS
        core = self.accounts.users(PROCESS)
        base = {name:user for name,user in self.users.items() if not user.get('account_id')}
        if set(core) & set(base):
            raise ValueError('Должностной логин совпадает с другим аккаунтом')
        self.users = {**base,**core}
        self._core_logins = set(core)

    # --- пароль и блокировка перебора -------------------------------------------------
    def find(self, identifier: str) -> str:
        """Логин по тому, что человек ввёл: сам логин или его почта."""
        self.refresh()
        value = identifier.strip()
        if value in self.users:
            return value
        if value.lower() in self._core_logins:
            return value.lower()
        return self.accounts.login_by_email(value) or value

    def check(self, login: str, password: str, ip: str) -> bool:
        login = self.find(login)
        now = time.time()
        fails = [t for t in _fails.get(ip, []) if now - t < LOCK_SECONDS]
        if len(fails) >= MAX_FAILS:
            _fails[ip] = fails
            raise PermissionError("Слишком много попыток. Подождите 5 минут.")
        user = self.users.get(login)
        ok = bool(user) and (check_password(password, user['encoded_password']) if user.get('encoded_password')
                             else hmac.compare_digest(user["hash"], _hash(password)))
        if not user:
            _hash(password)  # то же время ответа, что и для существующего логина
        if ok:
            _fails.pop(ip, None)
        else:
            _fails[ip] = fails + [now]
        return ok

    # --- сессия ------------------------------------------------------------------------
    def _sign(self, payload: str) -> str:
        return hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, login: str, *, expires=None, operator=None) -> str:
        self.refresh()
        if expires is None:
            expires = int(time.time()) + SESSION_DAYS * 86400
        payload = f"{login}|{expires}|{self.users[login].get('session_version','1')}"
        if operator:
            payload = f"staff|{operator}|{self.users[operator]['session_version']}|{payload}"
        return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=") + "." + self._sign(payload)

    def session(self, cookie):
        """Effective login, original administrator (if switched), original deadline."""
        self.refresh()
        invalid = (None, None, 0)
        try:
            b64, sig = (cookie or "").rsplit(".", 1)
            payload = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4)).decode()
            if not hmac.compare_digest(sig, self._sign(payload)):
                return invalid
            fields = payload.split('|')
            operator = None
            if len(fields) == 6 and fields[0] == 'staff':
                _, operator, revision, login, exp, version = fields
                admin = self.users.get(operator, {})
                if (not operator or admin.get('agents', []) is not None
                        or admin.get('session_version') != revision or self.agents_of(login) is None):
                    return invalid
            else:
                login, exp, version = fields
            if login in self.users and int(exp) > time.time() and version == self.users[login].get('session_version','1'):
                return login, operator, int(exp)
        except (ValueError, TypeError):
            pass
        return invalid

    def user(self, cookie: str | None) -> str | None:
        return self.session(cookie)[0]

    def agents_of(self, login: str) -> list[str] | None:
        return self.users.get(login, {}).get("agents")

    def context_token(self,login,agent):
        self.refresh()
        payload=f"context|{login}|{agent}|{int(time.time())+300}|{self.users[login]['session_version']}"
        return base64.urlsafe_b64encode(payload.encode()).decode().rstrip('=')+'.'+self._sign(payload)

    def context_user(self,token,agent):
        self.refresh()
        try:
            encoded,signature=token.rsplit('.',1)
            payload=base64.urlsafe_b64decode(encoded+'='*(-len(encoded)%4)).decode()
            purpose,login,role,expiry,version=payload.split('|')
            user=self.users.get(login,{})
            if purpose=='context' and role==agent and int(expiry)>time.time() and user.get('account_id') and agent in user['agents'] and hmac.compare_digest(signature,self._sign(payload)) and hmac.compare_digest(version,user['session_version']):
                return login
        except (ValueError,UnicodeDecodeError):pass
        return None

    # --- откуда запрос -----------------------------------------------------------------
    @staticmethod
    def client_ip(request) -> str:
        """Последний адрес в X-Forwarded-For дописывает nginx; первые присылает сам клиент, им верить нельзя."""
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        return forwarded or (request.client.host if request.client else "")

    @staticmethod
    def internal(client_host: str | None, headers) -> bool:
        """Запрос изнутри сервера (Dify, Twenty): внутренний адрес и не через прокси."""
        if any(h in headers for h in PROXY_HEADERS):
            return False
        try:
            ip = ipaddress.ip_address(client_host or "")
        except ValueError:
            return client_host == "testclient"
        return ip.is_loopback or ip.is_private
