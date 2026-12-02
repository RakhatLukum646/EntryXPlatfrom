"""Bounded WAV input for Dify STT. No audio is persisted or sent to chat automatically."""
import asyncio
from array import array
import io
import sys
import wave

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from webchat import SpeechError

MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_SECONDS = 120


def validate_audio(data):
    if not data:
        raise HTTPException(422, 'Запись пустая.')
    try:
        with wave.open(io.BytesIO(data), 'rb') as audio:
            rate, frames, channels, width = audio.getframerate(), audio.getnframes(), audio.getnchannels(), audio.getsampwidth()
            if audio.getcomptype() != 'NONE' or channels != 1 or width != 2 or rate != 16000:
                raise HTTPException(415, 'Нужен WAV PCM: моно, 16 бит, 16 кГц.')
            if frames <= 0:
                raise HTTPException(422, 'Запись пустая.')
            if frames / rate > MAX_AUDIO_SECONDS:
                raise HTTPException(413, 'Длительность записи — не больше 2 минут.')
            samples = audio.readframes(frames)
            if len(samples) != frames * channels * width:
                raise HTTPException(422, 'Запись повреждена. Попробуйте записать заново.')
            pcm = array('h', samples)
            if sys.byteorder != 'little':
                pcm.byteswap()
            if max((abs(value) for value in pcm), default=0) < 64:
                raise HTTPException(422, 'Запись слишком тихая или пустая. Попробуйте ближе к микрофону.')
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        raise HTTPException(415, 'Не удалось прочитать аудиозапись WAV.') from exc


def configure_voice(app, transcribe, agents):
    slots = asyncio.Semaphore(2)

    @app.post('/api/audio-to-text')
    async def audio_to_text(request: Request, agent: str, scope: str = ''):
        login = getattr(request.state, 'user', None)
        if not login:
            raise HTTPException(401, 'Войдите в приложение.')
        allowed = getattr(request.state, 'agents', None)
        if agent not in agents or (allowed is not None and agent not in allowed):
            raise HTTPException(403, 'Эта роль вам недоступна.')
        if request.headers.get('content-type', '').split(';')[0].lower().strip() not in ('audio/wav', 'audio/x-wav'):
            raise HTTPException(415, 'Нужна аудиозапись WAV.')
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_AUDIO_BYTES:
                raise HTTPException(413, 'Запись слишком большая. Лимит — 8 МБ.')
            chunks.append(chunk)
        data = b''.join(chunks)
        validate_audio(data)
        async with slots:
            try:
                text = await run_in_threadpool(transcribe, agent, data, scope[:12], login)
            except SpeechError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        return {'text': text}
