"""Письма заводу с почты бота (кнопка «Отправить» в карточке: «Готов к запуску», платёжка).

SMTP из bridge/.env. Для Gmail (entryxzakup@gmail.com): MAIL_HOST=smtp.gmail.com, MAIL_PORT=465,
MAIL_USER=адрес, MAIL_PASSWORD=пароль приложения (Google-аккаунт → Безопасность → Пароли приложений).
Не настроено — кнопка «Отправить» отвечает, что почта не подключена; остаётся «Внести вручную».
"""

from __future__ import annotations

import mimetypes
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

ADDRESS = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


def addresses(value: str) -> list[str]:
    return [a for a in re.split(r"[,;\s]+", value or "") if a]


class Mailer:
    def __init__(self, host: str, port: int, user: str, password: str, sender: str = "") -> None:
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender = sender or user

    @classmethod
    def from_env(cls) -> Mailer | None:
        host, user, password = os.getenv("MAIL_HOST", ""), os.getenv("MAIL_USER", ""), os.getenv("MAIL_PASSWORD", "")
        if not (host and user and password):
            return None
        return cls(host, int(os.getenv("MAIL_PORT", "465")), user, password, os.getenv("MAIL_FROM", ""))

    def send(self, to: str, subject: str, body: str, files: list[Path]) -> None:
        rcpt = addresses(to)
        if not rcpt or not all(ADDRESS.match(a) for a in rcpt):
            raise ValueError("Впишите почту завода: адрес вида zakaz@zavod.kz.")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, ", ".join(rcpt), subject
        msg.set_content(body)
        for path in files:
            name = path.name.split("_", 1)[-1]  # в папке моста файл хранится как <id>_<имя>
            kind = (mimetypes.guess_type(name)[0] or "application/octet-stream").split("/", 1)
            msg.add_attachment(path.read_bytes(), maintype=kind[0], subtype=kind[1], filename=name)
        try:
            if self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, context=ssl.create_default_context(), timeout=30) as s:
                    s.login(self.user, self.password)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=30) as s:
                    s.starttls(context=ssl.create_default_context())
                    s.login(self.user, self.password)
                    s.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise ValueError(f"Письмо не ушло: {exc}. Отправьте сами и нажмите «Внести вручную».") from exc
