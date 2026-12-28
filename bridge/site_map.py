"""«Все ссылки проекта» для админки (правка Юсупа 18.12).

Список строится из маршрутов приложения при каждом запросе: новая страница появляется сама, удалённая пропадает.
Описание и раздел берутся из PAGES; страница без описания всё равно попадает в список, в раздел «Прочее»,
чтобы её было видно и можно было дописать сюда описание.
"""
from fastapi import HTTPException, Request
from starlette.routing import Route

# путь: (раздел, название, кому)
PAGES = {
    "/login": ("Вход", "Вход в платформу", "всем"),
    "/forgot": ("Вход", "Запрос сброса пароля по почте", "всем"),
    "/reset": ("Вход", "Новый пароль по ссылке из письма", "всем"),
    "/invite": ("Вход", "Ссылка-приглашение: своя почта и пароль", "всем"),
    "/admin": ("Управление", "Панель администратора", "admin"),
    "/staff": ("Управление", "Сотрудники, роли и доступы", "admin"),
    "/step-feedback": ("Управление", "Сообщения сотрудников о проблемах", "admin"),
    "/flow-console": ("Управление", "Пульт этапов: ручное управление сделкой", "admin"),
    "/analytics-mcp": ("Управление", "Ключи доступа Claude к аналитике", "admin"),
    "/app": ("Работа", "Главный экран: «Сегодня», чат роли, текущий шаг", "всем"),
    "/": ("Работа", "Трекер для админа: доска сделок по фазам", "всем"),
    "/tasks": ("Работа", "Все открытые задачи и на ком они", "администратор"),
    "/inbox": ("Работа", "Уведомления роли", "всем"),

    "/crm": ("Работа", "CRM: воронка и карточки сделок", "всем"),
    "/sales/calculator": ("Продажи", "Калькулятор сделок и предварительный расчёт", "менеджер, admin"),
    "/sales/register": ("Продажи", "Реестр договоров и реквизиты наших ТОО", "юрист, admin"),
    "/service": ("Сервис", "Заявки и рекламации", "сервис"),
    "/service/business": ("Сервис", "ЖК на гарантии и аналитика сервиса", "руководитель сервиса"),
    "/service/report": ("Сервис", "Фотоотчёт по заявке", "сервис"),
    "/service/crm": ("Сервис", "CRM в разделе сервиса", "сервис"),
    "/analytics": ("Аналитика", "Аналитика: обзор", "admin"),
    "/analytics/people": ("Аналитика", "Люди", "admin"),
    "/analytics/deals": ("Аналитика", "Сделки и деньги", "admin"),
    "/analytics/logistics": ("Аналитика", "Заводы и логистика", "admin"),
    "/analytics/quality": ("Аналитика", "Качество и потери", "admin"),
    "/analytics/service": ("Аналитика", "Сервис", "admin"),
    "/demo": ("Аналитика", "Демо-аналитика на вымышленных данных", "без входа"),
    "/installation": ("Монтаж (на паузе)", "Воронка монтажа", "монтаж"),
    "/service-install-notices": ("Монтаж (на паузе)", "Уведомления и просрочки монтажа", "монтаж"),
}
# Страницы, которые открываются только из карточки с параметрами, служебные адреса и файлы оформления.
HIDDEN = {"/status", "/health", "/context", "/chat", "/sales/workspace", "/document-aliases", "/unloading",
          "/sales/new"}  # /sales/new — только переадресация в чат
ANALYTICS_PAGES = ("people", "deals", "logistics", "quality", "service")
ORDER = ("Управление", "Работа", "Продажи", "Сервис", "Аналитика", "Вход", "Монтаж (на паузе)", "Прочее")


def page_paths(app):
    """Адреса страниц приложения, которые можно открыть без параметров."""
    found = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not isinstance(route, Route) or "GET" not in (route.methods or ()):
            continue
        if path.startswith("/api") or path in HIDDEN or "." in path.rsplit("/", 1)[-1]:
            continue
        if path == "/analytics/{page}":  # один маршрут на пять страниц аналитики
            found += [f"/analytics/{name}" for name in ANALYTICS_PAGES]
        elif "{" not in path:
            found.append(path)
    return list(dict.fromkeys(found))


def site_map(app, public_url=""):
    base = public_url.rstrip("/")
    items = []
    for path in page_paths(app):
        group, title, who = PAGES.get(path, ("Прочее", "Без описания — допишите в bridge/site_map.py", "—"))
        items.append({"path": path, "url": base + path, "group": group, "title": title, "who": who})
    items.sort(key=lambda i: (ORDER.index(i["group"]) if i["group"] in ORDER else len(ORDER), i["path"]))
    return items


def configure_site_map(app, require_admin, public_url=""):
    @app.get("/api/admin/pages")
    def pages(request: Request):
        require_admin(request)
        return {"items": site_map(request.app, public_url)}
