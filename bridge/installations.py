"""Installation dossier. Supply stage and 2.1 task completion remain owned by the engine."""
import hashlib
import logging
import os
import re
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from core_context import can_see_deal
from engine import DOC_TYPES, PROCESS
from installation_flow import configure_flow, STAGES, demo, eligible

PREP = ('mont_contract', 'mont_contract_signed', 'mont_invoice', 'mont_prepay',
        'layout', 'smr_contract', 'biot_docs', 'site_act', 'gpr', 'acceptance_act')
# agent keys, not client-provided role names
KINDS = {
    'safety': ('Инструктаж по ТБ', 'montazh pto biot'),
    'project': ('Проверенный проект', 'pto montazh'),
    'handover': ('Передача дверей и фурнитуры', 'montazh pto priemka'),
    'hardware': ('Ведомость фурнитуры', 'montazh priemka pto'),
    'daily': ('Промежуточный акт', 'montazh pto'),
    'door': ('Дверь в полный рост', 'montazh pto'),
    'defect': ('Фото дефекта', 'montazh pto'),
    'label': ('Видео с этикеткой', 'montazh pto'),
    'issue': ('Акт выдачи фурнитуры', 'montazh priemka'),
    'transfer': ('Перемещение между объектами', 'montazh priemka rukovoditel'),
    'commission': ('Акт вскрытия по комиссии', 'montazh pto'),
    'three': ('Трёхсторонний акт', 'pto montazh'),
    'hidden': ('Акт скрытых работ', 'pto'),
    'balance': ('Счёт на остаток', 'manager pto'),
    'avr': ('АВР', 'manager pto'),
    'scheme': ('Исполнительная схема', 'pto'),
    'ks2': ('КС-2', 'pto'),
}
for key in 'safety project handover daily door defect label'.split():
    title, agents = KINDS[key]
    KINDS[key] = title, agents+' foreman'
for key in ('photo1','photo2','last'):
    KINDS[key] = {'photo1':'Фото упакованных дверей 1','photo2':'Фото упакованных дверей 2','last':'Итоговый акт'}[key], 'foreman'
for key in ('hidden','avr','scheme','ks2'):
    KINDS[key] = KINDS[key][0], KINDS[key][1]+' montazh'
AGENTS = set(' '.join(x[1] for x in KINDS.values()).split()) | {'zakupka'}
LIMIT = 25 * 1024 * 1024
HEADERS = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}


def access(request, engine, deal_id=None):
    if not getattr(request.state, 'user', None):
        raise HTTPException(401, 'Войдите в приложение')
    agents = request.state.agents
    allowed = AGENTS if agents is None else AGENTS.intersection(agents)
    if not allowed:
        raise HTTPException(403, 'Раздел монтажа недоступен')
    if deal_id and not can_see_deal(engine, deal_id):
        raise HTTPException(404, 'Объект не найден')
    return allowed


def valid_file(kind, name, data):
    ext = Path(name).suffix.lower()
    if not data or len(data) > LIMIT:
        raise HTTPException(413, 'Выберите непустой файл до 25 МБ')
    if kind == 'label':
        valid = ext in ('.mp4', '.mov') and data[4:8] == b'ftyp'
    else:
        valid = (ext in ('.jpg', '.jpeg') and data.startswith(b'\xff\xd8\xff')
                 or ext == '.png' and data.startswith(b'\x89PNG\r\n\x1a\n')
                 or kind not in ('door', 'defect','photo1','photo2') and ext == '.pdf' and data.startswith(b'%PDF-'))
    if not valid:
        raise HTTPException(422, 'Проверьте формат и содержимое файла')


def configure_installations(app, crm, engine, root, service=None):
    store = engine.store
    db = store.db
    with store.lock, db:
        db.execute("""CREATE TABLE IF NOT EXISTS install_upload(
            id TEXT PRIMARY KEY, deal TEXT, kind TEXT, day TEXT, door TEXT,
            actor TEXT, digest TEXT, crm_id TEXT,
            UNIQUE(deal,kind,day,door,digest))""")
    sending = set()
    guard = threading.Lock()
    stages = {s['key']: s.get('label', s['key']) for s in PROCESS['stages']}

    def project(request, deal_id):
        allowed = access(request, engine, deal_id)
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', deal_id):
            raise HTTPException(404, 'Объект не найден')
        deal = crm.get('opportunities', deal_id)
        if not deal or deal.get('id') != deal_id:
            raise HTTPException(404, 'Объект не найден')
        return allowed, deal

    summary=configure_flow(app,engine,crm,project,service,root)
    def info(d, request):
        stage = d.get('stage')
        return dict(id=d['id'], name=d.get('name') or d['id'], order=d.get('orderNumber'),factory=d.get('factory'),builder=d.get('customerCompany'),address=d.get('objectAddress'),contract=d.get('customerContractNumber'),
                    stage=stages.get(stage, stage), paid=eligible(d), **summary(d,request))

    def writers(allowed, kind):
        return [a for a in KINDS[kind][1].split() if a in allowed]

    def sync(doc_id, deal_id, name, data):
        with guard:
            if doc_id in sending:
                raise HTTPException(409, 'Файл уже отправляется')
            sending.add(doc_id)
        try:
            with store.lock:
                if db.execute('SELECT crm_id FROM install_upload WHERE id=?', (doc_id,)).fetchone()[0]:
                    return True
            try:
                target = crm.attach(name, data, deal_id)
                if not target or not target.get('id'):
                    raise ValueError('Missing CRM attachment ID')
            except Exception:
                logging.warning('Installation attachment %s not confirmed by CRM', doc_id)
                return False
            with store.lock, db:
                db.execute('UPDATE install_upload SET crm_id=? WHERE id=?', (target['id'], doc_id))
            return True
        finally:
            with guard:
                sending.discard(doc_id)

    @app.get('/installation', include_in_schema=False)
    def page(request: Request):
        access(request, engine)
        return FileResponse(Path(__file__).with_name('static') / 'installation.html', headers=HEADERS)

    @app.get('/api/installation/ui/chat.js', include_in_schema=False)
    def chat_ui(request:Request):
        access(request,engine)
        return FileResponse(Path(__file__).with_name('static')/'installation-chat.js',headers=HEADERS,media_type='text/javascript')

    @app.get('/api/installation')
    def projects(request: Request):
        access(request, engine)
        return dict(items=[info(d,request) for d in crm.list('opportunities') if can_see_deal(engine, d['id'])],
                    stages=STAGES,foreman=request.state.agents==['foreman'])

    @app.get('/api/installation/{deal_id}')
    def dossier(request: Request, deal_id: str):
        allowed, deal = project(request, deal_id)
        with store.lock:
            rows = db.execute('SELECT id,day,door,actor,crm_id FROM install_upload WHERE deal=?', (deal_id,))
            meta = {i: dict(day=day, door=door, actor=user, synced=bool(cid)) for i, day, door, user, cid in rows}
            docs = [dict(d, **meta.get(d['id'], {})) for d in reversed(store.docs(deal_id))
                    if d['kind'] in PREP or d['id'] in meta]
        if allowed=={'foreman'}:
            docs=[f for f in docs if f['kind'] in ('layout','gpr','site_act','biot_docs','acceptance_act') or 'foreman' in KINDS.get(f['kind'][8:],('',''))[1]]
        return dict(project=info(deal,request), docs=docs, prep={k: DOC_TYPES.get(k, k) for k in PREP},
                    types={'install_'+k: v[0] for k, v in KINDS.items()},
                    writable=['install_'+k for k in KINDS if writers(allowed, k)])

    @app.post('/api/installation/{deal_id}/files')
    def upload(request: Request, deal_id: str, kind: str, day: date, file: UploadFile, door: str = ''):
        allowed, deal = project(request, deal_id)
        if kind not in KINDS:
            raise HTTPException(422, 'Неизвестная категория')
        roles = writers(allowed, kind)
        if not roles:
            raise HTTPException(403, 'Загрузку выполняет другой участник')
        if kind in ('door', 'defect', 'label', 'commission'):
            door = door.strip()
            if not re.fullmatch(r'[\w№./ -]{1,50}', door):
                raise HTTPException(422, 'Укажите номер двери')
        else:
            door = ''
        data = file.file.read(LIMIT + 1)
        name = re.sub(r'[^\w.\- ()«»№]+', '_', file.filename or '')[-120:]
        valid_file(kind, name, data)
        if demo(deal) and not name.startswith('УЧЕБНЫЙ_'):
            name='УЧЕБНЫЙ_'+name[-90:]
        key = (deal_id, kind, day.isoformat(), door, hashlib.sha256(data).hexdigest())
        with store.lock:
            row = db.execute('SELECT id,crm_id FROM install_upload WHERE deal=? AND kind=? AND day=? AND door=? AND digest=?', key).fetchone()
            if row:
                return dict(id=row[0], synced=bool(row[1]), duplicate=True)
            doc_id = uuid4().hex
            folder = root / deal_id
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (doc_id + '_' + name)
            role = 'foreman' if roles[0]=='foreman' else PROCESS['agents'][roles[0]]['roles'][0]
            try:
                with path.open('xb') as f:
                    f.write(data)
                with db:
                    db.execute('INSERT INTO doc VALUES (?,?,?,?,?,?,?,?)',
                               (doc_id, deal_id, '', 'install_'+kind, name, len(data),
                                datetime.now(timezone.utc).isoformat(), role))
                    db.execute('INSERT INTO install_upload VALUES (?,?,?,?,?,?,?,NULL)',
                               (doc_id, *key[:4], request.state.user, key[4]))
            except Exception:
                path.unlink(missing_ok=True)
                raise
        return dict(id=doc_id, synced=sync(doc_id, deal_id, name, data))

    @app.post('/api/installation/{deal_id}/retry/{doc_id}')
    def retry(request: Request, deal_id: str, doc_id: str):
        allowed, _ = project(request, deal_id)
        with store.lock:
            row = db.execute('SELECT kind,digest FROM install_upload WHERE deal=? AND id=?', (deal_id, doc_id)).fetchone()
            doc = store.doc(doc_id)
        if not row or not doc or doc['deal_id'] != deal_id:
            raise HTTPException(404, 'Нет документа')
        if not writers(allowed, row[0]):
            raise HTTPException(403, 'Недостаточно прав')
        path = root / deal_id / (doc_id + '_' + doc['name'])
        if not path.is_file() or hashlib.sha256(data := path.read_bytes()).hexdigest() != row[1]:
            raise HTTPException(409, 'Проверьте файл в хранилище')
        return dict(id=doc_id, synced=sync(doc_id, deal_id, doc['name'], data))
