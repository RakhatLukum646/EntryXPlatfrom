"""Voice is transcribed by an isolated Dify app and returned for review, never executed."""
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from voice import configure_voice, validate_audio, MAX_AUDIO_BYTES
from webchat import audio_to_text, SpeechError, transcription_text, LEGACY_VOICE_QUERY, VOICE_QUERY


def wav(seconds=1, rate=16000, silent=False):
    output = io.BytesIO()
    with wave.open(output, 'wb') as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
        f.writeframes((b'\0\0' if silent else b'\0\x01') * int(seconds * rate))
    return output.getvalue()


class VoiceInputTests(unittest.TestCase):
    def test_service_instructions_and_no_speech_never_become_a_draft(self):
        for value in (None, '', '[НЕРАЗБОРЧИВО]', VOICE_QUERY, LEGACY_VOICE_QUERY,
                      '\n«' + LEGACY_VOICE_QUERY.upper() + '»\n'):
            with self.subTest(value=value), self.assertRaises(SpeechError) as caught:
                transcription_text(value)
            self.assertEqual(caught.exception.status, 422)
        self.assertEqual(transcription_text('  Покажи мои задачи на сегодня. '), 'Покажи мои задачи на сегодня.')

    def setUp(self):
        self.calls = []
        app = FastAPI()
        @app.middleware('http')
        async def identity(request, call_next):
            request.state.user = request.headers.get('x-test-user')
            request.state.agents = ['manager']
            return await call_next(request)
        def transcribe(*args):
            self.calls.append(args)
            return 'Покажи задачи на сегодня.'
        configure_voice(app, transcribe, {'manager': {}, 'zakupka': {}})
        self.client = TestClient(app)
        self.headers = {'x-test-user': 'employee', 'Content-Type': 'audio/wav'}

    def post(self, data=None, **kw):
        return self.client.post('/api/audio-to-text?agent=manager&scope=deal1234', content=wav() if data is None else data,
                                headers=kw.pop('headers', self.headers), **kw)

    def test_valid_recording_returns_only_text_and_forwards_owner_and_scope(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'text': 'Покажи задачи на сегодня.'})
        self.assertEqual(self.calls[0], ('manager', wav(), 'deal1234', 'employee'))

    def test_requires_login_and_allowed_agent(self):
        self.assertEqual(self.post(headers={'Content-Type':'audio/wav'}).status_code, 401)
        self.assertEqual(self.client.post('/api/audio-to-text?agent=zakupka', content=wav(), headers=self.headers).status_code, 403)
        self.assertEqual(self.client.post('/api/audio-to-text?agent=unknown', content=wav(), headers=self.headers).status_code, 403)
        self.assertEqual(self.calls, [])

    def test_rejects_non_audio_empty_truncated_and_excess_duration(self):
        self.assertEqual(self.post(headers={**self.headers, 'Content-Type':'text/plain'}).status_code, 415)
        self.assertEqual(self.post(b'').status_code, 422)
        self.assertEqual(self.post(b'not a wave').status_code, 415)
        self.assertEqual(self.post(wav()[:-20]).status_code, 422)
        self.assertEqual(self.post(wav(121)).status_code, 413)
        self.assertEqual(self.post(wav(rate=8000)).status_code, 415)
        self.assertEqual(self.post(wav(silent=True)).status_code, 422)
        self.assertEqual(self.post(b'x' * (MAX_AUDIO_BYTES+1)).status_code, 413)
        self.assertEqual(self.calls, [])

    def test_dify_flow_uses_dedicated_key_and_audio_not_role_agent(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertEqual(request.headers['authorization'], 'Bearer test-transcription-app-key')
            if request.url.path.endswith('/files/upload'):
                self.assertIn(b'filename="voice.wav"', request.content)
                self.assertIn(b'RIFF', request.content)
                self.assertNotIn(b'employee@example.com', request.content)
                return httpx.Response(201, json={'id':'uploaded-recording'})
            import json
            body = json.loads(request.content)
            self.assertEqual(body['query'], VOICE_QUERY)
            self.assertEqual(body['files'], [{'type':'audio','transfer_method':'local_file','upload_file_id':'uploaded-recording'}])
            self.assertEqual(body['response_mode'], 'blocking')
            self.assertNotIn('conversation_id', body)
            return httpx.Response(200, json={'answer':'  Покажи мои задачи.  '})
        client = httpx.Client
        with patch.dict(os.environ, {'DIFY_STT_KEY':'test-transcription-app-key','DIFY_API':'http://dify.test/v1'}), patch('webchat.httpx.Client', side_effect=lambda **kw: client(transport=httpx.MockTransport(handler), **kw)):
            self.assertEqual(audio_to_text('manager', wav(), 'deal1234', 'employee@example.com'), 'Покажи мои задачи.')
        self.assertEqual(len(seen), 2)

    def test_missing_config_and_upstream_errors_are_safe(self):
        with patch.dict(os.environ, {'DIFY_STT_KEY':''}):
            with self.assertRaises(SpeechError) as caught: audio_to_text('manager', wav(), '', 'employee')
            self.assertEqual(caught.exception.status, 503)
        client = httpx.Client
        def check(response, expected_status):
            with patch.dict(os.environ, {'DIFY_STT_KEY':'test-key','DIFY_API':'http://dify.test/v1'}), patch('webchat.httpx.Client', side_effect=lambda **kw: client(transport=httpx.MockTransport(lambda r: response(r)), **kw)):
                with self.assertRaises(SpeechError) as caught: audio_to_text('manager', wav(), '', 'employee')
                self.assertEqual(caught.exception.status, expected_status)
                self.assertNotIn('private-provider-key', str(caught.exception))
        check(lambda r: httpx.Response(400, json={'message':'private-provider-key'}), 502)
        check(lambda r: httpx.Response(429, json={'code':'provider_quota_exceeded'}), 429)
        check(lambda r: httpx.Response(200, text='not json'), 502)
        check(lambda r: httpx.Response(200, json={'id':'file'}) if r.url.path.endswith('upload') else httpx.Response(200, json={'answer':'[НЕРАЗБОРЧИВО]'}), 422)


if __name__ == '__main__':
    unittest.main()
