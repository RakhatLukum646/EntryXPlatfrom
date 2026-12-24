"""Веб-чат Entryx (/app): страница говорит с агентами Dify через мост.

Ключи агентов (DIFY_KEY_<АГЕНТ>) остаются в мосте, страница их не видит. Ответ агента идёт потоком (SSE),
как в чате Dify. Пользователь Dify у веб-чата свой на каждого агента: web-<агент>.
"""

from __future__ import annotations

import json
import logging
import os
import re
import hashlib
from collections.abc import Iterator

import httpx

from engine import PROCESS

TIMEOUT = httpx.Timeout(180, connect=10)
VOICE_QUERY = 'voice_recording'
LEGACY_VOICE_QUERY = 'Расшифруй речь в приложенной аудиозаписи. Верни только произнесённый текст.'


def transcription_text(value):
    """Treat an echoed service prompt as a failed transcription, never as a user's draft."""
    if not isinstance(value, str) or not value.strip():
        raise SpeechError('Речь не распознана. Попробуйте ещё раз ближе к микрофону.', 422)
    normalized = re.sub(r'[\W_]', '', value).casefold()
    if normalized in {re.sub(r'[\W_]', '', text).casefold() for text in
                      (VOICE_QUERY, LEGACY_VOICE_QUERY, '[НЕРАЗБОРЧИВО]')}:
        raise SpeechError('Речь не распознана. Попробуйте ещё раз ближе к микрофону.', 422)
    if len(value) > 12000:
        raise SpeechError('Результат слишком длинный. Запишите более короткое сообщение.', 422)
    return value.strip()


class SpeechError(ValueError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def audio_to_text(agent: str, audio: bytes, scope: str, login: str) -> str:
    """A dedicated Dify Gemini chatflow transcribes audio; it has no CRM tools."""
    if agent not in PROCESS['agents']:
        raise SpeechError('Эта роль недоступна.', 403)
    key = os.getenv('DIFY_STT_KEY', '')
    if not key:
        raise SpeechError('Сценарий распознавания речи в Dify ещё не настроен.', 503)
    user = 'voice-' + hashlib.sha256(login.encode()).hexdigest()[:16] + '-' + _user(agent, scope)

    def payload(response):
        try:
            data = response.json()
        except ValueError as exc:
            raise SpeechError('Сервис распознавания вернул некорректный ответ.') from exc
        if not isinstance(data, dict):
            raise SpeechError('Сервис распознавания вернул некорректный ответ.')
        if response.is_error:
            if response.status_code == 429 or data.get('code') == 'provider_quota_exceeded':
                raise SpeechError('Лимит распознавания временно исчерпан. Попробуйте позже.', 429)
            if 'high demand' in str(data.get('message', '')).lower():
                raise SpeechError('Gemini сейчас перегружен. Повторите распознавание немного позже.', 503)
            raise SpeechError('Не удалось распознать запись. Проверьте сценарий и модель Gemini в Dify.')
        return data

    try:
        with httpx.Client(base_url=_api(), headers={'Authorization': f'Bearer {key}'},
                          timeout=httpx.Timeout(120, connect=10)) as client:
            uploaded = payload(client.post('/files/upload', files={'file': ('voice.wav', audio, 'audio/wav')}, data={'user': user}))
            file_id = uploaded.get('id')
            if not isinstance(file_id, str) or not file_id:
                raise SpeechError('Не удалось загрузить запись для распознавания.')
            result = payload(client.post('/chat-messages', json={
                'inputs': {}, 'query': VOICE_QUERY,
                'response_mode': 'blocking', 'user': user, 'auto_generate_name': False,
                'files': [{'type': 'audio', 'transfer_method': 'local_file', 'upload_file_id': file_id}],
            }))
    except httpx.TimeoutException as exc:
        raise SpeechError('Dify не успел распознать запись. Попробуйте более короткое сообщение.', 504) from exc
    except httpx.HTTPError as exc:
        raise SpeechError('Сервис распознавания временно недоступен.', 502) from exc
    return transcription_text(result.get('answer'))


def _api() -> str:
    return os.getenv("DIFY_API", "http://localhost/v1").rstrip("/")


def _key(agent: str) -> str:
    if agent not in PROCESS["agents"]:
        raise KeyError(f"нет агента {agent}")
    key = os.getenv(f"DIFY_KEY_{agent.upper()}")
    if not key:
        raise KeyError(f"нет ключа DIFY_KEY_{agent.upper()} в bridge/.env")
    return key


def _user(agent: str, scope: str = "") -> str:
    """Пользователь Dify веб-чата: свой на агента, а у чата сделки — ещё и на сделку (scope = первые 8 знаков id)."""
    scope = re.sub(r"[^0-9a-zA-Z-]", "", scope)[:12]
    from core_context import identity
    import hashlib
    login=identity.get()
    owner='-'+hashlib.sha256(login.encode()).hexdigest()[:16] if login else ''
    return f"web-{agent}" + owner + (f"-{scope}" if scope else "")


def available(agent: str) -> bool:
    """Есть ли у роли ассистент в Dify (модель, которая отвечает, когда правила не подошли)."""
    try:
        _key(agent)
    except KeyError:
        return False
    return True


def sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def agents() -> list[dict]:
    return [
        {"key": k, "title": a["title"], "people": [PROCESS["roles"][r]["person"] for r in a["roles"]],
         "roles": [PROCESS["roles"][r]["name"] for r in a["roles"]]}
        for k, a in PROCESS["agents"].items()
    ]


def stream(agent: str, query: str, conversation_id: str = "", scope: str = "", access: str = "") -> Iterator[str]:
    """Пересылает поток Dify как есть (строки data: {...}). Чужой или удалённый разговор — начинаем новый."""
    try:
        key = _key(agent)
    except KeyError as exc:
        yield sse({"event": "error", "message": str(exc)})
        return
    for conv in ([conversation_id, ""] if conversation_id else [""]):
        body = {"inputs": {'access':access} if access else {}, "query": query, "response_mode": "streaming", "user": _user(agent, scope), "conversation_id": conv}
        try:
            with httpx.stream("POST", f"{_api()}/chat-messages", headers={"Authorization": f"Bearer {key}"},
                              json=body, timeout=TIMEOUT) as r:
                if r.status_code == 404 and conv:
                    continue  # разговор не найден — повторяем без него
                if r.status_code >= 400:
                    r.read()
                    yield sse({"event": "error", "message": f"Dify {r.status_code}: {r.text[:300]}"})
                    return
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        yield line + "\n\n"
                return
        except httpx.HTTPError as exc:
            yield sse({"event": "error", "message": f"Dify недоступен: {exc}"})
            return


def history(agent: str, conversation_id: str = "", scope: str = "") -> dict:
    """Приветствие агента и сообщения разговора. Без id — последний разговор веб-чата этого агента; «new» — пустой."""
    key = _key(agent)
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(base_url=_api(), headers=headers, timeout=30) as c:
        params = c.get("/parameters").json()
        out = {"opening": params.get("opening_statement") or "", "conversation_id": "", "messages": []}
        if conversation_id == "new":
            return out
        if not conversation_id:
            convs = c.get("/conversations", params={"user": _user(agent, scope), "limit": 1}).json().get("data") or []
            if not convs:
                return out
            conversation_id = convs[0]["id"]
        r = c.get("/messages", params={"user": _user(agent, scope), "conversation_id": conversation_id, "limit": 100})
        if r.status_code >= 400:
            return out
        out["conversation_id"] = conversation_id
        out["messages"] = [
            {"query": m.get("query") or "", "answer": m.get("answer") or "", "at": m.get("created_at")}
            for m in r.json().get("data") or []
        ]
        return out


def answer_text(stream: Iterator[str]) -> str:
    """Поток модели одной строкой: окно агента в CRM не показывает ответ по частям."""
    answer = ""
    for line in stream:
        try:
            event = json.loads(line.removeprefix("data:").strip())
        except ValueError:
            continue
        kind = event.get("event")
        if kind in {"message", "agent_message"}:
            answer += event.get("answer") or ""
        elif kind == "message_replace":
            answer = event.get("answer") or ""
        elif kind == "error":
            logging.getLogger("bridge").warning("crm agent model: %s", event.get("message"))
            return "Модель сейчас не ответила. Повторите вопрос чуть позже."
    return plain_text(re.sub(r"<think>.*?(</think>|$)", "", answer, flags=re.S))


def plain_text(answer: str) -> str:
    """Разметка телефонного чата (кнопки, ссылки, жирный) в окне CRM не рисуется — убираем её."""
    answer = re.sub(r"""<button\b(?:"[^"]*"|'[^']*'|[^>"'])*>.*?</button>""", "", answer, flags=re.S)
    answer = re.sub(r"(?m)^[ \t]*\[[^\]\n]*\]\([^)\n]*\)[ \t]*$", "", answer)
    answer = re.sub(r"\[([^\]\n]*)\]\([^)\n]*\)", r"\1", answer)
    answer = re.sub(r"\*\*(.+?)\*\*", r"\1", answer)
    answer = re.sub(r"(?m)^#{1,6}[ \t]+", "", answer)
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", re.sub(r"(?m)[ \t]+$", "", answer)).strip()
