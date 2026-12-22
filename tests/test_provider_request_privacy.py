from __future__ import annotations

import json
from types import SimpleNamespace

import ai_functions

PERSONAL_PDF_NAME = "Jane_Doe_tax_return_2025.pdf"
PERSONAL_CSV_NAME = "patients-jane-doe.csv"
TINY_PDF_B64 = "JVBERi0xLjQK"


class _FakeStream:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def __iter__(self):
        return iter([SimpleNamespace(type="response.output_text.delta", delta="hello world")])

    def until_done(self):
        return None

    def get_final_response(self):
        return SimpleNamespace(id="resp_test", status="completed", usage=None, output=[])


class _RecordingResponses:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def stream(self, **kwargs):
        self.calls.append(("stream", kwargs))
        return _FakeStream()

    def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return SimpleNamespace(output_text="ok", output=[], usage=None, id="resp_test", status="completed")


def _install_recording_client(monkeypatch) -> _RecordingResponses:
    responses = _RecordingResponses()
    client = SimpleNamespace(responses=responses)
    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: client)
    return responses


def _pdf_part(name: str) -> dict:
    return {"type": "input_pdf", "base64": TINY_PDF_B64, "file_name": name}


def test_openai_stream_disables_storage_and_hides_pdf_names(monkeypatch):
    responses = _install_recording_client(monkeypatch)

    list(
        ai_functions.stream_ai_response(
            [
                {"type": "input_text", "text": "Summarize these."},
                _pdf_part(PERSONAL_PDF_NAME),
                _pdf_part("Bank statement - Jane Doe.pdf"),
            ],
            "gpt-6.2-sol",
            None,
        )
    )

    (kind, kwargs), = responses.calls
    assert kind == "stream"
    assert kwargs["store"] is False
    user_content = kwargs["input"][-1]["content"]
    file_names = [part["filename"] for part in user_content if part.get("type") == "input_file"]
    assert file_names == ["document-1.pdf", "document-2.pdf"]
    assert "Jane" not in json.dumps(kwargs)


def test_xai_stream_disables_storage_and_drops_passthrough_names(monkeypatch):
    responses = _install_recording_client(monkeypatch)

    list(
        ai_functions.stream_ai_response(
            [
                {"type": "input_text", "text": "What is in this file?"},
                {"type": "input_csv", "text": "a,b", "file_name": PERSONAL_CSV_NAME, "row_count": 1},
            ],
            "grok-4.3",
            None,
        )
    )

    (kind, kwargs), = responses.calls
    assert kind == "stream"
    assert kwargs["store"] is False
    assert PERSONAL_CSV_NAME not in json.dumps(kwargs)


def test_openai_create_disables_storage_for_text_and_multimodal_input(monkeypatch):
    responses = _install_recording_client(monkeypatch)

    ai_functions.get_ai_response(
        "gpt-6.2-sol",
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}],
    )
    ai_functions.get_ai_response(
        "gpt-6.2-sol",
        [{"role": "user", "content": [{"type": "input_text", "text": "read"}, _pdf_part(PERSONAL_PDF_NAME)]}],
    )

    (text_kind, text_kwargs), (multimodal_kind, multimodal_kwargs) = responses.calls
    assert (text_kind, multimodal_kind) == ("create", "create")
    assert text_kwargs["store"] is False
    assert multimodal_kwargs["store"] is False
    file_parts = [
        part
        for message in multimodal_kwargs["input"]
        for part in message["content"]
        if isinstance(part, dict) and part.get("type") == "input_file"
    ]
    assert [part["filename"] for part in file_parts] == ["document-1.pdf"]
    assert "Jane" not in json.dumps(multimodal_kwargs)


def test_xai_create_disables_storage(monkeypatch):
    responses = _install_recording_client(monkeypatch)

    ai_functions.get_ai_response(
        "grok-4.3",
        [{"role": "user", "content": [{"type": "input_text", "text": "hi"}, {"type": "input_csv", "text": "a", "file_name": PERSONAL_CSV_NAME}]}],
    )

    (kind, kwargs), = responses.calls
    assert kind == "create"
    assert kwargs["store"] is False
    assert PERSONAL_CSV_NAME not in json.dumps(kwargs)


def test_anthropic_and_google_privacy_and_local_xai_token_count(monkeypatch):
    captured_anthropic = {}

    class _FakeAnthropicStream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @property
        def text_stream(self):
            return iter(["hello"])

    class _FakeAnthropicMessages:
        def stream(self, **kwargs):
            captured_anthropic["kwargs"] = kwargs
            return _FakeAnthropicStream()

    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test-key")
    monkeypatch.setattr(
        ai_functions,
        "create_secure_anthropic_client",
        lambda **kwargs: SimpleNamespace(messages=_FakeAnthropicMessages()),
    )

    out = list(
        ai_functions.stream_ai_response(
            "Summarize this",
            "claude-sonnet-5-5",
            None,
            ["web_search"],
            None,
            None,
            "req-anthropic-1",
            reasoning={"effort": "high"},
        )
    )
    assert out == [["hello"]]
    ak = captured_anthropic["kwargs"]
    assert ak["thinking"] == {"type": "adaptive"}
    assert ak["output_config"] == {"effort": "high"}
    assert ak["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
    assert isinstance(ak["system"], str) and ak["system"]

    captured_google = {}

    class _FakeGoogleStreamResp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"thought","thought":true},{"text":"visible"}]}}]}\r\n\r\n'

    class _FakeGoogleClient:
        def stream(self, method, url, json=None, headers=None, timeout=None):
            captured_google["url"] = url
            captured_google["headers"] = headers
            captured_google["json"] = json
            return _FakeGoogleStreamResp()

    monkeypatch.setenv("GOOGLE_API_KEY", "google-secret-key")
    monkeypatch.setitem(ai_functions.models["gemini-4-neon"], "api_key", "google-secret-key")
    monkeypatch.setattr(ai_functions, "ai_httpx", _FakeGoogleClient())

    gout = list(
        ai_functions.stream_ai_response(
            "Hello Google",
            "gemini-4-neon",
            None,
            None,
            None,
            None,
            "req-google-1",
            reasoning={"effort": "medium"},
        )
    )
    assert gout == [["visible"]]
    assert "google-secret-key" not in captured_google["url"]
    assert captured_google["headers"]["x-goog-api-key"] == "google-secret-key"
    assert "systemInstruction" in captured_google["json"]
    assert captured_google["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}

    assert ai_functions.count_tokens("hello world", "grok-4.3") > 0


def test_verified_only_policy_prevents_provider_egress(monkeypatch):
    import pytest

    responses = _install_recording_client(monkeypatch)
    for value in ("true", "1", "invalid", ""):
        monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", value)
        with pytest.raises(RuntimeError, match="Client-verified"):
            list(ai_functions.stream_ai_response("synthetic", "gpt-6.2-sol", None))
        with pytest.raises(RuntimeError, match="Client-verified"):
            ai_functions.get_ai_response("gpt-6.2-sol", [])
    assert not responses.calls
