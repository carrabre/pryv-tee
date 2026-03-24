import json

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
        lambda expected_user_id, expected_action=None: (expected_user_id, None),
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
        lambda expected_user_id, expected_action=None: (expected_user_id, None),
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
