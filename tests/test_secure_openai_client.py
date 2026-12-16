from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import openai
import pytest

import ai_functions
import secure_anthropic_client as sac
import secure_openai_client as soc


def test_build_openai_timeout_uses_long_reasoning_defaults(monkeypatch):
    for env_name in (
        "OPENAI_CONNECT_TIMEOUT_S",
        "OPENAI_READ_TIMEOUT_S",
        "OPENAI_WRITE_TIMEOUT_S",
        "OPENAI_POOL_TIMEOUT_S",
    ):
        monkeypatch.delenv(env_name, raising=False)

    timeout = soc.build_openai_timeout()

    assert timeout.connect == soc.DEFAULT_OPENAI_CONNECT_TIMEOUT_S
    assert timeout.read == soc.DEFAULT_OPENAI_READ_TIMEOUT_S
    assert timeout.write == soc.DEFAULT_OPENAI_WRITE_TIMEOUT_S
    assert timeout.pool == soc.DEFAULT_OPENAI_POOL_TIMEOUT_S


def test_build_openai_timeout_honors_valid_env_overrides(monkeypatch):
    monkeypatch.setenv("OPENAI_CONNECT_TIMEOUT_S", "11")
    monkeypatch.setenv("OPENAI_READ_TIMEOUT_S", "601")
    monkeypatch.setenv("OPENAI_WRITE_TIMEOUT_S", "121")
    monkeypatch.setenv("OPENAI_POOL_TIMEOUT_S", "61")

    timeout = soc.build_openai_timeout()

    assert timeout.connect == 11.0
    assert timeout.read == 601.0
    assert timeout.write == 121.0
    assert timeout.pool == 61.0


def test_stream_ai_response_logs_openai_provider_status_and_body(monkeypatch):
    logged_events = []

    class FakeProviderError(Exception):
        def __init__(self):
            super().__init__("unsupported reasoning effort")
            self.status_code = 400
            self.request_id = "openai_req_123"
            self.body = {
                "error": {
                    "message": "Unsupported reasoning effort: xhigh",
                    "type": "invalid_request_error",
                    "code": "unsupported_value",
                    "param": "reasoning.effort",
                }
            }

    class FakeResponses:
        def stream(self, **kwargs):
            raise FakeProviderError()

    class FakeClient:
        responses = FakeResponses()

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    with pytest.raises(FakeProviderError):
        list(
            ai_functions.stream_ai_response(
                "hello",
                "gpt-5.5",
                None,
                None,
                None,
                None,
                "req-openai-provider-error",
                reasoning={"effort": "xhigh"},
            )
        )

    provider_event = next(
        item for item in logged_events if item["event"] == "openai.responses.error"
    )
    assert provider_event["level"] == "ERROR"
    assert provider_event["payload"]["request_id"] == "req-openai-provider-error"
    assert provider_event["payload"]["model_id"] == "gpt-6.3-astra"
    assert provider_event["payload"]["reasoning_effort"] == "xhigh"
    assert provider_event["payload"]["upstream_status"] == 400
    assert provider_event["payload"]["upstream_request_id"] == "openai_req_123"
    assert provider_event["payload"]["upstream_error"] == {
        "message": "Unsupported reasoning effort: xhigh",
        "type": "invalid_request_error",
        "code": "unsupported_value",
        "param": "reasoning.effort",
    }



def test_secure_httpx_client_logs_proxy_resolution(monkeypatch):
    logged_events = []

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.internal:3128")
    monkeypatch.setattr(
        soc,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    client = soc.SecureHTTPXClient()
    client.close()

    proxy_event = next(item for item in logged_events if item["event"] == "ai.proxy.configured")
    assert proxy_event["payload"]["proxy"] == "http://proxy.internal:3128"
    assert proxy_event["payload"]["source"] == "env:HTTPS_PROXY"


def test_stream_ai_response_logs_openai_stream_lifecycle(monkeypatch):
    logged_events = []

    class FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            return iter([SimpleNamespace(type="response.output_text.delta", delta="hello world")])

        def until_done(self):
            return None

        def get_final_response(self):
            return SimpleNamespace(
                id="resp_123",
                status="completed",
                usage={
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "total_tokens": 30,
                    "output_tokens_details": {"reasoning_tokens": 7},
                },
                output=[{"type": "message"}],
            )

    class FakeResponses:
        def stream(self, **kwargs):
            return FakeStream()

    class FakeClient:
        responses = FakeResponses()

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    chunks = list(
        ai_functions.stream_ai_response(
            "hello",
            "gpt-5.5",
            None,
            None,
            None,
            None,
            "req-stream",
            reasoning={"effort": "medium"},
        )
    )

    assert chunks
    start_event = next(item for item in logged_events if item["event"] == "openai.responses.start")
    assert start_event["payload"]["operation"] == "stream"
    assert start_event["payload"]["request_id"] == "req-stream"
    assert start_event["payload"]["reasoning_effort"] == "medium"

    first_delta_event = next(item for item in logged_events if item["event"] == "openai.responses.first_delta")
    assert first_delta_event["payload"]["request_id"] == "req-stream"
    assert first_delta_event["payload"]["delta_chars"] == len("hello world")

    complete_event = next(item for item in logged_events if item["event"] == "openai.responses.complete")
    assert complete_event["payload"]["request_id"] == "req-stream"
    assert complete_event["payload"]["response_id"] == "resp_123"
    assert complete_event["payload"]["usage"]["reasoning_tokens"] == 7


def test_stream_ai_response_retries_pre_first_token_disconnect_once(monkeypatch):
    logged_events = []

    class FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            return iter([SimpleNamespace(type="response.output_text.delta", delta="hello world")])

        def until_done(self):
            return None

        def get_final_response(self):
            return SimpleNamespace(
                id="resp_retry_ok",
                status="completed",
                usage={"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
                output=[{"type": "message"}],
            )

    class FakeResponses:
        def __init__(self):
            self.calls = 0

        def stream(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise httpx.RemoteProtocolError("incomplete chunked read")
            return FakeStream()

    fake_responses = FakeResponses()

    class FakeClient:
        responses = fake_responses

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    chunks = list(
        ai_functions.stream_ai_response(
            "hello",
            "gpt-5.4",
            None,
            None,
            None,
            None,
            "req-stream-retry-ok",
            reasoning={"effort": "high"},
        )
    )

    assert fake_responses.calls == 2
    assert [word for chunk in chunks for word in chunk] == ["hello", "world"]

    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    assert retry_events[0]["payload"]["request_id"] == "req-stream-retry-ok"
    assert retry_events[0]["payload"]["attempt"] == 1
    assert retry_events[0]["payload"]["max_attempts"] == 2
    assert retry_events[0]["payload"]["error_type"] == "RemoteProtocolError"
    assert retry_events[0]["payload"]["had_delta"] is False

    assert any(item["event"] == "openai.responses.complete" for item in logged_events)
    assert not any(item["event"] == "openai.responses.error" for item in logged_events)


def test_stream_ai_response_falls_back_to_create_after_retry_exhaustion(monkeypatch):
    logged_events = []
    client_factory_calls = []

    class FakeResponses:
        def __init__(self):
            self.stream_calls = 0
            self.create_calls = 0

        def stream(self, **kwargs):
            self.stream_calls += 1
            raise httpx.RemoteProtocolError("incomplete chunked read")

        def create(self, **kwargs):
            self.create_calls += 1
            return SimpleNamespace(
                output_text="hello world",
                id="resp_create_fallback_ok",
                status="completed",
                usage={"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
                output=[{"type": "message"}],
            )

    fake_responses = FakeResponses()

    def _create_client(**kwargs):
        client_factory_calls.append(kwargs)
        return SimpleNamespace(responses=fake_responses)

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", _create_client)
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    chunks = list(
        ai_functions.stream_ai_response(
            "hello",
            "gpt-5.4",
            None,
            None,
            None,
            None,
            "req-stream-create-fallback-ok",
            reasoning={"effort": "high"},
        )
    )

    assert [word for chunk in chunks for word in chunk] == ["hello", "world"]
    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1
    assert len(client_factory_calls) == 2

    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    assert fallback_events[0]["payload"]["request_id"] == "req-stream-create-fallback-ok"
    assert fallback_events[0]["payload"]["stream_attempts"] == 2

    complete_event = next(item for item in logged_events if item["event"] == "openai.responses.complete")
    assert complete_event["payload"]["operation"] == "create_fallback"
    assert complete_event["payload"]["request_id"] == "req-stream-create-fallback-ok"
    assert complete_event["payload"]["response_id"] == "resp_create_fallback_ok"
    assert not any(item["event"] == "openai.responses.error" for item in logged_events)


def test_stream_ai_response_errors_when_create_fallback_fails(monkeypatch):
    logged_events = []

    class FakeResponses:
        def __init__(self):
            self.stream_calls = 0
            self.create_calls = 0

        def stream(self, **kwargs):
            self.stream_calls += 1
            raise httpx.RemoteProtocolError("incomplete chunked read")

        def create(self, **kwargs):
            self.create_calls += 1
            raise httpx.RemoteProtocolError("fallback create failed")

    fake_responses = FakeResponses()

    monkeypatch.setattr(
        ai_functions,
        "create_secure_openai_client",
        lambda **kwargs: SimpleNamespace(responses=fake_responses),
    )
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    with pytest.raises(httpx.RemoteProtocolError, match="fallback create failed"):
        list(
            ai_functions.stream_ai_response(
                "hello",
                "gpt-5.5",
                None,
                None,
                None,
                None,
                "req-stream-create-fallback-fail",
                reasoning={"effort": "high"},
            )
        )

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1

    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    error_events = [item for item in logged_events if item["event"] == "openai.responses.error"]
    assert len(error_events) == 1
    assert error_events[0]["payload"]["operation"] == "create_fallback"
    assert error_events[0]["payload"]["request_id"] == "req-stream-create-fallback-fail"


def test_stream_ai_response_errors_when_create_fallback_returns_empty_output(monkeypatch):
    logged_events = []

    class FakeResponses:
        def __init__(self):
            self.stream_calls = 0
            self.create_calls = 0

        def stream(self, **kwargs):
            self.stream_calls += 1
            raise httpx.RemoteProtocolError("incomplete chunked read")

        def create(self, **kwargs):
            self.create_calls += 1
            return SimpleNamespace(
                output_text="",
                id="resp_create_fallback_empty",
                status="completed",
                usage={"input_tokens": 10, "output_tokens": 0, "total_tokens": 10},
                output=[],
            )

    fake_responses = FakeResponses()

    monkeypatch.setattr(
        ai_functions,
        "create_secure_openai_client",
        lambda **kwargs: SimpleNamespace(responses=fake_responses),
    )
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    with pytest.raises(RuntimeError, match="empty output"):
        list(
            ai_functions.stream_ai_response(
                "hello",
                "gpt-5.4",
                None,
                None,
                None,
                None,
                "req-stream-create-fallback-empty",
                reasoning={"effort": "high"},
            )
        )

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    error_events = [item for item in logged_events if item["event"] == "openai.responses.error"]
    assert len(error_events) == 1
    assert error_events[0]["payload"]["operation"] == "create_fallback"


def test_stream_ai_response_skips_create_fallback_when_attachments_present(monkeypatch):
    logged_events = []

    class FakeResponses:
        def __init__(self):
            self.stream_calls = 0
            self.create_calls = 0

        def stream(self, **kwargs):
            self.stream_calls += 1
            raise httpx.RemoteProtocolError("incomplete chunked read")

        def create(self, **kwargs):
            self.create_calls += 1
            return SimpleNamespace(output_text="should not run")

    fake_responses = FakeResponses()

    monkeypatch.setattr(
        ai_functions,
        "create_secure_openai_client",
        lambda **kwargs: SimpleNamespace(responses=fake_responses),
    )
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    with pytest.raises(httpx.RemoteProtocolError, match="incomplete chunked read"):
        list(
            ai_functions.stream_ai_response(
                "hello",
                "gpt-5.4",
                None,
                None,
                ["file_123"],
                None,
                "req-stream-create-fallback-skipped",
                reasoning={"effort": "high"},
            )
        )

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 0

    skipped_events = [item for item in logged_events if item["event"] == "openai.responses.fallback_skipped"]
    assert len(skipped_events) == 1
    assert skipped_events[0]["payload"]["request_id"] == "req-stream-create-fallback-skipped"
    assert skipped_events[0]["payload"]["reason"] == "attachments_present"
    error_events = [item for item in logged_events if item["event"] == "openai.responses.error"]
    assert len(error_events) == 1
    assert error_events[0]["payload"]["operation"] == "stream"


def test_stream_ai_response_does_not_retry_after_first_delta(monkeypatch):
    logged_events = []

    class FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            yield SimpleNamespace(type="response.output_text.delta", delta="hello world")
            raise httpx.RemoteProtocolError("incomplete chunked read")

        def until_done(self):
            return None

    class FakeResponses:
        def __init__(self):
            self.calls = 0

        def stream(self, **kwargs):
            self.calls += 1
            return FakeStream()

    fake_responses = FakeResponses()

    class FakeClient:
        responses = fake_responses

    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    stream = ai_functions.stream_ai_response(
        "hello",
        "gpt-5.4",
        None,
        None,
        None,
        None,
        "req-stream-no-retry-after-delta",
        reasoning={"effort": "high"},
    )

    assert next(stream) == ["hello"]
    with pytest.raises(httpx.RemoteProtocolError):
        next(stream)

    assert fake_responses.calls == 1
    assert any(item["event"] == "openai.responses.first_delta" for item in logged_events)
    assert not any(item["event"] == "openai.responses.retry" for item in logged_events)
    assert any(item["event"] == "openai.responses.error" for item in logged_events)


_PROXY_ENV_NAMES = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NITRO_ENCLAVE_MODE",
)


def _recording_client(monkeypatch, responses: list[httpx.Response]):
    # A proxy mount would bypass the mock transport, so run without proxy env.
    for env_name in _PROXY_ENV_NAMES:
        monkeypatch.delenv(env_name, raising=False)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if responses:
            return responses.pop(0)
        return httpx.Response(400, json={"error": {"message": "test", "type": "invalid_request_error"}})

    return soc.SecureHTTPXClient(transport=httpx.MockTransport(handler)), seen


def test_secure_httpx_client_never_replays_cookies(monkeypatch):
    client, seen = _recording_client(
        monkeypatch,
        [httpx.Response(200, headers={"set-cookie": "__cf_bm=tracking-token; Path=/; Secure; HttpOnly"})],
    )
    try:
        client.get("https://api.example.com/first")
        client.get("https://api.example.com/second")
    finally:
        client.close()

    assert len(client.cookies) == 0
    assert "cookie" not in seen[1].headers


def test_provider_requests_carry_no_client_fingerprint_headers(monkeypatch):
    client, seen = _recording_client(monkeypatch, [httpx.Response(200)])
    anthropic_seen: list[httpx2.Request] = []

    def anthropic_handler(request: httpx2.Request) -> httpx2.Response:
        anthropic_seen.append(request)
        return httpx2.Response(
            400,
            json={"error": {"message": "test", "type": "invalid_request_error"}},
        )

    anthropic_client = sac.SecureAnthropicHTTPXClient(
        transport=httpx2.MockTransport(anthropic_handler)
    )
    try:
        client.get("https://generativelanguage.googleapis.com/v1beta/models")
        with pytest.raises(openai.BadRequestError):
            openai.OpenAI(api_key="test-key", http_client=client, max_retries=0).responses.create(
                model="gpt-6.2-sol", input="hello"
            )
        with pytest.raises(anthropic.BadRequestError):
            anthropic.Anthropic(
                api_key="test-key", http_client=anthropic_client, max_retries=0
            ).messages.create(
                model="claude-sonnet-5-5",
                max_tokens=8,
                messages=[{"role": "user", "content": "hello"}],
            )
    finally:
        client.close()
        anthropic_client.close()

    all_seen = seen + anthropic_seen
    assert len(all_seen) == 3
    for request in all_seen:
        names = {name.lower() for name in request.headers}
        assert not [name for name in names if name.startswith("x-stainless-")]
        assert not names & {"dnt", "sec-gpc", "accept-language", "cookie"}
        assert "TEEProxy" not in request.headers.get("user-agent", "")


def test_secure_anthropic_client_uses_httpx2_and_never_replays_cookies(monkeypatch):
    for env_name in _PROXY_ENV_NAMES:
        monkeypatch.delenv(env_name, raising=False)

    created = sac.create_secure_anthropic_client("test-key")
    try:
        assert isinstance(created, anthropic.Anthropic)
    finally:
        created.close()

    seen: list[httpx2.Request] = []
    responses = [
        httpx2.Response(200, headers={"set-cookie": "__cf_bm=tracking-token; Path=/; Secure; HttpOnly"})
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return responses.pop(0) if responses else httpx2.Response(200)

    client = sac.SecureAnthropicHTTPXClient(transport=httpx2.MockTransport(handler))
    try:
        client.get("https://api.anthropic.com/first")
        client.get("https://api.anthropic.com/second")
    finally:
        client.close()

    assert len(client.cookies) == 0
    assert len(seen) == 2
    assert "cookie" not in seen[1].headers
