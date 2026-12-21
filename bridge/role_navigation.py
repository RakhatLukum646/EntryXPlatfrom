"""One role catalog for the platform; selected views never grant account permissions."""
import time
from urllib.parse import quote
from uuid import UUID
from fastapi import HTTPException

ROLE_COOKIE = 'entryx_role'
SERVICE_LEAD = 'service-lead'
SERVICE_TECH = 'service-technician-'


def is_service(key):
    return key == SERVICE_LEAD or key.startswith(SERVICE_TECH)


class RoleNavigation:
    def __init__(self, auth, core_agents, source):
        self.auth, self.core_agents, self.source = auth, core_agents, source
        self._profiles, self._expires = [], 0

    def profiles(self):
        if time.monotonic() >= self._expires:
            rows = self.source.call('GET', 'profiles', params={'role':'eq.installer', 'select':'id,full_name', 'order':'full_name.asc', 'limit':'100'})
            self._profiles = rows
            self._expires = time.monotonic() + 30
        return self._profiles

    def catalog(self, login):
        user = self.auth.users[login]
        allowed = user.get('agents', [])
        rows = [{**r, 'section':'core', 'url':'/app?agent='+quote(r['key'],safe='')}
                for r in self.core_agents() if allowed is None or r['key'] in allowed]
        if user.get('account_id') and allowed is not None:
            for row in rows:
                row['people'] = [user['name']]
        if allowed is None or user.get('service_role') == 'lead':
            # Администратор — не руководитель сервиса: на карточке роли показываем настоящего руководителя.
            lead = next((u['name'] for u in self.auth.users.values() if u.get('service_role') == 'lead'), None)
            name = lead if allowed is None else user.get('name')
            rows.append({'key':SERVICE_LEAD, 'title':'Сервис', 'section':'service',
                         'people':[name or 'Руководитель'], 'roles':['Руководитель сервиса']})
        if allowed is None:
            try:
                people = self.profiles()
            except HTTPException:
                people = []  # A source outage must not block Core roles or the lead's screen.
            for p in people:
                rows.append({'key':SERVICE_TECH+str(UUID(p['id'])), 'title':'Сервис', 'section':'service',
                             'people':[p.get('full_name') or 'Сервисник'], 'roles':['Сервисник']})
        elif user.get('service_role') == 'technician':
            rows.append({'key':SERVICE_TECH+str(UUID(user['profile_id'])), 'title':'Сервис', 'section':'service',
                         'people':[user['name']], 'roles':['Сервисник']})
        for row in rows:
            row.setdefault('url', '/app?agent='+quote(row['key'],safe=''))
        return rows

    def default(self, login):
        user = self.auth.users[login]
        if user.get('service_role') == 'technician':
            return SERVICE_TECH+str(UUID(user['profile_id']))
        if user.get('service_role') == 'lead':
            return SERVICE_LEAD
        allowed = user.get('agents', [])
        return 'manager' if allowed is None or 'manager' in allowed else next(iter(allowed), '')

    def service_view(self, login, key):
        user = self.auth.users[login]
        admin = user.get('agents', []) is None
        if key == SERVICE_LEAD:
            if not admin and user.get('service_role') != 'lead':
                raise HTTPException(403, 'Эта роль вам недоступна')
            return {'role':'lead', 'profile_id':None, 'display_name':user.get('name') or 'Руководитель'}
        if not key.startswith(SERVICE_TECH):
            raise HTTPException(403, 'Выберите доступную роль сервиса')
        try:
            profile = str(UUID(key[len(SERVICE_TECH):]))
        except ValueError:
            raise HTTPException(403, 'Эта роль вам недоступна') from None
        if not admin:
            if user.get('service_role') != 'technician' or user.get('profile_id') != profile:
                raise HTTPException(403, 'Эта роль вам недоступна')
            name = user['name']
        else:
            person = next((p for p in self.profiles() if p['id'] == profile), None)
            if not person:
                raise HTTPException(403, 'Исполнитель не найден')
            name = person.get('full_name') or 'Сервисник'
        return {'role':'technician', 'profile_id':profile, 'display_name':name}
