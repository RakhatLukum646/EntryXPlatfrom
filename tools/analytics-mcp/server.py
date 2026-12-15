"""Entryx read-only analytics · local MCP over stdio, paired to the Windows user."""
import os
from pathlib import Path
from typing import Literal

import httpx
import win32crypt
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

HOME = Path(os.environ['LOCALAPPDATA']) / 'Entryx' / 'analytics-mcp'
URL = 'https://85.202.192.44:9443/api/analytics-reader/summary'
Scope = Literal['unmarked','marked','all']
Period = Literal[7,30,90,180,365]
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
server = FastMCP('Entryx Analytics', log_level='ERROR', instructions=(
    'Анализируй агрегаты CRM. Всегда указывай дату, период, выборку, объём выборки и пробелы. '
    'Не смешивай данные учебных и остальных сделок. Отсутствие пометки не доказывает реальность. '
    'Не считай null нулём. Не выдавай гипотезы за факты.'))


def fetch(days: Period, scope: Scope) -> dict:
    try:
        secret = win32crypt.CryptUnprotectData((HOME/'reader.dpapi').read_bytes(),None,None,None,1)[1].decode('ascii')
    except Exception:
        raise ValueError('Подключите аналитический ключ Entryx для текущего пользователя Windows.') from None
    try:
        with httpx.Client(verify=True,trust_env=False,follow_redirects=False,timeout=45) as client:
            result = client.get(URL,params={'days':days,'scope':scope},headers={'Authorization':'Bearer '+secret})
        if result.status_code in (401,403):
            raise ValueError('Ключ отозван или истёк. Обновите подключение Entryx.')
        result.raise_for_status()
        return result.json()
    except httpx.HTTPError:
        raise ValueError('Сводка Entryx недоступна. Не используйте старые цифры как текущие.') from None


@server.tool(annotations=READ)
def entryx_current(days: Period=30, scope: Scope='unmarked') -> dict:
    """Свежая сводка CRM. unmarked исключает помеченные тесты, marked — только тесты, all — смешанный срез.
    Стадии и открытые задачи на текущую дату. Закрытия, качество и логистика за days календарных дней.
    Денежные поля cash, avg, profit в тенге. win в процентах, margin как доля."""
    return fetch(days,scope)


@server.tool(annotations=READ)
def entryx_report(section: Literal['people','deals','logistics','quality','installation'],
                  days: Period=30, scope: Scope='unmarked') -> dict:
    """Разделы Entryx: нагрузка по ролям, сделки и деньги, логистика, качество, статус монтажа.
    Монтаж — состояние на дату запроса. Для учебных сделок укажите scope=marked."""
    data=fetch(days,scope)
    return {k:data[k] for k in ('as_of','period_start','days','scope','included','crm_total',
                                'marked_total','unknown_stage','caveat',section)}


@server.prompt()
def current_review() -> str:
    """Разбор текущей ситуации в Entryx."""
    return ('Вызови entryx_current за 30 дней отдельно для unmarked и marked. '
            'Дай краткую сводку, риски, три приоритетных действия и ограничения качества данных. '
            'Отдели гипотезы от фактов, не оценивай сотрудников по тестам.')


if __name__ == '__main__':
    server.run(transport='stdio')
