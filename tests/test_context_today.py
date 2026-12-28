"""Модель получает сегодняшнюю дату вместе с данными сделок."""
from datetime import datetime
from pathlib import Path


def test_today_line():
    # app.py не импортируется без настроек сервера, поэтому берём одну функцию из файла.
    source = Path(__file__).resolve().parents[1].joinpath("bridge/app.py").read_text(encoding="utf-8")
    body = source[source.index("def today_line("):source.index('@app.get("/context"')]
    scope = {"datetime": datetime}
    exec(body, scope)
    assert scope["today_line"](datetime(2026, 12, 24)) == "Сегодня: четверг, 24.12.2026. Сроки считай от этой даты."
    assert "today_line(datetime.now(BUSINESS_TZ))" in source
