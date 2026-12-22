"""Administrator controls job accounts without inviting or messaging external users."""
import secrets
from pathlib import Path
from uuid import UUID
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from core_accounts import ADMIN_ROLE
import installation_switch

class StaffChange(BaseModel):
    edit_id: str | None = Field(default=None, max_length=36)
    login: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=120)
    roles: list[str] = Field(min_length=1, max_length=30)
    active: bool = False
    twenty_member_id: UUID | None = None
    deal_scope: list[UUID] | None = None
    issue_password: bool = False
    email: str | None = Field(default=None, max_length=160)

class Invite(BaseModel):
    login: str = Field(min_length=1, max_length=160)


class Assignment(BaseModel):
    login: str


def temporary_password():
    """Временный пароль сразу по правилам сброса: заглавная, строчная, цифра, спецсимвол, 16 знаков."""
    import string
    pools = (string.ascii_uppercase, string.ascii_lowercase, string.digits, "!#%+-=?@")
    chars = [secrets.choice(pool) for pool in pools] + [secrets.choice("".join(pools)) for _ in range(12)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)

def configure_staff(app, auth, engine, crm, process):
    def admin(request):
        login = getattr(request.state,'user',None)
        if not login or auth.users.get(login,{}).get('agents',[]) is not None or auth.users[login].get('service_role'):
            raise HTTPException(403,'Управление сотрудниками доступно администратору')
        return login

    import os
    from site_map import configure_site_map
    configure_site_map(app, admin, os.getenv('BRIDGE_PUBLIC_URL', ''))

    def ensure_assignments():
        for task_id in engine.store.open_task_ids():
            if not auth.accounts.assignment(task_id):
                row = engine.store.task_row(task_id)
                if row and (person := auth.accounts.resolve(row[4],crm.get('opportunities',row[1]) or {})):
                    auth.accounts.assign(task_id,row[1],row[4],person['login'],'system')
                    if person['twenty_member_id']:
                        crm.update('tasks',task_id,{'assigneeId':person['twenty_member_id']})

    @app.get('/api/admin/counters')
    def counters(request: Request):
        if admin(request) != 'admin':
            raise HTTPException(403)
        from tracker import all_tasks
        tasks = all_tasks(crm, engine)['tasks']
        with engine.store.lock:
            db = engine.store.db
            new = db.execute("SELECT count(*) FROM step_feedback f LEFT JOIN step_feedback_note n "
                             "ON n.feedback_id=f.id WHERE coalesce(n.status,'new')='new'").fetchone()[0]
        blocked = sum(bool(engine.store.deal(d['id'])[2]) for d in crm.list('opportunities'))
        return {'/tasks': sum(t['late'] for t in tasks), '/crm': blocked, '/step-feedback': new}

    @app.get('/admin',include_in_schema=False)
    def owner_home(request:Request):
        if admin(request) != 'admin':
            raise HTTPException(403,'Нет доступа')
        return FileResponse(Path(__file__).with_name('static')/'owner.html',headers={'Cache-Control':'private, no-store'})

    @app.get('/staff',include_in_schema=False)
    def page(request:Request):
        admin(request)
        return FileResponse(Path(__file__).with_name('static')/'staff.html')

    @app.get('/api/admin/staff')
    def people(request:Request):
        admin(request)
        roles={k:{'name':r['name'],'agent':r['agent']} for k,r in process['roles'].items()}
        if installation_switch.ENABLED:
            roles['foreman']={'name':'Бригадир · только монтаж','agent':None}
        roles[ADMIN_ROLE]={'name':'Администратор (видит все сделки)','agent':None}
        return {'items':[p for p in auth.accounts.list() if installation_switch.ENABLED or 'foreman' not in p['roles']], 'roles':roles}

    @app.get('/api/admin/staff/members')
    def members(request:Request):
        admin(request)
        return {'items':[{'id':m['id'],'name':m.get('name') or m.get('userEmail') or m.get('email') or m['id']} for m in crm.list('workspaceMembers')]}

    @app.post('/api/admin/staff')
    def save(change:StaffChange,request:Request):
        actor = admin(request)
        if not installation_switch.ENABLED and 'foreman' in change.roles:
            raise HTTPException(422,'Роль недоступна')
        if 'foreman' in change.roles and (change.roles!=['foreman'] or (change.active and not change.deal_scope)):
            raise HTTPException(422,'Бригадиру нужна отдельная роль и список объектов')
        if any(role!='foreman' and role not in process['roles'] and role != ADMIN_ROLE for role in change.roles):
            raise HTTPException(422,'Выберите роли процесса')
        login = change.login.strip().lower()
        if login in auth.users and login not in auth._core_logins:
            raise HTTPException(409,'Этот логин используется другим аккаунтом')
        password = temporary_password() if change.issue_password else None
        if change.twenty_member_id and str(change.twenty_member_id) not in {m['id'] for m in crm.list('workspaceMembers')}:
            raise HTTPException(422,'Участник CRM не найден')
        scope = [str(d) for d in change.deal_scope] if change.deal_scope is not None else None
        if scope and not set(scope).issubset({d['id'] for d in crm.list('opportunities')}):
            raise HTTPException(422, 'Сделка не найдена')
        try:
            person = auth.accounts.save(login,change.name,change.roles,actor,active=change.active,
                                        twenty_member_id=str(change.twenty_member_id) if change.twenty_member_id else None,password=password,email=change.email,deal_scope=scope,edit_id=change.edit_id)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        auth.refresh()
        ensure_assignments()
        return {'item':person, **({'temporary_password':password} if password else {})}

    def invite_link(request, token):
        from invites import link
        return link(os.getenv('BRIDGE_PUBLIC_URL') or str(request.base_url), token)

    @app.post('/api/admin/staff/archive')
    def archive(value:Invite,request:Request):
        actor = admin(request)
        login = value.login.strip().lower()
        if login == actor:
            raise HTTPException(422,'Нельзя убрать в архив свою учётную запись')
        try:
            name = auth.accounts.archive(login, actor, engine.store.open_task_ids())
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        auth.refresh()
        return {'login':login,'name':name}

    @app.post('/api/admin/staff/restore')
    def restore(value:Invite,request:Request):
        actor = admin(request)
        try:
            name = auth.accounts.restore(value.login.strip().lower(), actor)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        return {'login':value.login,'name':name}

    @app.post('/api/admin/staff/invite')
    def invite(value:Invite,request:Request):
        actor = admin(request)
        try:
            token = auth.accounts.invite(value.login.strip().lower(), actor)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        return {'link':invite_link(request,token)}

    @app.post('/api/admin/staff/invite-all')
    def invite_all(request:Request):
        actor = admin(request)
        return {'items':[{'login':i['login'],'name':i['name'],'link':invite_link(request,i['token'])}
                         for i in auth.accounts.invite_everyone(actor)]}

    @app.get('/api/admin/staff/history')
    def history(login:str,request:Request):
        admin(request)
        return {'items':auth.accounts.history(login)}

    @app.get('/api/admin/assignments')
    def assignments(request:Request):
        admin(request)
        ensure_assignments()
        items=[]
        for task_id in engine.store.open_task_ids():
            row=engine.store.task_row(task_id)
            if row:
                items.append({'id':task_id,'deal_id':row[1],'role':row[4], 'card':row[5],
                              'assignee':auth.accounts.assignment(task_id)})
        return {'items':items}

    @app.post('/api/admin/assignments/{task_id}')
    def assign(task_id:str,change:Assignment,request:Request):
        actor=admin(request)
        row=engine.store.task_row(task_id)
        if not row or task_id not in engine.store.open_task_ids():
            raise HTTPException(404,'Открытая задача не найдена')
        try:
            # Explicit admin repair only for the recorded owner of an unassigned sales task.
            if row[4] == 'manager' and row[2].startswith('SALES_') and not auth.accounts.assignment(task_id):
                deal = crm.get('opportunities', row[1]) or {}
                if (deal.get('id') == row[1] and deal.get('stage') == row[2]
                        and deal.get('managerLogin') == change.login):
                    auth.accounts.include_created_deal(change.login, row[1], actor)
            person=auth.accounts.assign(task_id,row[1],row[4],change.login,actor)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        if row[4] == 'manager' and row[2].startswith('SALES_'):
            import re
            crm.update('opportunities', row[1], {'managerLogin': person['login']})
            patch = {'assigneeId': person['twenty_member_id']}
            for sibling in engine.store.open_task_ids():
                current = engine.store.task_row(sibling)
                if current and current[1] == row[1] and current[4] == 'manager' and current[2].startswith('SALES_'):
                    auth.accounts.assign(sibling, row[1], 'manager', person['login'], actor)
                    task = crm.get('tasks', sibling) or {}
                    title = re.sub(r'^\[[^\]]*\]\s*', '', task.get('title') or '')
                    crm.update('tasks', sibling, {**patch, **({'title': f"[{person['name']}] {title}"[:200]} if title else {})})
        elif person['twenty_member_id']:
            crm.update('tasks',task_id,{'assigneeId':person['twenty_member_id']})
        engine.store.log(row[1],'assignment',f"{auth.users[actor]['name']} назначил {person['name']} ({change.login}), карточка {row[5]}")
        return {'item':auth.accounts.assignment(task_id)}

    return ensure_assignments
