import base64
import io
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

import ai_functions
import app as app_module


def _synthetic_frame_data_url() -> str:
    output = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(output, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


class _ImmediateFuture:
    def __init__(self, value):
        self._value = value

    def result(self, timeout=None):
        return self._value


class _ImmediateExecutor:
    def submit(self, fn, *args, **kwargs):
        return _ImmediateFuture(fn(*args, **kwargs))


class _NoopExecutor:
    def submit(self, _fn, *_args, **_kwargs):
        class _Future:
            def result(self, timeout=None):
                return None

        return _Future()


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_FREE", "0")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_BASIC", "6")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_PRO", "19")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("SKIP_FFMPEG_CHECK", "1")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)
    app_module._pii_draft_reset_store_for_testing()

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_prompt_app_max_content_length_allows_100mb_video_limit(client):
    assert client.application.config["MAX_CONTENT_LENGTH"] == 105 * 1024 * 1024


def test_prompt_job_runtime_defaults_allow_long_reasoning_budget():
    assert app_module._get_prompt_job_max_runtime_ms() == 7 * 60 * 1000
    assert app_module._get_prompt_job_persist_slack_ms() == 15000


def test_prompt_respond_async_header_returns_202_and_persists_user_message(client, monkeypatch):
    saved_chat_snapshots = []
    chat_record = {"messages": []}
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "save_chat",
        lambda chat, user_id, chat_id, old_chat_file_id: saved_chat_snapshots.append(
            {
                "chat": {
                    "messages": list(chat.get("messages", [])),
                },
                "user_id": user_id,
                "chat_id": chat_id,
            }
        )
        or "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: "job-file")
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        json={
            "userId": "user-1234567890",
            "chatId": "chat-1234567890",
            "modelId": model_id,
            "message": {
                "id": "msg-1234567890",
                "content": "hello from test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={
            "Prefer": "respond-async",
            "X-Request-Id": "req-force-async",
        },
    )

    assert response.status_code == 202
    body = response.get_json()
    assert body["accepted"] is True
    assert body["status"] == "accepted"
    assert body["requestId"] == "req-force-async"
    assert body["chatId"] == "chat-1234567890"
    assert isinstance(body["jobId"], str) and body["jobId"]
    assert isinstance(body["assistantMessageId"], str) and body["assistantMessageId"]

    assert saved_chat_snapshots
    assert saved_chat_snapshots[0]["chat"]["messages"][0]["id"] == "msg-1234567890"
    assert saved_chat_snapshots[0]["chat"]["messages"][0]["content"] == "hello from test"


def test_prompt_uses_verified_subscription_tier_for_spend_limit(client, monkeypatch):
    saved_chat_snapshots = []
    chat_record = {"messages": []}
    user_record = {
        "tier": "free",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "save_chat",
        lambda chat, user_id, chat_id, old_chat_file_id: saved_chat_snapshots.append(
            {
                "chat": {
                    "messages": list(chat.get("messages", [])),
                },
                "user_id": user_id,
                "chat_id": chat_id,
            }
        )
        or "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {
            "has_subscription": True,
            "ui_state": "paid",
            "tier": "basic",
        },
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.1)
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: "job-file")
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        json={
            "userId": "user-paid-stale-tier-1234567890",
            "chatId": "chat-paid-stale-tier-1234567890",
            "modelId": model_id,
            "message": {
                "id": "msg-paid-stale-tier-1234567890",
                "content": "hello from stale tier test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={
            "Prefer": "respond-async",
            "X-Request-Id": "req-paid-stale-tier",
        },
    )

    assert response.status_code == 202
    body = response.get_json()
    assert body["accepted"] is True
    assert "limit_reached" not in body
    assert user_record["tier"] == "basic"
    assert saved_chat_snapshots


def test_completed_async_job_exposes_assistant_message_when_chat_persistence_pending(
    client, monkeypatch
):
    saved_jobs_by_id = {}
    saved_jobs_by_request_id = {}
    user_id = "user-async-recovery-1234567890"
    chat_id = "chat-async-recovery-1234567890"
    request_id = "req-async-recovery-pending"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, "chat-file"),
    )
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        snapshot = json.loads(json.dumps(job))
        saved_jobs_by_id[job_id] = snapshot
        if isinstance(request_id, str) and request_id:
            saved_jobs_by_request_id[request_id] = snapshot
        return "job-file"

    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs_by_id.get(job_id), "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (saved_jobs_by_request_id.get(request_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["Recovered async"]]))
    monkeypatch.setattr(app_module.time, "sleep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        app_module,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "modelId": model_id,
            "message": {
                "id": "msg-async-recovery-1234567890",
                "content": "hello from async recovery test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={
            "Prefer": "respond-async",
            "X-Request-Id": request_id,
        },
    )

    assert response.status_code == 202
    accepted = response.get_json()
    job_id = accepted["jobId"]
    assistant_message_id = accepted["assistantMessageId"]
    assert saved_jobs_by_id[job_id]["assistantMessage"]["id"] == assistant_message_id
    assert saved_jobs_by_id[job_id]["assistantMessage"]["content"] == "Recovered async"

    # Simulate a follow-up /jobs request landing on a different worker: durable
    # job state must still be recoverable even when per-process memory is empty.
    app_module._PROMPT_JOBS.clear()
    app_module._PROMPT_JOBS_BY_REQUEST_ID.clear()

    by_request = client.get(
        "/jobs",
        query_string={
            "requestId": request_id,
            "userId": user_id,
        },
    )
    assert by_request.status_code == 200
    job_payload = by_request.get_json()
    assert job_payload["status"] == "completed"
    assert job_payload["persistence"]["chatMessage"] == "pending"
    assert job_payload["assistantMessage"]["id"] == assistant_message_id
    assert job_payload["assistantMessage"]["content"] == "Recovered async"

    stream_response = client.get(
        f"/prompt/jobs/{job_id}/stream",
        query_string={"userId": user_id},
    )
    assert stream_response.status_code == 200
    frames = [
        json.loads(line)
        for line in stream_response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    complete_frame = next(frame for frame in frames if frame.get("complete") is True)
    assert complete_frame["assistantMessageId"] == assistant_message_id
    assert complete_frame["assistantMessage"]["content"] == "Recovered async"

    assert any(
        item["event"] == "prompt.job.chat_persist.failed"
        and item["payload"]["request_id"] == request_id
        and item["payload"]["job_id"] == job_id
        for item in logged_events
    )


def test_prompt_stream_failure_returns_structured_job_error_without_chat_fallback(
    client, monkeypatch
):
    saved_jobs = {}
    chat_record = {"messages": []}
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))

    def _save_chat(chat, user_id, chat_id, old_chat_file_id):
        chat_record["messages"] = list(chat.get("messages", []))
        return "chat-file"

    monkeypatch.setattr(app_module, "save_chat", _save_chat)
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        saved_jobs[job_id] = json.loads(json.dumps(job))
        return "job-file"

    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs.get(job_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})

    def _stream_ai_response(*_args, **_kwargs):
        raise RuntimeError("upstream provider exploded")

    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        json={
            "userId": "user-1234567890",
            "chatId": "chat-1234567890",
            "modelId": model_id,
            "message": {
                "id": "msg-1234567890",
                "content": "hello from test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"X-Request-Id": "req-stream-failed"},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"

    frames = [
        json.loads(line)
        for line in response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    assert len(frames) == 2
    assert frames[0]["requestId"] == "req-stream-failed"
    job_id = frames[0]["jobId"]
    assert frames[1] == {  # the class and status only: provider messages can quote the prompt
        "error": {
            "code": "UPSTREAM_GENERATION_FAILED",
            "message": "Upstream generation failed",
            "errorClass": "RuntimeError",
            "status": None,
            "requestId": "req-stream-failed",
            "jobId": job_id,
        }
    }

    job_status = client.get(
        f"/jobs/{job_id}",
        query_string={"userId": "user-1234567890"},
    )
    assert job_status.status_code == 200
    assert job_status.get_json()["status"] == "failed"
    assert job_status.get_json()["error"] == {
        "code": "UPSTREAM_GENERATION_FAILED",
        "message": "Upstream generation failed",
    }
    assert job_status.get_json()["persistence"]["chatMessage"] == "skipped"

    assert [message["content"] for message in chat_record["messages"]] == ["hello from test"]


def test_prompt_stream_internal_retry_completes_without_error_frame(client, monkeypatch):
    saved_jobs = {}
    saved_jobs_by_request_id = {}
    chat_record = {"messages": []}
    user_id = "user-retry-success-1234567890"
    chat_id = "chat-retry-success-1234567890"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))

    def _save_chat(chat, user_id, chat_id, old_chat_file_id):
        chat_record["messages"] = list(chat.get("messages", []))
        return "chat-file"

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        snapshot = json.loads(json.dumps(job))
        saved_jobs[job_id] = snapshot
        if isinstance(request_id, str) and request_id:
            saved_jobs_by_request_id[request_id] = snapshot
        return "job-file"

    def _persist_assistant_turn_sync_best_effort(
        *,
        user_id,
        chat_id,
        assistant_message,
        clean_prompt,
        pii_parameters,
        request_id=None,
        job_id=None,
        max_attempts=3,
        attempt_delay_s=0.5,
    ):
        existing_ids = {message.get("id") for message in chat_record["messages"] if isinstance(message, dict)}
        if assistant_message.get("id") not in existing_ids:
            chat_record["messages"].append(json.loads(json.dumps(assistant_message)))
        return (True, None)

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
                id="resp_prompt_retry_ok",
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

    monkeypatch.setattr(app_module, "save_chat", _save_chat)
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs.get(job_id), "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (saved_jobs_by_request_id.get(request_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(
        app_module,
        "_persist_assistant_turn_sync_best_effort",
        _persist_assistant_turn_sync_best_effort,
    )
    monkeypatch.setattr(app_module, "stream_ai_response", ai_functions.stream_ai_response)
    monkeypatch.setattr(ai_functions, "create_secure_openai_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(
        ai_functions,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )

    response = client.post(
        "/prompt",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "modelId": "gpt-5.4",
            "reasoning": {"effort": "high"},
            "message": {
                "id": "msg-1234567890",
                "content": "hello from retry test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"X-Request-Id": "req-prompt-stream-retry-ok"},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"

    frames = [
        json.loads(line)
        for line in response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    assert frames[0]["requestId"] == "req-prompt-stream-retry-ok"
    assert isinstance(frames[0]["jobId"], str) and frames[0]["jobId"]
    assert not any("error" in frame for frame in frames)

    word_frames = [frame for frame in frames if "w" in frame]
    assert [word for frame in word_frames for word in frame["w"]] == ["hello", "world"]
    assert all(frame["assistantMessageId"] == frames[0]["assistantMessageId"] for frame in word_frames)

    complete_frame = next(frame for frame in frames if frame.get("complete") is True)
    assert complete_frame["assistantMessage"]["content"] == "hello world"
    assert complete_frame["assistantMessageId"] == frames[0]["assistantMessageId"]

    by_request = client.get(
        "/jobs",
        query_string={
            "requestId": "req-prompt-stream-retry-ok",
            "userId": user_id,
        },
    )
    assert by_request.status_code == 200
    assert by_request.get_json()["jobId"] == frames[0]["jobId"]
    assert by_request.get_json()["status"] == "completed"

    assert fake_responses.calls == 2
    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    assert retry_events[0]["payload"]["request_id"] == "req-prompt-stream-retry-ok"
    assert chat_record["messages"][-1]["content"] == "hello world"


def test_prompt_stream_create_fallback_recovery_keeps_success_contract(client, monkeypatch):
    saved_jobs = {}
    saved_jobs_by_request_id = {}
    chat_record = {"messages": []}
    user_id = "user-fallback-success-1234567890"
    chat_id = "chat-fallback-success-1234567890"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))

    def _save_chat(chat, user_id, chat_id, old_chat_file_id):
        chat_record["messages"] = list(chat.get("messages", []))
        return "chat-file"

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        snapshot = json.loads(json.dumps(job))
        saved_jobs[job_id] = snapshot
        if isinstance(request_id, str) and request_id:
            saved_jobs_by_request_id[request_id] = snapshot
        return "job-file"

    def _persist_assistant_turn_sync_best_effort(
        *,
        user_id,
        chat_id,
        assistant_message,
        clean_prompt,
        pii_parameters,
        request_id=None,
        job_id=None,
        max_attempts=3,
        attempt_delay_s=0.5,
    ):
        existing_ids = {message.get("id") for message in chat_record["messages"] if isinstance(message, dict)}
        if assistant_message.get("id") not in existing_ids:
            chat_record["messages"].append(json.loads(json.dumps(assistant_message)))
        return (True, None)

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
                id="resp_prompt_create_fallback_ok",
                status="completed",
                usage={"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
                output=[{"type": "message"}],
            )

    fake_responses = FakeResponses()

    monkeypatch.setattr(app_module, "save_chat", _save_chat)
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs.get(job_id), "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (saved_jobs_by_request_id.get(request_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(
        app_module,
        "_persist_assistant_turn_sync_best_effort",
        _persist_assistant_turn_sync_best_effort,
    )
    monkeypatch.setattr(app_module, "stream_ai_response", ai_functions.stream_ai_response)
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

    response = client.post(
        "/prompt",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "modelId": "gpt-5.4",
            "reasoning": {"effort": "high"},
            "message": {
                "id": "msg-1234567890",
                "content": "hello from create fallback success test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"X-Request-Id": "req-prompt-create-fallback-ok"},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"

    frames = [
        json.loads(line)
        for line in response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    assert frames[0]["requestId"] == "req-prompt-create-fallback-ok"
    assert isinstance(frames[0]["jobId"], str) and frames[0]["jobId"]
    assert not any("error" in frame for frame in frames)

    word_frames = [frame for frame in frames if "w" in frame]
    assert [word for frame in word_frames for word in frame["w"]] == ["hello", "world"]
    assert all(frame["assistantMessageId"] == frames[0]["assistantMessageId"] for frame in word_frames)

    complete_frame = next(frame for frame in frames if frame.get("complete") is True)
    assert complete_frame["assistantMessage"]["content"] == "hello world"
    assert complete_frame["assistantMessageId"] == frames[0]["assistantMessageId"]

    by_request = client.get(
        "/jobs",
        query_string={
            "requestId": "req-prompt-create-fallback-ok",
            "userId": user_id,
        },
    )
    assert by_request.status_code == 200
    assert by_request.get_json()["jobId"] == frames[0]["jobId"]
    assert by_request.get_json()["status"] == "completed"

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1
    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    complete_events = [item for item in logged_events if item["event"] == "openai.responses.complete"]
    assert any(item["payload"]["operation"] == "create_fallback" for item in complete_events)
    assert chat_record["messages"][-1]["content"] == "hello world"


def test_prompt_stream_create_fallback_failure_keeps_error_contract(client, monkeypatch):
    saved_jobs = {}
    chat_record = {"messages": []}
    user_id = "user-retry-fail-1234567890"
    chat_id = "chat-retry-fail-1234567890"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))

    def _save_chat(chat, user_id, chat_id, old_chat_file_id):
        chat_record["messages"] = list(chat.get("messages", []))
        return "chat-file"

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        saved_jobs[job_id] = json.loads(json.dumps(job))
        return "job-file"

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

    monkeypatch.setattr(app_module, "save_chat", _save_chat)
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs.get(job_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "stream_ai_response", ai_functions.stream_ai_response)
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

    response = client.post(
        "/prompt",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "modelId": "gpt-5.4",
            "reasoning": {"effort": "high"},
            "message": {
                "id": "msg-1234567890",
                "content": "hello from retry fail test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"X-Request-Id": "req-prompt-stream-retry-fail"},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"

    frames = [
        json.loads(line)
        for line in response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    assert len(frames) == 2
    assert frames[0]["requestId"] == "req-prompt-stream-retry-fail"
    assert frames[1]["error"]["code"] == "UPSTREAM_GENERATION_FAILED"
    assert frames[1]["error"]["requestId"] == "req-prompt-stream-retry-fail"
    assert frames[1]["error"]["jobId"] == frames[0]["jobId"]

    job_status = client.get(
        f"/jobs/{frames[0]['jobId']}",
        query_string={"userId": user_id},
    )
    assert job_status.status_code == 200
    assert job_status.get_json()["status"] == "failed"

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1
    retry_events = [item for item in logged_events if item["event"] == "openai.responses.retry"]
    assert len(retry_events) == 1
    assert retry_events[0]["payload"]["request_id"] == "req-prompt-stream-retry-fail"
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    error_events = [item for item in logged_events if item["event"] == "openai.responses.error"]
    assert len(error_events) == 1
    assert error_events[0]["payload"]["operation"] == "create_fallback"


def test_prompt_stream_create_fallback_empty_output_keeps_error_contract(client, monkeypatch):
    saved_jobs = {}
    chat_record = {"messages": []}
    user_id = "user-fallback-empty-1234567890"
    chat_id = "chat-fallback-empty-1234567890"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "save_chat",
        lambda chat, user_id, chat_id, old_chat_file_id: "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        saved_jobs[job_id] = json.loads(json.dumps(job))
        return "job-file"

    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs.get(job_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "stream_ai_response", ai_functions.stream_ai_response)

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
                id="resp_prompt_create_fallback_empty",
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

    response = client.post(
        "/prompt",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "modelId": "gpt-5.4",
            "reasoning": {"effort": "high"},
            "message": {
                "id": "msg-1234567890",
                "content": "hello from create fallback empty test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"X-Request-Id": "req-prompt-create-fallback-empty"},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"

    frames = [
        json.loads(line)
        for line in response.get_data(as_text=True).splitlines()
        if line.strip()
    ]
    assert len(frames) == 2
    assert frames[0]["requestId"] == "req-prompt-create-fallback-empty"
    assert frames[1]["error"]["code"] == "UPSTREAM_GENERATION_FAILED"
    assert frames[1]["error"]["requestId"] == "req-prompt-create-fallback-empty"
    assert frames[1]["error"]["jobId"] == frames[0]["jobId"]

    job_status = client.get(
        f"/jobs/{frames[0]['jobId']}",
        query_string={"userId": user_id},
    )
    assert job_status.status_code == 200
    assert job_status.get_json()["status"] == "failed"

    assert fake_responses.stream_calls == 2
    assert fake_responses.create_calls == 1
    fallback_events = [item for item in logged_events if item["event"] == "openai.responses.fallback"]
    assert len(fallback_events) == 1
    error_events = [item for item in logged_events if item["event"] == "openai.responses.error"]
    assert len(error_events) == 1
    assert error_events[0]["payload"]["operation"] == "create_fallback"


def test_prompt_stream_emits_still_working_before_first_token(client, monkeypatch):
    saved_jobs = {}
    chat_record = {"messages": []}
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    executor = ThreadPoolExecutor(max_workers=1)

    monkeypatch.setenv("PROMPT_STREAM_KEEPALIVE_INTERVAL_MS", "20")
    monkeypatch.setenv("PROMPT_STREAM_STILL_WORKING_AFTER_MS", "40")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        saved_jobs[job_id] = json.loads(json.dumps(job))
        return "job-file"

    progress_seen = threading.Event()

    def _stream_ai_response(*_args, **_kwargs):
        # Keep the provider idle until the consumer actually observes both frames.
        assert progress_seen.wait(timeout=5)
        yield ["Delayed"]

    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", executor)
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    model_id = next(iter(app_module.models.keys()))

    try:
        response = client.post(
            "/prompt",
            json={
                "userId": "user-1234567890",
                "chatId": "chat-1234567890",
                "modelId": model_id,
                "message": {
                    "id": "msg-1234567890",
                    "content": "hello from keepalive test",
                    "role": "user",
                    "createdAt": app_module.now(),
                },
            },
            headers={"X-Request-Id": "req-still-working"},
            buffered=False,
        )

        assert response.status_code == 200
        chunks = []
        for chunk in response.response:
            chunks.append(chunk)
            if not progress_seen.is_set():
                received = b"".join(chunks)
                if b"stillWorking" in received and b"\n\n" in received:
                    progress_seen.set()
        raw = b"".join(chunks).decode("utf-8")
    finally:
        progress_seen.set()
        executor.shutdown(wait=True)

    assert "\n\n" in raw
    frames = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert frames[0]["requestId"] == "req-still-working"
    assert frames[0]["jobId"]
    assert frames[1]["status"] == "stillWorking"
    assert frames[1]["ttftMs"] >= 40
    assert frames[1]["requestId"] == "req-still-working"
    assert frames[1]["jobId"] == frames[0]["jobId"]
    assert frames[1]["assistantMessageId"] == frames[0]["assistantMessageId"]
    assert frames[2]["w"] == ["Delayed"]
    assert frames[3]["complete"] is True


def test_prompt_stream_emits_keepalive_during_midstream_idle_gap(client, monkeypatch):
    chat_record = {"messages": []}
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    executor = ThreadPoolExecutor(max_workers=1)

    monkeypatch.setenv("PROMPT_STREAM_KEEPALIVE_INTERVAL_MS", "20")
    monkeypatch.setenv("PROMPT_STREAM_STILL_WORKING_AFTER_MS", "200")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: "job-file")

    def _stream_ai_response(*_args, **_kwargs):
        yield ["First"]
        time.sleep(0.07)
        yield ["Second"]

    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", executor)
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    model_id = next(iter(app_module.models.keys()))

    try:
        response = client.post(
            "/prompt",
            json={
                "userId": "user-1234567890",
                "chatId": "chat-1234567890",
                "modelId": model_id,
                "message": {
                    "id": "msg-1234567890",
                    "content": "hello from midstream keepalive test",
                    "role": "user",
                    "createdAt": app_module.now(),
                },
            },
            headers={"X-Request-Id": "req-midstream-keepalive"},
            buffered=False,
        )

        assert response.status_code == 200
        raw = b"".join(response.response).decode("utf-8")
    finally:
        executor.shutdown(wait=True)

    assert "\n\n" in raw
    frames = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert frames[0]["requestId"] == "req-midstream-keepalive"
    word_frames = [frame for frame in frames if "w" in frame]
    assert word_frames == [
        {"w": ["First"], "assistantMessageId": frames[0]["assistantMessageId"]},
        {"w": ["Second"], "assistantMessageId": frames[0]["assistantMessageId"]},
    ]
    assert any(frame.get("complete") is True for frame in frames)


def test_prompt_disconnect_after_acceptance_keeps_job_recoverable(client, monkeypatch):
    saved_jobs_by_id = {}
    saved_jobs_by_request_id = {}
    chat_record = {"messages": []}
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    executor = ThreadPoolExecutor(max_workers=1)

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))

    def _save_chat(chat, user_id, chat_id, old_chat_file_id):
        chat_record["messages"] = list(chat.get("messages", []))
        return "chat-file"

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        snapshot = json.loads(json.dumps(job))
        saved_jobs_by_id[job_id] = snapshot
        if isinstance(request_id, str) and request_id:
            saved_jobs_by_request_id[request_id] = snapshot
        return "job-file"

    def _persist_assistant_turn_sync_best_effort(
        *,
        user_id,
        chat_id,
        assistant_message,
        clean_prompt,
        pii_parameters,
        request_id=None,
        job_id=None,
        max_attempts=3,
        attempt_delay_s=0.5,
    ):
        existing_ids = {message.get("id") for message in chat_record["messages"] if isinstance(message, dict)}
        if assistant_message.get("id") not in existing_ids:
            chat_record["messages"].append(json.loads(json.dumps(assistant_message)))
        return (True, None)

    def _stream_ai_response(*_args, **_kwargs):
        yield ["Recovered"]
        time.sleep(0.05)
        yield ["response"]

    monkeypatch.setattr(app_module, "save_chat", _save_chat)
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs_by_id.get(job_id), "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (saved_jobs_by_request_id.get(request_id), "job-file"),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", executor)
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(
        app_module,
        "_persist_assistant_turn_sync_best_effort",
        _persist_assistant_turn_sync_best_effort,
    )
    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    model_id = next(iter(app_module.models.keys()))

    try:
        response = client.post(
            "/prompt",
            json={
                "userId": "user-1234567890",
                "chatId": "chat-1234567890",
                "modelId": model_id,
                "message": {
                    "id": "msg-1234567890",
                    "content": "hello from disconnect test",
                    "role": "user",
                    "createdAt": app_module.now(),
                },
            },
            headers={"X-Request-Id": "req-disconnect-midstream"},
            buffered=False,
        )

        assert response.status_code == 200
        assert response.mimetype == "application/x-ndjson"

        iterator = response.response
        first_chunk = next(iterator)
        first_frame = json.loads(first_chunk.decode("utf-8").splitlines()[0])
        response.close()

        assert first_frame["requestId"] == "req-disconnect-midstream"
        assert isinstance(first_frame["jobId"], str) and first_frame["jobId"]
        assert isinstance(first_frame["assistantMessageId"], str) and first_frame["assistantMessageId"]

        first_lookup = client.get(
            "/jobs",
            query_string={
                "requestId": "req-disconnect-midstream",
                "userId": "user-1234567890",
            },
        )
        assert first_lookup.status_code == 200
        assert first_lookup.get_json()["jobId"] == first_frame["jobId"]

        deadline = time.time() + 5
        final_job = None
        while time.time() < deadline:
            job_response = client.get(
                "/jobs",
                query_string={
                    "requestId": "req-disconnect-midstream",
                    "userId": "user-1234567890",
                },
            )
            assert job_response.status_code == 200
            final_job = job_response.get_json()
            if final_job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)

        assert final_job is not None
        assert final_job["status"] in {"completed", "failed"}

        if final_job["status"] == "completed":
            chat_response = client.get(
                "/chat",
                query_string={
                    "userId": "user-1234567890",
                    "chatId": "chat-1234567890",
                },
            )
            assert chat_response.status_code == 200
            chat_payload = chat_response.get_json()
            assistant_messages = [
                message
                for message in chat_payload["messages"]
                if message.get("role") == "assistant"
            ]
            assert assistant_messages
            assert assistant_messages[-1]["id"] == first_frame["assistantMessageId"]
            assert assistant_messages[-1]["content"] == "Recovered response"
    finally:
        executor.shutdown(wait=True)


def test_prompt_job_aliases_match_canonical_jobs_routes(client, monkeypatch):
    job_record = {
        "jobId": "job-1234567890",
        "requestId": "req-1234567890",
        "userId": "user-1234567890",
        "chatId": "chat-1234567890",
        "assistantMessageId": "assistant-1234567890",
        "status": "queued",
        "createdAt": 1,
        "updatedAt": 2,
        "error": None,
        "outputBytes": 0,
    }

    monkeypatch.setattr(app_module, "get_prompt_job", lambda job_id: (job_record, "job-file"))
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (job_record, "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": []}, "chat-file"),
    )
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )

    canonical_job = client.get("/jobs/job-1234567890", query_string={"userId": "user-1234567890"})
    alias_job = client.get(
        "/prompt/jobs/job-1234567890",
        query_string={"userId": "user-1234567890"},
    )
    canonical_request = client.get(
        "/jobs",
        query_string={
            "requestId": "req-1234567890",
            "userId": "user-1234567890",
        },
    )
    alias_request = client.get(
        "/prompt/requests/req-1234567890",
        query_string={"userId": "user-1234567890"},
    )

    assert canonical_job.status_code == 200
    assert alias_job.status_code == 200
    assert canonical_request.status_code == 200
    assert alias_request.status_code == 200
    assert alias_job.get_json() == canonical_job.get_json()
    assert alias_request.get_json() == canonical_request.get_json()


def test_prompt_job_routes_emit_lookup_logs(client, monkeypatch):
    job_record = {
        "jobId": "job-1234567890",
        "requestId": "req-1234567890",
        "userId": "user-1234567890",
        "chatId": "chat-1234567890",
        "assistantMessageId": "assistant-1234567890",
        "status": "completed",
        "createdAt": 1,
        "updatedAt": 2,
        "error": None,
        "outputBytes": 12,
    }
    logged_events = []

    monkeypatch.setattr(
        app_module,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )
    monkeypatch.setattr(app_module, "get_prompt_job", lambda job_id: (job_record, "job-file"))
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (job_record, "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": []}, "chat-file"),
    )
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )

    by_job = client.get("/jobs/job-1234567890", query_string={"userId": "user-1234567890"})
    by_request = client.get(
        "/jobs",
        query_string={
            "requestId": "req-1234567890",
            "userId": "user-1234567890",
        },
    )

    assert by_job.status_code == 200
    assert by_request.status_code == 200
    assert any(
        item["event"] == "prompt.jobs.job_lookup"
        and item["payload"]["job_id"] == "job-1234567890"
        and item["payload"]["prompt_request_id"] == "req-1234567890"
        and item["payload"]["result"] == "hit"
        for item in logged_events
    )
    assert any(
        item["event"] == "prompt.jobs.request_lookup"
        and item["payload"]["prompt_request_id"] == "req-1234567890"
        and item["payload"]["job_id"] == "job-1234567890"
        and item["payload"]["result"] == "hit"
        for item in logged_events
    )


def test_prompt_multipart_auth_accepts_header_only_fields(client, monkeypatch):
    saved_messages = []
    wallet_address = "0x1111111111111111111111111111111111111111"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": []}, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "save_chat",
        lambda chat, user_id, chat_id, old_chat_file_id: saved_messages.extend(chat.get("messages", [])) or "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["MULTIPART_OK"]]))
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _video_path: {"format": {"duration": "1.0"}})
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: _synthetic_frame_data_url())
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda wallet_address, message, signature, expected_action: type(
            "VerifyResult",
            (),
            {"ok": True, "code": None},
        )(),
    )
    monkeypatch.setattr(app_module, "get_ai_response", lambda **kwargs: "video summary from test")

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": wallet_address,
                    "chatId": "chat-1234567890",
                    "modelId": model_id,
                    "message": {
                        "id": "msg-1234567890",
                        "content": "tell me what happens",
                        "role": "user",
                        "createdAt": app_module.now(),
                    },
                }
            ),
            "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
        headers={
            "x-wallet-address": wallet_address,
            "x-pryv-tee-auth-message": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
            "x-pryv-tee-auth-signature": "0xtest",
        },
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"
    frames = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    assert any("complete" in frame for frame in frames)
    assert saved_messages[0]["content"] == "tell me what happens"


def test_prompt_multipart_auth_accepts_payload_fallback_fields(client, monkeypatch):
    wallet_address = "0x1111111111111111111111111111111111111111"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": []}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda chat, user_id, chat_id, old_chat_file_id: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["PAYLOAD_OK"]]))
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _video_path: {"format": {"duration": "1.0"}})
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: _synthetic_frame_data_url())
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda wallet_address, message, signature, expected_action: type(
            "VerifyResult",
            (),
            {"ok": True, "code": None},
        )(),
    )
    monkeypatch.setattr(app_module, "get_ai_response", lambda **kwargs: "video summary from test")

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": wallet_address,
                    "chatId": "chat-1234567890",
                    "modelId": model_id,
                    "walletAddress": wallet_address,
                    "authMessage": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
                    "signature": "0xtest",
                    "message": {
                        "id": "msg-1234567890",
                        "content": "tell me what happens",
                        "role": "user",
                        "createdAt": app_module.now(),
                    },
                }
            ),
            "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"


@pytest.mark.parametrize("model_id", [next(iter(app_module.models)), "grok-4.7"])
def test_prompt_multipart_video_upload_appends_summary_to_context(client, monkeypatch, model_id):
    saved_messages = []
    seen_contexts = []
    asked_models = []
    wallet_address = "0x1111111111111111111111111111111111111111"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": []}, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "save_chat",
        lambda chat, user_id, chat_id, old_chat_file_id: saved_messages.extend(chat.get("messages", [])) or "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda wallet_address, message, signature, expected_action: type(
            "VerifyResult",
            (),
            {"ok": True, "code": None},
        )(),
    )
    monkeypatch.setattr(app_module, "_get_upload_size", lambda _video_upload: 1024)
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _video_path: {"format": {"duration": "1.0"}})
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: _synthetic_frame_data_url())
    monkeypatch.setattr(
        app_module, "get_ai_response", lambda **kwargs: asked_models.append(kwargs["model_id"]) or "video summary from test"
    )

    def _stream_ai_response(*args, **kwargs):
        asked_models.append(args[1] if len(args) > 1 else kwargs["model_id"])
        if isinstance(kwargs.get("clean_prompt"), list):  # the frames, for the providers that stream them
            return iter([["video summary from test"]])
        seen_contexts.append(args[2] if len(args) > 2 else kwargs.get("context"))
        return iter([["VIDEO_OK"]])

    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": wallet_address,
                    "chatId": "chat-1234567890",
                    "modelId": model_id,
                    "message": {
                        "id": "msg-1234567890",
                        "content": "tell me what happens",
                        "role": "user",
                        "createdAt": app_module.now(),
                    },
                }
            ),
            "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
        headers={
            "x-wallet-address": wallet_address,
            "x-pryv-tee-auth-message": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
            "x-pryv-tee-auth-signature": "0xtest",
        },
    )

    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"
    frames = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    assert any("complete" in frame for frame in frames)
    assert saved_messages[0]["content"] == "tell me what happens"
    assert seen_contexts
    assert re.match(r"Video summary \(\d+ frames over 1\.0s\):\n", seen_contexts[0])
    assert "video summary from test" in seen_contexts[0]
    assert set(asked_models) == {model_id}  # no other provider sees the frames


def test_prompt_request_lookup_sees_video_job_during_preprocessing(client, monkeypatch):
    wallet_address = "0x1111111111111111111111111111111111111111"
    user_hash = app_module.salt_wallet_address(wallet_address.lower())
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    chat_record = {"messages": []}
    saved_jobs_by_id = {}
    saved_jobs_by_request_id = {}
    preprocessing_started = threading.Event()
    finish_preprocessing = threading.Event()
    response_holder = {}

    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat_record, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda chat, user_id, chat_id, old_chat_file_id: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda wallet_address, message, signature, expected_action: type(
            "VerifyResult",
            (),
            {"ok": True, "code": None},
        )(),
    )
    monkeypatch.setattr(app_module, "_get_upload_size", lambda _video_upload: 1024)

    def _save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        snapshot = json.loads(json.dumps(job))
        saved_jobs_by_id[job_id] = snapshot
        if isinstance(request_id, str) and request_id:
            saved_jobs_by_request_id[request_id] = snapshot
        return "job-file"

    monkeypatch.setattr(app_module, "save_prompt_job", _save_prompt_job)
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: (saved_jobs_by_id.get(job_id), "job-file" if job_id in saved_jobs_by_id else None),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda request_id: (
            saved_jobs_by_request_id.get(request_id),
            "job-file" if request_id in saved_jobs_by_request_id else None,
        ),
    )

    def _run_ffprobe_json(_video_path):
        preprocessing_started.set()
        assert finish_preprocessing.wait(timeout=5)
        return {"format": {"duration": "1.0"}}

    monkeypatch.setattr(app_module, "_run_ffprobe_json", _run_ffprobe_json)
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: _synthetic_frame_data_url())
    monkeypatch.setattr(app_module, "get_ai_response", lambda **kwargs: "video summary from test")
    model_id = next(iter(app_module.models.keys()))
    request_id = "req-video-preprocessing"

    def _post_prompt():
        with client.application.test_client() as post_client:
            response_holder["response"] = post_client.post(
                "/prompt",
                data={
                    "payload": json.dumps(
                        {
                            "userId": wallet_address,
                            "chatId": "chat-video-preprocessing",
                            "modelId": model_id,
                            "message": {
                                "id": "msg-video-preprocessing",
                                "content": "tell me what happens",
                                "role": "user",
                                "createdAt": app_module.now(),
                            },
                        }
                    ),
                    "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
                },
                content_type="multipart/form-data",
                headers={
                    "Prefer": "respond-async",
                    "X-Request-Id": request_id,
                    "x-wallet-address": wallet_address,
                    "x-pryv-tee-auth-message": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
                    "x-pryv-tee-auth-signature": "0xtest",
                },
            )

    post_thread = threading.Thread(target=_post_prompt, daemon=True)
    post_thread.start()

    try:
        assert preprocessing_started.wait(timeout=2)

        with client.application.test_client() as lookup_client:
            lookup_response = lookup_client.get(
                f"/prompt/requests/{request_id}?userId={user_hash}",
                headers={
                    "x-wallet-address": wallet_address,
                    "x-pryv-tee-auth-message": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
                    "x-pryv-tee-auth-signature": "0xtest",
                },
            )

        assert lookup_response.status_code == 200
        lookup_body = lookup_response.get_json()
        assert lookup_body["requestId"] == request_id
        assert lookup_body["status"] == "preprocessing"
    finally:
        finish_preprocessing.set()
        post_thread.join(timeout=60)  # the frame is redacted for real, which is slow on a busy machine

    assert "response" in response_holder
    assert response_holder["response"].status_code == 202


def test_prompt_multipart_video_rejects_oversize_upload(client, monkeypatch):
    wallet_address = "0x1111111111111111111111111111111111111111"
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }

    monkeypatch.setenv("VIDEO_MAX_MB", "1")
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (user_record, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": []}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda chat, user_id, chat_id, old_chat_file_id: "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda wallet_address, message, signature, expected_action: type(
            "VerifyResult",
            (),
            {"ok": True, "code": None},
        )(),
    )
    monkeypatch.setattr(app_module, "_get_upload_size", lambda _video_upload: 2 * 1024 * 1024)

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": wallet_address,
                    "chatId": "chat-oversize-1234567890",
                    "modelId": model_id,
                    "message": {
                        "id": "msg-oversize-1234567890",
                        "content": "tell me what happens",
                        "role": "user",
                        "createdAt": app_module.now(),
                    },
                }
            ),
            "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
        headers={
            "x-wallet-address": wallet_address,
            "x-pryv-tee-auth-message": "Pryv TEE | action=prompt | nonce=test | ts=2026-04-11T00:00:00.000Z",
            "x-pryv-tee-auth-signature": "0xtest",
        },
    )

    assert response.status_code == 413
    assert response.get_json()["code"] == "VIDEO_TOO_LARGE"
    assert response.get_json()["details"]["maxMb"] == 1


def test_prompt_multipart_auth_requires_wallet_fields(client, monkeypatch):
    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": "user-1234567890",
                    "chatId": "chat-1234567890",
                    "modelId": model_id,
                    "message": {
                        "id": "msg-1234567890",
                        "content": "tell me what happens",
                        "role": "user",
                        "createdAt": app_module.now(),
                    },
                }
            ),
            "file": (io.BytesIO(b"fake-video"), "clip.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 401
    assert response.get_json() == {"error": "Missing wallet auth fields"}
