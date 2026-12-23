from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import app as app_module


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
        return _ImmediateFuture(None)


def _base_prompt_payload() -> dict:
    return {
        "userId": "user-draft-store-1234567890",
        "chatId": "chat-draft-store-1234567890",
        "modelId": "gpt-5.4",
        "reasoning": {"effort": "medium"},
        "message": {
            "id": "msg-draft-store-1234567890",
            "content": "Please redact and resend this message.",
            "role": "user",
            "createdAt": 1760000000000,
        },
        "piiEntities": ["EMAIL_ADDRESS"],
        "noSave": True,
    }


def _make_draft_record(*, now_ms: int, expires_at: int | None = None) -> dict:
    return {
        "created_at": now_ms,
        "expires_at": expires_at if isinstance(expires_at, int) else now_ms + 60_000,
        "approved_at": None,
        "draft_digest": "digest-draft-store-123",
        "provider": "openai",
        "user_id": "user-draft-store-1234567890",
        "chat_id": "chat-draft-store-1234567890",
        "model_id": "gpt-5.4",
        "reasoning": {"effort": "medium"},
        "message_id": "msg-draft-store-1234567890",
        "input_sha256": "input-sha-123",
        "clean_prompt": "Please redact and resend this message.",
        "content_for_model": "Please redact and resend this message.",
        "normalized_tools": None,
        "attachment_ids": None,
        "urls": None,
        "context": "Stored context",
        "pii_parameters": {"<EMAIL_ADDRESS_1>": "ada@example.com"},
    }


@pytest.fixture
def isolated_store(monkeypatch, tmp_path):
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
    app_module._pii_draft_reset_store_for_testing()
    yield
    app_module._pii_draft_reset_store_for_testing()


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_FREE", "1")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_BASIC", "10")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_PRO", "100")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("PII_IMAGE_REDACTION", "0")
    app_module._pii_draft_reset_store_for_testing()

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_user",
        lambda user_id: (
            {
                "tier": "basic",
                "usd_spent_in_period": 0.0,
                "period_begin_time": app_module.now(),
            },
            None,
        ),
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "save_user", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: "job-file")
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(str(text).split())))
    monkeypatch.setattr(app_module, "apply_api_balance_delta", lambda **kwargs: {"id": "balance_evt"})
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        lambda *args, **kwargs: iter([["draft store success"]]),
    )

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_pii_draft_store_round_trips_across_fresh_connections(isolated_store):
    draft_id = "draft-sqlite-123"
    now_ms = app_module.now()

    store_meta = app_module._pii_draft_store(draft_id, _make_draft_record(now_ms=now_ms), now_ms=now_ms)
    loaded, load_meta = app_module._pii_draft_load(draft_id, now_ms=now_ms)

    assert store_meta["store"] == "sqlite"
    assert load_meta["lookup_result"] == "hit"
    assert loaded is not None
    assert loaded["message_id"] == "msg-draft-store-1234567890"
    assert loaded["context"] == "Stored context"
    assert loaded["pii_parameters"] == {"<EMAIL_ADDRESS_1>": "ada@example.com"}

    assert app_module._pii_draft_mark_approved(draft_id, now_ms + 5) is True
    reloaded, reload_meta = app_module._pii_draft_load(draft_id, now_ms=now_ms + 6)

    assert reload_meta["lookup_result"] == "hit"
    assert reloaded is not None
    assert reloaded["approved_at"] == now_ms + 5


def test_pii_draft_store_reports_expired_records(isolated_store):
    draft_id = "draft-expired-123"
    now_ms = app_module.now()
    app_module._pii_draft_store(
        draft_id,
        _make_draft_record(now_ms=now_ms, expires_at=now_ms - 1),
        now_ms=now_ms,
    )

    loaded, load_meta = app_module._pii_draft_load(draft_id, now_ms=now_ms)

    assert loaded is None
    assert load_meta["lookup_result"] == "expired"


def test_pii_approve_rejects_digest_mismatch(client):
    preview = client.post("/pii/preview", json=_base_prompt_payload())
    assert preview.status_code == 200
    preview_body = preview.get_json()

    approval = client.post(
        "/pii/approve",
        json={
            "draftId": preview_body["draftId"],
            "clientDigest": "wrong-digest",
        },
    )

    assert approval.status_code == 409
    assert approval.get_json()["code"] == "DRAFT_DIGEST_MISMATCH"


def test_prompt_rejects_message_id_mismatch_for_shared_pii_draft(client):
    preview = client.post("/pii/preview", json=_base_prompt_payload())
    assert preview.status_code == 200
    preview_body = preview.get_json()

    approval = client.post(
        "/pii/approve",
        json={
            "draftId": preview_body["draftId"],
            "clientDigest": preview_body["draftDigest"],
        },
    )
    assert approval.status_code == 200
    approval_body = approval.get_json()

    prompt_payload = json.loads(json.dumps(_base_prompt_payload()))
    prompt_payload["message"]["id"] = "msg-different-123"
    prompt_payload["piiDraftId"] = preview_body["draftId"]
    prompt_payload["piiApprovalToken"] = approval_body["approvalToken"]

    prompt = client.post("/prompt", json=prompt_payload)

    assert prompt.status_code == 409
    assert prompt.get_json()["code"] == "DRAFT_MESSAGE_ID_MISMATCH"


def test_prompt_rejects_binding_mismatch_for_shared_pii_draft(client):
    preview = client.post("/pii/preview", json=_base_prompt_payload())
    assert preview.status_code == 200
    preview_body = preview.get_json()

    approval = client.post(
        "/pii/approve",
        json={
            "draftId": preview_body["draftId"],
            "clientDigest": preview_body["draftDigest"],
        },
    )
    assert approval.status_code == 200
    approval_body = approval.get_json()

    prompt_payload = json.loads(json.dumps(_base_prompt_payload()))
    prompt_payload["chatId"] = "chat-different-123"
    prompt_payload["piiDraftId"] = preview_body["draftId"]
    prompt_payload["piiApprovalToken"] = approval_body["approvalToken"]

    prompt = client.post("/prompt", json=prompt_payload)

    assert prompt.status_code == 409
    assert prompt.get_json()["code"] == "DRAFT_BINDING_MISMATCH"


def test_prompt_uses_shared_pii_draft_across_preview_approve_and_send(client):
    preview = client.post(
        "/pii/preview",
        json=_base_prompt_payload(),
        headers={"X-Request-Id": "preview-shared-draft"},
    )
    assert preview.status_code == 200
    preview_body = preview.get_json()

    stored = app_module._pii_draft_get_for_testing(preview_body["draftId"])
    assert stored is not None
    assert stored["message_id"] == _base_prompt_payload()["message"]["id"]

    approval = client.post(
        "/pii/approve",
        json={
            "draftId": preview_body["draftId"],
            "clientDigest": preview_body["draftDigest"],
        },
        headers={"X-Request-Id": "approve-shared-draft"},
    )
    assert approval.status_code == 200
    approval_body = approval.get_json()

    prompt_payload = json.loads(json.dumps(_base_prompt_payload()))
    prompt_payload["piiDraftId"] = preview_body["draftId"]
    prompt_payload["piiApprovalToken"] = approval_body["approvalToken"]

    response = client.post(
        "/prompt",
        json=prompt_payload,
        headers={"X-Request-Id": "prompt-shared-draft"},
        buffered=True,
    )

    assert response.status_code == 200
    body_text = response.get_data(as_text=True)
    if response.mimetype == "application/x-ndjson":
        frames = [
            json.loads(line)
            for line in body_text.splitlines()
            if line.strip()
        ]
        assert frames
        assert all("error" not in frame for frame in frames)
    else:
        body = response.get_json()
        assert isinstance(body, dict)
        assert "error" not in body


def test_unapproved_requests_neither_save_nor_infer(client, monkeypatch):
    monkeypatch.setattr(app_module, "save_chat", lambda *a, **kw: pytest.fail("unapproved write"))
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *a, **kw: pytest.fail("unapproved send"))
    payload = {**_base_prompt_payload(), "noSave": False, "privacyMode": "confidential_compute"}
    assert client.post("/prompt", json=payload).get_json()["code"] == "PREVIEW_REQUIRED"
    payload.pop("privacyMode")
    monkeypatch.setenv("PRYV_REQUIRE_PREVIEW", "true")
    assert client.post("/prompt", json=payload).get_json()["code"] == "PREVIEW_REQUIRED"
    preview = client.post("/pii/preview", json=payload).get_json()
    payload.update(piiDraftId=preview["draftId"], piiApprovalToken="invalid")
    assert client.post("/prompt", json=payload).status_code == 403


def _raw_bytes_on_disk() -> list[str]:
    path = app_module._get_pii_draft_db_path()
    return [
        suffix for suffix in ("", "-wal", "-shm")
        if os.path.exists(path + suffix) and b"ada.lovelace@example.com" in Path(path + suffix).read_bytes()
    ]


def _timer_tick(monkeypatch) -> None:
    """What the timer thread of every worker does once a minute."""
    ticks = iter([None])
    monkeypatch.setattr(app_module.time, "sleep", lambda _seconds: next(ticks))
    with pytest.raises(StopIteration):
        app_module._prune_prompt_jobs_forever()


def _approved_prompt(client, monkeypatch) -> dict:
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 10)
    payload = _base_prompt_payload()
    payload["message"]["content"] = "Please write to ada.lovelace@example.com today."
    preview = client.post("/pii/preview", json=payload).get_json()
    assert preview["piiParameters"] == {"<EMAIL_ADDRESS_1>": "ada.lovelace@example.com"}
    approval = client.post(
        "/pii/approve", json={"draftId": preview["draftId"], "clientDigest": preview["draftDigest"]}
    ).get_json()
    assert _raw_bytes_on_disk()
    return {**payload, "piiDraftId": preview["draftId"], "piiApprovalToken": approval["approvalToken"]}


def test_a_sent_draft_is_gone_and_a_retry_of_the_request_still_works(client, monkeypatch):
    payload = _approved_prompt(client, monkeypatch)
    first = client.post("/prompt", json=payload, headers={"X-Request-Id": "req-send-draft-1"}, buffered=True)
    assert "draft store success" in first.get_data(as_text=True)
    assert app_module._pii_draft_get_for_testing(payload["piiDraftId"]) is None
    _timer_tick(monkeypatch)
    assert _raw_bytes_on_disk() == []
    # The client lost the answer and repeats the request: it gets the job, not "draft not found".
    again = client.post("/prompt", json=payload, headers={"X-Request-Id": "req-send-draft-1"})
    assert again.status_code == 202 and again.get_json()["duplicate"] is True


def test_a_prompt_that_was_not_accepted_keeps_its_draft(client, monkeypatch):
    payload = _approved_prompt(client, monkeypatch)

    def full(*_args, **_kwargs):
        raise RuntimeError("cannot start a thread")

    with monkeypatch.context() as broken:
        broken.setattr(app_module, "PROMPT_JOB_EXECUTOR", type("Full", (), {"submit": staticmethod(full)}))
        assert client.post("/prompt", json=payload).get_json()["code"] == "JOB_ENQUEUE_FAILED"
    assert "draft store success" in client.post("/prompt", json=payload, buffered=True).get_data(as_text=True)


def test_an_expired_draft_is_purged_without_another_preview(client, monkeypatch):
    payload = _approved_prompt(client, monkeypatch)
    real_now = app_module.now
    monkeypatch.setattr(app_module, "now", lambda: real_now() + app_module._PII_DRAFT_TTL_MS - 5_000)
    _timer_tick(monkeypatch)
    assert app_module._pii_draft_get_for_testing(payload["piiDraftId"]) is not None
    monkeypatch.setattr(app_module, "now", lambda: real_now() + app_module._PII_DRAFT_TTL_MS + 5_000)
    _timer_tick(monkeypatch)
    assert _raw_bytes_on_disk() == []
