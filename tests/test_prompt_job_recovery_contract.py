import io
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import app as app_module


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
def client(monkeypatch):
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
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("SKIP_FFMPEG_CHECK", "1")

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "_MPP_NONCE_CACHE", {})
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)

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
    assert body["requestId"] == "req-force-async"
    assert body["chatId"] == "chat-1234567890"
    assert isinstance(body["jobId"], str) and body["jobId"]
    assert isinstance(body["assistantMessageId"], str) and body["assistantMessageId"]

    assert saved_chat_snapshots
    assert saved_chat_snapshots[0]["chat"]["messages"][0]["id"] == "msg-1234567890"
    assert saved_chat_snapshots[0]["chat"]["messages"][0]["content"] == "hello from test"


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
    assert frames[1] == {
        "error": {
            "code": "UPSTREAM_GENERATION_FAILED",
            "message": "upstream provider exploded",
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
        "message": "upstream provider exploded",
    }
    assert job_status.get_json()["persistence"]["chatMessage"] == "skipped"

    assert [message["content"] for message in chat_record["messages"]] == ["hello from test"]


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

    def _stream_ai_response(*_args, **_kwargs):
        time.sleep(0.07)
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
        raw = b"".join(response.response).decode("utf-8")
    finally:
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


def test_prompt_multipart_auth_accepts_header_only_fields(client, monkeypatch):
    saved_messages = []
    wallet_address = "0x817312E75736A5301e44BbD1A5d5377729890a18"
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
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["MULTIPART_OK"]]))
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _video_path: {"format": {"duration": "1.0"}})
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: "data:image/jpeg;base64,ZmFrZQ==")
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
                    "skipPiiRedaction": {"image": True},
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
    wallet_address = "0x817312E75736A5301e44BbD1A5d5377729890a18"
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
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["PAYLOAD_OK"]]))
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _video_path: {"format": {"duration": "1.0"}})
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: "data:image/jpeg;base64,ZmFrZQ==")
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
                    "skipPiiRedaction": {"image": True},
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


def test_prompt_multipart_video_upload_appends_summary_to_context(client, monkeypatch):
    saved_messages = []
    seen_contexts = []
    wallet_address = "0x817312E75736A5301e44BbD1A5d5377729890a18"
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
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **kwargs: "data:image/jpeg;base64,ZmFrZQ==")
    monkeypatch.setattr(app_module, "get_ai_response", lambda **kwargs: "video summary from test")

    def _stream_ai_response(*args, **kwargs):
        seen_contexts.append(args[2] if len(args) > 2 else kwargs.get("context"))
        return iter([["VIDEO_OK"]])

    monkeypatch.setattr(app_module, "stream_ai_response", _stream_ai_response)

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/prompt",
        data={
            "payload": json.dumps(
                {
                    "userId": wallet_address,
                    "chatId": "chat-1234567890",
                    "modelId": model_id,
                    "skipPiiRedaction": {"image": True},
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
    assert seen_contexts[0].startswith("Video summary (10 frames over 1.0s):\n")
    assert "video summary from test" in seen_contexts[0]


def test_prompt_multipart_video_rejects_oversize_upload(client, monkeypatch):
    wallet_address = "0x817312E75736A5301e44BbD1A5d5377729890a18"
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
                    "skipPiiRedaction": {"image": True},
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
                    "skipPiiRedaction": {"image": True},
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
