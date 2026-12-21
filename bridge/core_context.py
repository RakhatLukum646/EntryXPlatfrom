"""Request identity also propagates into synchronous view helpers and worker threads."""
from contextvars import ContextVar
identity = ContextVar('entryx_core_identity', default=None)
# Проверки документов рекомендательные: человек видит замечание и может продолжить сам («Всё равно продолжить»).
advisory_ok = ContextVar('entryx_advisory_ok', default=False)


class Advisory(ValueError):
    """Замечание проверки документа: не запрещает шаг, но требует подтверждения человека."""

def task_person(engine,task_id,role):
    from engine import PROCESS
    accounts=getattr(engine,'accounts',None)
    assigned=accounts.assignment(task_id) if accounts else None
    return assigned['name'] if assigned else PROCESS['roles'][role]['person']

def can_see_task(engine, task_id):
    login = identity.get()
    accounts = getattr(engine, 'accounts', None)
    return login is None or accounts is None or accounts.visible(task_id, login)

def can_see_deal(engine, deal_id):
    login, accounts = identity.get(), getattr(engine,'accounts',None)
    return login is None or accounts is None or accounts.visible_deal(deal_id,login)
