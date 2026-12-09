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
            "gpt-5.5",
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
            "grok-4-1-fast-reasoning",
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
        "gpt-5.5",
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}],
    )
    ai_functions.get_ai_response(
        "gpt-5.5",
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
        "grok-4-1-fast-reasoning",
        [{"role": "user", "content": [{"type": "input_text", "text": "hi"}, {"type": "input_csv", "text": "a", "file_name": PERSONAL_CSV_NAME}]}],
    )

    (kind, kwargs), = responses.calls
    assert kind == "create"
    assert kwargs["store"] is False
    assert PERSONAL_CSV_NAME not in json.dumps(kwargs)
