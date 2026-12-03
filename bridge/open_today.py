"""Explicit admin test action for one scheduled task."""
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from engine import TaskUnavailableError


def configure_open_today(app, engine, lock):
    @app.post('/api/tasks/{task_id}/open-today')
    async def open_today(task_id: str, request: Request):
        if not getattr(request.state, 'user', None):
            raise HTTPException(401, 'Войдите в приложение.')
        if getattr(request.state, 'agents', []) is not None:
            raise HTTPException(403, 'Тестовую дату может менять только администратор.')
        def change():
            with lock:
                try:
                    return engine.open_today(task_id)
                except TaskUnavailableError as exc:
                    raise HTTPException(409, str(exc)) from exc
        return await run_in_threadpool(change)
