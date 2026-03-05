import json
import os
import types
import unittest
from unittest.mock import patch

import ai_functions


class FakeResponsesStream:
    def __init__(self, events):
        self._events = events

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def __iter__(self):
        return iter(self._events)

    def until_done(self):
        return None


class FakeResponses:
    def __init__(self, events):
        self._events = events

    def stream(self, **_kwargs):
        return FakeResponsesStream(self._events)


class FakeOpenAIClient:
    def __init__(self, events):
        self.responses = FakeResponses(events)


class FakeAnthropicStream:
    def __init__(self, deltas):
        self.text_stream = deltas

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeAnthropicClient:
    def __init__(self, deltas):
        self._deltas = deltas

    def _stream(self, **_kwargs):
        return FakeAnthropicStream(self._deltas)

    @property
    def messages(self):
        return types.SimpleNamespace(stream=self._stream)


class FakeHTTPXStream:
    def __init__(self, events_bytes):
        self._events_bytes = events_bytes
        self.status_code = 200
        self.text = ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    def iter_bytes(self):
        for chunk in self._events_bytes:
            yield chunk


class FakeHTTPXClient:
    def __init__(self, events_bytes):
        self._events_bytes = events_bytes

    def stream(self, *_args, **_kwargs):
        return FakeHTTPXStream(self._events_bytes)


def _gemini_event_bytes(text: str) -> bytes:
    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": text}],
                }
            }
        ]
    }
    return f"data: {json.dumps(payload)}\n\n".encode("utf-8")


class TestStreamingSmoothness(unittest.TestCase):
    def _first_chunk(self, gen):
        for chunk in gen:
            if chunk:
                return chunk
        return None

    def _assert_eager_first_chunk(self, gen):
        first = self._first_chunk(gen)
        self.assertIsNotNone(first)
        self.assertEqual(first, ["Hello"])

    def test_openai_eager_first_chunk(self):
        events = [
            types.SimpleNamespace(type="response.output_text.delta", delta="Hello "),
            types.SimpleNamespace(type="response.output_text.delta", delta="world"),
        ]
        fake_openai = FakeOpenAIClient(events)
        env = {"STREAM_MIN_BUFFER_CHARS": "32", "STREAM_FLUSH_MS": "0", "STREAM_EAGER_FIRST_CHUNK": "1"}
        with patch.dict(os.environ, env, clear=False):
            with patch("ai_functions.create_secure_openai_client", return_value=fake_openai):
                gen = ai_functions.stream_ai_response("Hello world", "gpt-5.2", None)
                self._assert_eager_first_chunk(gen)

    def test_xai_eager_first_chunk(self):
        events = [
            types.SimpleNamespace(type="response.output_text.delta", delta="Hello "),
            types.SimpleNamespace(type="response.output_text.delta", delta="world"),
        ]
        fake_openai = FakeOpenAIClient(events)
        env = {"STREAM_MIN_BUFFER_CHARS": "32", "STREAM_FLUSH_MS": "0", "STREAM_EAGER_FIRST_CHUNK": "1"}
        with patch.dict(os.environ, env, clear=False):
            with patch("ai_functions.create_secure_openai_client", return_value=fake_openai):
                gen = ai_functions.stream_ai_response("Hello world", "grok-4-1-fast-reasoning", None)
                self._assert_eager_first_chunk(gen)

    def test_anthropic_eager_first_chunk(self):
        fake_anthropic = FakeAnthropicClient(["Hello ", "world"])
        env = {"STREAM_MIN_BUFFER_CHARS": "32", "STREAM_FLUSH_MS": "0", "STREAM_EAGER_FIRST_CHUNK": "1"}
        with patch.dict(os.environ, env, clear=False):
            with patch("ai_functions.create_secure_openai_client", return_value=object()):
                with patch("ai_functions.create_secure_anthropic_client", return_value=fake_anthropic):
                    gen = ai_functions.stream_ai_response("Hello world", "claude-sonnet-4-6", None)
                    self._assert_eager_first_chunk(gen)

    def test_gemini_eager_first_chunk(self):
        events_bytes = [
            _gemini_event_bytes("Hello "),
            _gemini_event_bytes("Hello world"),
        ]
        fake_httpx = FakeHTTPXClient(events_bytes)
        env = {"STREAM_MIN_BUFFER_CHARS": "32", "STREAM_FLUSH_MS": "0", "STREAM_EAGER_FIRST_CHUNK": "1"}
        with patch.dict(os.environ, env, clear=False):
            with patch("ai_functions.create_secure_openai_client", return_value=object()):
                with patch.object(ai_functions, "ai_httpx", fake_httpx):
                    gen = ai_functions.stream_ai_response("Hello world", "gemini-3.1-pro-preview", None)
                    self._assert_eager_first_chunk(gen)
