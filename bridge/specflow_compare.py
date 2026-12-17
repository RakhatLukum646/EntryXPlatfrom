"""Direct comparison of original deal documents. The persisted run ID is the idempotency key."""
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4, UUID
from zipfile import ZipFile, BadZipFile
from io import BytesIO

import httpx
from engine import step_of, STAGES

log = logging.getLogger(__name__)


def summary(data):
    coverage = data.get('coverage') or {}
    stats = data.get('stats') or {}
    parts = ['Сопоставления подтверждены' if data.get('comparison_established') is True
             else 'Нет подтверждённых сопоставлений. Проверьте документы вручную']
    for source, key, label in [
        (coverage, 'mismatch_groups', 'Групп с расхождениями'),
        (coverage, 'review_groups', 'На проверку'),
        (coverage, 'incomplete_groups', 'Неполные данные'),
        (stats, 'unmatched_spec', 'Без пары у заказчика'),
        (stats, 'unmatched_kp', 'Без пары у завода'),
    ]:
        if key in source:
            parts.append(f'{label}: {source[key]}')
    if data.get('parse_errors'):
        parts.append('Есть ошибки разбора')
    return '. '.join(parts)


class Compare:
    def __init__(self, pto, client):
        self.pto = pto
        self.store = pto.engine.store
        self.http = client
        self.lock = threading.Lock()

    @classmethod
    def configured(cls, pto):
        key = os.getenv('SPECFLOW_API_KEY', '').strip()
        if key:
            base = os.getenv('SPECFLOW_BASE_URL', 'http://specflow-api:8000').rstrip('/')
            if not base.endswith('/api/v1'):
                base += '/api/v1'
            return cls(pto, httpx.Client(base_url=base+'/', headers={'X-SpecFlow-API-Key':key},
                                         timeout=60, trust_env=False))

    def queue(self, row, manual=False):
        task, deal, _, _, role = row[:5]
        with self.pto._starting:
            generated = self.pto.result_ids(deal)
            specs = [d for d in self.store.docs(deal,'spec') if d['id'] not in generated]
            factory = self.store.docs(deal,'spec_final')
            if not specs or not factory:
                if manual:
                    raise ValueError('Загрузите обе спецификации в сделку.')
                return
            pair = json.dumps([specs[-1]['id'],factory[-1]['id']])
            prev = self.store.db.execute('SELECT status,pair FROM pto_run WHERE task_id=? ORDER BY rowid DESC LIMIT 1',
                                         (task,)).fetchone()
            if prev and (prev[0]=='running' or (prev[1]==pair and not manual)):
                return
            with self.store.lock, self.store.db:
                self.store.db.execute("""INSERT INTO pto_run(id,task_id,deal_id,role,status,error,docs,at,kind,pair)
                    SELECT ?,?,?,?,'running','','[]',?,'compare',? WHERE EXISTS
                    (SELECT 1 FROM task WHERE id=? AND done=0)""",
                    (str(uuid4()),task,deal,role,datetime.now(timezone.utc).isoformat(),pair,task))

    def watch_manual(self, task_id):
        """Local mode only polls the specific run requested by the signed-in user."""
        import time
        with self.store.lock:
            run=self.store.db.execute("SELECT id FROM pto_run WHERE task_id=? AND status='running' AND kind='compare' ORDER BY rowid DESC LIMIT 1",(task_id,)).fetchone()
        if not run:
            return
        def watch():
            for _ in range(610):
                with self.lock:
                    with self.store.lock:
                        row=self.store.db.execute("SELECT id,task_id,deal_id,role,at,pair,remote_id FROM pto_run WHERE id=? AND status='running'",run).fetchone()
                    if not row:return
                    try:
                        self.advance(*row)
                    except httpx.RequestError:
                        pass
                    except Exception:
                        self.pto._finish(run[0],'failed','Не удалось получить локальный отчёт. Проверьте СмартПТО.')
                        return
                time.sleep(3)
        threading.Thread(target=watch,daemon=True).start()

    def poll(self):
        if self.lock.acquire(False):
            threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try:
            for task in self.store.open_task_ids():
                row = self.store.task_row(task)
                if row and (step_of(row) or {}).get('id')=='1/7' and not STAGES.get(row[2],{}).get('service'):
                    self.queue(row)
            rows = self.store.db.execute("""SELECT id,task_id,deal_id,role,at,pair,remote_id FROM pto_run
                WHERE status='running' AND kind='compare'""").fetchall()
            for row in rows:
                try:
                    self.advance(*row)
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    if code < 500 and code != 429 or code == 503:
                        self.pto._finish(row[0],'failed',f'Сервис сверки недоступен (HTTP {code}). Проверьте настройки и файлы.')
                except httpx.RequestError:
                    continue  # bounded by deadline, same idempotency key
                except Exception:
                    log.exception('SpecFlow comparison %s failed', row[0])
                    self.pto._finish(row[0],'failed','Не удалось обработать результат сверки.')
        finally:
            self.lock.release()

    def advance(self, run, task, deal, role, at, pair, remote):
        def fail(message):
            self.pto._finish(run,'failed',message)
        if (datetime.now(timezone.utc)-datetime.fromisoformat(at)).total_seconds()>1800:
            return fail('Сервис не ответил за 30 минут. Повторите сверку.')
        generated = self.pto.result_ids(deal)
        originals = [d['id'] for d in self.store.docs(deal, 'spec') if d['id'] not in generated]
        factories = [d['id'] for d in self.store.docs(deal, 'spec_final')]
        if originals[-1:] + factories[-1:] != json.loads(pair):
            return fail('Файлы изменились. Для новой пары начнётся отдельная сверка.')
        if not remote:
            if task not in self.store.open_task_ids():
                return fail('Задача уже закрыта.')
            current = self.pto.engine.crm.get('opportunities',deal)
            if not current or STAGES.get(current.get('stage'),{}).get('service'):
                return fail('Сделка недоступна или отложена.')
            docs = {d['id']:d for d in self.store.docs(deal)}
            files = {}
            for field,doc_id in zip(('spec_file','kp_file'),json.loads(pair),strict=True):
                path = next((self.pto.files_dir/deal).glob(doc_id+'_*'),None)
                if not path or path.suffix.lower() not in ('.xlsx','.pdf') or not 0<path.stat().st_size<=50*1024**2:
                    return fail('Для сверки нужны два файла PDF или XLSX до 50 МБ каждый.')
                files[field] = (docs[doc_id]['name'],path.read_bytes())
            response = self.http.post('compare',files=files,headers={'Idempotency-Key':run}).raise_for_status()
            remote = str(UUID(response.json()['task_id']))
            with self.store.lock, self.store.db:
                self.store.db.execute('UPDATE pto_run SET remote_id=? WHERE id=?',(remote,run))
            return
        state = self.http.get('status/'+remote).raise_for_status().json()['state']
        if state in ('PENDING','PROGRESS','STARTED','RETRY'):
            return
        if state != 'SUCCESS':
            return fail('СмартПТО не завершил сверку. Проверьте исходные файлы и повторите.')
        data = self.http.get('result/'+remote).raise_for_status().json().get('summary') or {}
        if 'comparison_established' not in data:
            data = self.http.get('result/'+remote+'/details').raise_for_status().json()
        report = self.http.get('download/report/'+remote).raise_for_status().content
        try:
            with ZipFile(BytesIO(report)) as book:
                if 'xl/workbook.xml' not in book.namelist():
                    return fail('Получен некорректный отчёт XLSX.')
        except BadZipFile:
            return fail('Отчёт XLSX повреждён.')
        names = {d['id']:d['name'] for d in self.store.docs(deal)}
        customer, factory = json.loads(pair)
        note = summary(data) + f'. Заказчик — {names[customer][:80]}. Завод — {names[factory][:80]}'
        saved = self.pto.engine.save_files(deal,'','pto_result',[(f'Сверка СмартПТО {run[:8]}.xlsx',report)],
                                           role,self.pto.files_dir,self.pto.public_url)
        self.pto._finish(run,'done','',saved,note)
        self.store.log(deal,'pto','СмартПТО: '+note)
