"""Short notification copy shared by Firebase and foreground delivery."""
import re

TITLES = {'test': 'EntryX: тестовое уведомление', 'new': 'EntryX: новая задача', 'today': 'EntryX: задача на сегодня',
          'overdue': 'EntryX: задача просрочена', 'escalation': 'EntryX: требуется внимание',
          'held': 'EntryX: сделка ожидает решения', 'problem': 'EntryX: возникла проблема',
          'soon': 'EntryX: приближается срок', 'info': 'EntryX: обновление по сделке',
          'errand': 'EntryX: вам написали'}


def short_text(value, limit, byte_limit):
    text = re.sub(r'\s+', ' ', str(value or '')).replace('**', '').strip()
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    encoded = text.encode('utf-8')
    if len(encoded) > byte_limit:
        text = encoded[:byte_limit - 3].decode('utf-8', errors='ignore').rstrip() + '…'
    return text


def notification_content(event, kind):
    text = event.get('text') or ''
    if event.get('kind') == 'task' and text.startswith('Задача для '):
        text = text.partition(':')[2].strip()
    if event.get('kind') == 'errand' and text.startswith('Для '):
        text = text.partition(':')[2].strip()
    detail = short_text(text, 220, 240)
    stage = short_text(event.get('stage'), 90, 120)
    body = '\n'.join(part for part in (detail, 'Этап: ' + stage if stage else '') if part)
    return {'title': TITLES.get(kind, TITLES['info']),
            'body': body or 'Откройте уведомления EntryX, чтобы посмотреть подробности.'}
