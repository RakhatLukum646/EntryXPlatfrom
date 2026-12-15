"""Service dashboard calculations from the isolated service API snapshot."""
from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median


def day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def money(value):
    try:
        amount = Decimal(str(value or '0'))
    except InvalidOperation:
        amount = Decimal(0)
    return f'{amount:,.0f}'.replace(',', ' ') + ' ₸'


def label(value):
    return str(value or '').strip() or 'Не указано'


def source_data(service):
    if hasattr(service, 'report_data'):
        return service.report_data()
    return {'report': service.business.analytics(), 'objects': service.business.objects()}


def build(data, now: date, days: int, filters: dict):
    start = now - timedelta(days=days - 1)
    all_rows = data['report']['items']
    objects = data['objects']
    selectors = {'object_id': lambda r: r.get('contract', {}).get('object_id'),
                 'defect': lambda r: r.get('defect_name'),
                 'factory': lambda r: r.get('factory_name'),
                 'brigade': lambda r: r.get('brigade_name'),
                 'worker': lambda r: r.get('worker_name')}
    choices = {key: sorted({str(getter(r)) for r in all_rows if getter(r)}) for key, getter in selectors.items()}
    choices['object_id'] = sorted({str(o['id']) for o in objects} | set(choices['object_id']))
    object_names = {str(o['id']): o['name'] for o in objects}
    options = {key: [(value, object_names.get(value, value)) for value in values]
               for key, values in choices.items()}
    for key, value in filters.items():
        if value and value not in choices[key]:
            raise ValueError('Неизвестный фильтр: ' + key)
    selected = [r for r in all_rows if all(not filters.get(key) or str(getter(r) or '') == filters[key]
                                           for key, getter in selectors.items())]
    arrivals = [r for r in selected if (d := day(r.get('received_date'))) and start <= d <= now]
    closed = [r for r in selected if r.get('status') == 'closed' and
              (d := day(r.get('visit', {}).get('reviewed_at') or r.get('closed_at'))) and start <= d <= now]
    active = [r for r in selected if r.get('status') not in {'closed', 'cancelled'}]
    due_known = [r for r in active if r.get('contract', {}).get('due_date')]
    overdue = [r for r in due_known if r['contract'].get('overdue')]
    no_due = len(active) - len(due_known)
    timed = [r for r in closed if r.get('contract', {}).get('due_date')]
    on_time = sum(day(r.get('visit', {}).get('reviewed_at') or r.get('closed_at')) <=
                  day(r['contract']['due_date']) for r in timed)
    durations = [(end - begin).days for r in closed
                 if (begin := day(r.get('received_date'))) and
                    (end := day(r.get('visit', {}).get('reviewed_at') or r.get('closed_at'))) and end >= begin]
    relevant_objects = [o for o in objects if
        (not filters.get('object_id') or str(o['id']) == filters['object_id']) and
        (not filters.get('factory') or o.get('factory') == filters['factory']) and
        (not filters.get('brigade') or o.get('brigade') == filters['brigade'])]
    retention = [o for o in relevant_objects if Decimal(str(o.get('retention_remaining') or 0)) > 0]
    due_retention = [o for o in retention if (d := day(o.get('retention_due'))) and d <= now]
    retention_sum = sum((Decimal(str(o['retention_remaining'])) for o in retention), Decimal(0))
    retention_due_sum = sum((Decimal(str(o['retention_remaining'])) for o in due_retention), Decimal(0))
    def groups(rows, key):
        counts = Counter(label(r.get(key)) for r in rows)
        return [{'name': name, 'count': count} for name, count in counts.most_common()]
    closed_ids = {r['id'] for r in closed}
    active_ids = {r['id'] for r in active}
    workers = defaultdict(lambda: {'closed': 0, 'active': 0, 'overdue': 0})
    for row in selected:
        name = label(row.get('worker_name'))
        if name == 'Не указано':
            continue
        if row['id'] in closed_ids:
            workers[name]['closed'] += 1
        if row['id'] in active_ids:
            workers[name]['active'] += 1
            workers[name]['overdue'] += bool(row['contract'].get('overdue'))
    factory_defects = Counter((r['factory_name'], r['defect_name']) for r in arrivals
                              if r.get('factory_name') and r.get('defect_name'))
    coverage = [
        ('Привязана к объекту гарантии', sum(bool(r['contract'].get('object_id')) for r in arrivals)),
        ('Задан договорный срок', sum(bool(r['contract'].get('due_date')) for r in arrivals)),
        ('Указан вид дефекта', sum(bool(r.get('defect_name')) for r in arrivals)),
        ('Указан завод', sum(bool(r.get('factory_name')) for r in arrivals)),
        ('Указана бригада', sum(bool(r.get('brigade_name')) for r in arrivals)),
        ('Назначен исполнитель', sum(bool(r.get('worker_name')) for r in arrivals)),
    ]
    return {
        'days': days, 'start': start.isoformat(), 'end': now.isoformat(),
        'filters': filters, 'options': options, 'object_names': object_names,
        'kpi': {'arrivals': len(arrivals), 'active': len(active), 'closed': len(closed),
                'overdue': len(overdue) if due_known else None, 'due_known': len(due_known),
                'no_due': no_due, 'on_time': round(100 * on_time / len(timed)) if timed else None,
                'on_time_count': len(timed), 'median_close_days': median(durations) if durations else None,
                'close_time_count': len(durations), 'retention': money(retention_sum) if retention else None,
                'retention_due': money(retention_due_sum) if retention else None},
        'overdue': sorted(overdue, key=lambda r: r['contract']['due_date'])[:50],
        'workers': [{'name': name, **stats} for name, stats in sorted(workers.items())],
        'complexes': groups(arrivals, 'object_name'),
        'defects': groups(arrivals, 'defect_name'),
        'factories': groups(arrivals, 'factory_name'),
        'factory_defects': [{'name': factory + ' · ' + defect, 'count': count}
                            for (factory, defect), count in factory_defects.most_common()],
        'brigades': groups(arrivals, 'brigade_name'),
        'sources': groups([{**r, 'source_name': 'DoorApp (канал не уточнён)' if r['contract'].get('source') == 'doorapp'
                           else r['contract'].get('source')}
                           for r in arrivals], 'source_name'),
        'objects': sorted(relevant_objects, key=lambda o: o.get('warranty_end') or '9999'),
        'coverage': [{'name': name, 'count': count, 'total': len(arrivals),
                      'percent': round(100 * count / len(arrivals)) if arrivals else None}
                     for name, count in coverage],
        'rows': arrivals,
    }


def export_csv(report):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=';')
    writer.writerow(['Заявка', 'ЖК', 'Поступила', 'Статус', 'Срок по договору',
                     'Дефект', 'Завод', 'Бригада', 'Исполнитель', 'Источник'])
    def safe(value):
        text = str(value or '')
        return "'" + text if text.startswith(('=', '+', '-', '@')) else text
    for row in report['rows']:
        writer.writerow([safe(value) for value in [row.get('id'), row.get('object_name'),
            row.get('received_date'), row.get('status'), row['contract'].get('due_date'),
            row.get('defect_name'), row.get('factory_name'), row.get('brigade_name'),
            row.get('worker_name'), row['contract'].get('source')]])
    return '\ufeff' + buffer.getvalue()
