"""Реестр платежей: строка счёта на аванс заводу в Google-таблице (шаг 1а/2).

Мост не держит ключей Google: строку добавляет веб-приложение Apps Script, привязанное к таблице
(код — tools/registry_apps_script.js). Его адрес — REGISTRY_WEBHOOK_URL, общий секрет — REGISTRY_TOKEN,
ссылка на саму таблицу для людей — REGISTRY_SHEET_URL. Не настроено — кнопка «Поставить в реестр»
отвечает, что реестр не подключён; остаётся «Уже в реестре».
"""

from __future__ import annotations

import os

import httpx


class Registry:
    def __init__(self, webhook: str, token: str, sheet_url: str) -> None:
        self.webhook, self.token, self.sheet_url = webhook, token, sheet_url

    @classmethod
    def from_env(cls) -> Registry | None:
        webhook = os.getenv("REGISTRY_WEBHOOK_URL", "")
        if not webhook:
            return None
        return cls(webhook, os.getenv("REGISTRY_TOKEN", ""), os.getenv("REGISTRY_SHEET_URL", ""))

    def add(self, row: dict) -> str:
        """Добавить строку; вернуть ссылку на неё (или на таблицу)."""
        try:
            # Apps Script отвечает редиректом на googleusercontent.com — идём за ним.
            res = httpx.post(self.webhook, json={"token": self.token, "row": row}, timeout=30, follow_redirects=True)
            data = res.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ValueError(f"Реестр не ответил: {exc}. Поставьте счёт сами и нажмите «Уже в реестре».") from exc
        if not data.get("ok"):
            raise ValueError(f"Реестр не принял строку: {data.get('error') or res.status_code}.")
        return data.get("url") or self.sheet_url
