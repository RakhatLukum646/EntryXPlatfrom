"""Request identity also propagates into synchronous view helpers and worker threads."""
from contextvars import ContextVar
# Separate from access filtering: administrators also have a real author identity.
task_actor = ContextVar("entryx_task_actor", default=None)
identity = ContextVar('entryx_core_identity', default=None)
# Проверки документов рекомендательные: человек видит замечание и может продолжить сам («Всё равно продолжить»).
advisory_ok = ContextVar('entryx_advisory_ok', default=False)
signature_reviewed = ContextVar('entryx_signature_reviewed', default=False)


class SignatureReview(ValueError):
    """Automatic verification could not confirm the signatures."""


class Advisory(ValueError):
    """Замечание проверки документа: не запрещает шаг, но требует подтверждения человека."""

def task_person(engine,task_id,role):
    from engine import PROCESS
    accounts=getattr(engine,'accounts',None)
    assigned=accounts.assignment(task_id) if accounts else None
    if assigned:
        return assigned['name']
    return 'Не назначен' if accounts else PROCESS['roles'][role]['person']

def can_see_task(engine, task_id):
    login = identity.get()
    accounts = getattr(engine, 'accounts', None)
    return login is None or accounts is None or accounts.visible(task_id, login)

def can_see_deal(engine, deal_id):
    login, accounts = identity.get(), getattr(engine,'accounts',None)
    if login is None or accounts is None:
        return True
    return account_can_see_deal(engine, accounts, deal_id, login)


def account_can_see_deal(engine, accounts, deal_id, login):
    if not accounts.visible_deal(deal_id, login):
        return False
    stage, _, _ = engine.store.deal(deal_id)
    if stage and stage.startswith('SALES_'):
        deal = engine.crm.get('opportunities', deal_id) or {}
        if deal.get('managerLogin') and deal['managerLogin'] != login:
            manager = accounts.resolve('manager', deal)
            if not manager or manager['login'] != login:
                return accounts.visible_deal(deal_id, login, include_manager=False)
    return True
