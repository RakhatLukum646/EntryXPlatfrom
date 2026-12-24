"""Окно агента в CRM: вопрос, на который нет правила, уходит модели."""
import webchat


def test_model_stream_becomes_one_answer():
    stream = [webchat.sse({"event": "message", "answer": "<think>считаю</think>Это "}),
              webchat.sse({"event": "agent_message", "answer": "ЖК «Элит 600»."}),
              webchat.sse({"event": "message_end"}), "data: \n\n"]
    assert webchat.answer_text(iter(stream)) == "Это ЖК «Элит 600»."


def test_model_error_is_said_plainly():
    assert "не ответила" in webchat.answer_text(iter([webchat.sse({"event": "error", "message": "Dify 500"})]))
