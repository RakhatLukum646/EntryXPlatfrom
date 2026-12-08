"""Service identities are server-side accounts, never a role selected in the URL."""
from uuid import UUID
from fastapi import HTTPException


def identity(request, auth=None):
    login = getattr(request.state, 'user', None)
    if not login:
        raise HTTPException(403, 'Войдите в сервис')
    user = auth.users.get(login, {}) if auth else {}
    view = getattr(request.state, 'service_view', None)
    role = (view['role'] if view else None) or user.get('service_role') or getattr(request.state, 'service_role', None)
    profile = (view.get('profile_id') if view else None) or user.get('profile_id') or getattr(request.state, 'service_profile_id', None)
    if getattr(request.state, 'agents', []) is None and not role:
        role = 'lead'
    if role not in {'lead', 'technician'}:
        raise HTTPException(403, 'Раздел доступен сотрудникам сервиса')
    if role == 'technician':
        try:
            profile = str(UUID(str(profile)))
        except ValueError:
            raise HTTPException(403, 'Кабинет сервисника не привязан к исполнителю') from None
    return {'login': login, 'name': user.get('name') or getattr(request.state, 'service_name', login),
            'role': role, 'profile_id': profile, 'display_name': view['display_name'] if view else user.get('name', login)}


def require_lead(person):
    if person['role'] != 'lead':
        raise HTTPException(403, 'Действие доступно руководителю сервиса')


def require_request(person, workflow, request_id):
    if person['role'] == 'technician':
        visit = workflow.get(request_id)
        if not visit or visit.get('assignee_id') != person['profile_id']:
            raise HTTPException(404, 'Заявка не найдена')
