from __future__ import annotations

import base64
import json
from copy import deepcopy

import pytest

import app as app_module
import pinata as pinata_module
from encrypted_chat_fixture_data import clone_encrypted_chat_e2e_fixture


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


class _FakeNaclBindings:
    def crypto_aead_xchacha20poly1305_ietf_encrypt(self, *_args, **_kwargs):
        return b"encrypted-result"


def _fixture() -> dict:
    return clone_encrypted_chat_e2e_fixture()


def _encrypted_chat_document(chat_id: str | None = None) -> dict:
    document = deepcopy(_fixture()["documents"]["chat"])
    if isinstance(chat_id, str) and chat_id:
        document["chatId"] = chat_id
    return document


def _encrypted_chat_history_document(chat_id: str | None = None) -> dict:
    document = deepcopy(_fixture()["documents"]["chatHistory"])
    if isinstance(chat_id, str) and chat_id:
        document["items"][0]["id"] = chat_id
    return document


def _fixture_user_id() -> str:
    return str(_fixture()["wallets"]["walletA"]["expectedUserHash"])


def _fixture_sentinel() -> str:
    return str(_fixture()["expectedPlaintext"]["sentinel"])


def _result_encryption_payload() -> dict:
    return {
        "version": app_module.PROMPT_RESULT_ENCRYPTION_VERSION,
        "algorithm": app_module.PROMPT_RESULT_ENCRYPTION_ALGORITHM,
        "key": base64.urlsafe_b64encode(b"\x11" * 32).decode("ascii").rstrip("="),
    }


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
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    # These tests cover the unconditional legacy-epoch path with mocked storage; the storage-epoch
    # rules (which read real storage and fail closed) are tested in test_account_keys_storage.py.
    monkeypatch.setattr(app_module, "guard_encrypted_document_write", lambda *_args, **_kwargs: "legacy")
    app_module._pii_draft_reset_store_for_testing()

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_v2_chat_put_and_get_round_trip_does_not_auto_enable_user_flag(client, monkeypatch):
    chat_id = str(_fixture()["ids"]["chatId"])
    user_id = _fixture_user_id()
    stored_documents: dict[str, dict] = {}
    enabled_flags: list[str] = []

    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_document",
        lambda _user_id, next_chat_id: (stored_documents.get(next_chat_id), "enc-file" if next_chat_id in stored_documents else None),
    )
    monkeypatch.setattr(
        app_module,
        "save_encrypted_chat_document",
        lambda document, _user_id, next_chat_id, old_file_id=None: stored_documents.update(
            {next_chat_id: json.loads(json.dumps(document))}
        )
        or "enc-file",
    )
    monkeypatch.setattr(
        app_module,
        "set_user_encrypted_chat_v2_enabled",
        lambda next_user_id, enabled=True, enabled_at=None: enabled_flags.append(next_user_id) or {"encrypted_chat_v2_enabled": enabled},
    )

    put_response = client.put(
        "/v2/chat",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "document": _encrypted_chat_document(chat_id),
        },
    )

    assert put_response.status_code == 200
    assert put_response.get_json() == {
        "chatId": chat_id,
        "encrypted": True,
        "version": 2,
    }
    assert enabled_flags == []

    get_response = client.get(
        "/v2/chat",
        query_string={"userId": user_id, "chatId": chat_id},
    )

    assert get_response.status_code == 200
    assert get_response.headers["Cache-Control"].startswith("no-store")
    body = get_response.get_json()
    assert body["encrypted"] is True
    assert body["version"] == 2
    assert body["chatId"] == chat_id
    assert body["document"]["chatId"] == chat_id
    assert _fixture_sentinel() not in json.dumps(body["document"], sort_keys=True)


def test_v2_chat_history_put_and_get_round_trip_does_not_auto_enable_user_flag(client, monkeypatch):
    user_id = _fixture_user_id()
    chat_id = str(_fixture()["ids"]["chatId"])
    stored_document: dict[str, dict] = {}
    enabled_flags: list[str] = []

    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_history_document",
        lambda _user_id: (stored_document.get("history"), "history-file" if "history" in stored_document else None),
    )
    monkeypatch.setattr(
        app_module,
        "save_encrypted_chat_history_document",
        lambda document, _user_id, old_file_id=None: stored_document.update(
            {"history": json.loads(json.dumps(document))}
        )
        or "history-file",
    )
    monkeypatch.setattr(
        app_module,
        "set_user_encrypted_chat_v2_enabled",
        lambda next_user_id, enabled=True, enabled_at=None: enabled_flags.append(next_user_id) or {"encrypted_chat_v2_enabled": enabled},
    )

    put_response = client.put(
        "/v2/chat-history",
        json={
            "userId": user_id,
            "document": _encrypted_chat_history_document(chat_id),
        },
    )

    assert put_response.status_code == 200
    assert put_response.get_json() == {
        "encrypted": True,
        "version": 2,
    }
    assert enabled_flags == []

    get_response = client.get(
        "/v2/chat-history",
        query_string={"userId": user_id},
    )

    assert get_response.status_code == 200
    assert get_response.headers["Cache-Control"].startswith("no-store")
    body = get_response.get_json()
    assert body["encrypted"] is True
    assert body["version"] == 2
    assert body["document"]["items"][0]["id"] == chat_id
    assert _fixture_sentinel() not in json.dumps(body["document"], sort_keys=True)


def test_v2_chat_export_returns_only_encrypted_documents_after_signed_auth(client, monkeypatch):
    user_id = _fixture_user_id()
    chat_id = str(_fixture()["ids"]["chatId"])
    history_document = _encrypted_chat_history_document(chat_id)
    chat_document = _encrypted_chat_document(chat_id)
    auth_calls: list[tuple[str | None, str | None]] = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: auth_calls.append(
            (expected_user_id, expected_action)
        )
        or (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_history_document",
        lambda _user_id: (history_document, "history-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_document",
        lambda _user_id, next_chat_id: (
            app_module.snakeize_json(chat_document) if next_chat_id == chat_id else None,
            "chat-file" if next_chat_id == chat_id else None,
        ),
    )

    response = client.get(
        "/v2/chat-export",
        query_string={"userId": user_id},
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"].startswith("no-store")
    body = response.get_json()
    assert body["encrypted"] is True
    assert body["format"] == "pryv.encrypted_chat_export.v1"
    assert body["history"]["fileId"] == "history-file"
    assert body["history"]["document"]["items"][0]["id"] == chat_id
    assert body["chats"][0]["chatId"] == chat_id
    assert body["chats"][0]["fileId"] == "chat-file"
    assert body["chats"][0]["document"]["chatId"] == chat_id
    assert body["missingChatIds"] == []
    assert _fixture_sentinel() not in json.dumps(body, sort_keys=True)
    assert auth_calls == [(user_id, "chat_export")]


def test_v2_storage_routes_require_route_specific_wallet_actions(client, monkeypatch):
    user_id = _fixture_user_id()
    chat_id = str(_fixture()["ids"]["chatId"])
    chat_document = _encrypted_chat_document(chat_id)
    history_document = _encrypted_chat_history_document(chat_id)
    auth_calls: list[tuple[str | None, str | None]] = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: auth_calls.append(
            (expected_user_id, expected_action)
        )
        or (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_document",
        lambda _user_id, next_chat_id: (
            app_module.snakeize_json(chat_document) if next_chat_id == chat_id else None,
            "chat-file" if next_chat_id == chat_id else None,
        ),
    )
    monkeypatch.setattr(
        app_module,
        "save_encrypted_chat_document",
        lambda *_args, **_kwargs: "chat-file",
    )
    monkeypatch.setattr(
        app_module,
        "get_encrypted_chat_history_document",
        lambda _user_id: (history_document, "history-file"),
    )
    monkeypatch.setattr(
        app_module,
        "save_encrypted_chat_history_document",
        lambda *_args, **_kwargs: "history-file",
    )
    monkeypatch.setattr(
        app_module,
        "set_user_encrypted_chat_v2_enabled",
        lambda next_user_id, enabled=True, enabled_at=None: {
            "encrypted_chat_v2_enabled": enabled,
            "encrypted_chat_v2_enabled_at": 1760000000000,
        },
    )

    assert client.put(
        "/v2/chat",
        json={
            "userId": user_id,
            "chatId": chat_id,
            "document": chat_document,
        },
    ).status_code == 200
    assert client.get(
        "/v2/chat",
        query_string={"userId": user_id, "chatId": chat_id},
    ).status_code == 200
    assert client.put(
        "/v2/chat-history",
        json={
            "userId": user_id,
            "document": history_document,
        },
    ).status_code == 200
    assert client.get(
        "/v2/chat-history",
        query_string={"userId": user_id},
    ).status_code == 200
    assert client.post(
        "/v2/chat-mode/activate",
        json={
            "userId": user_id,
        },
    ).status_code == 200

    assert auth_calls == [
        (user_id, "chat_write"),
        (user_id, "chat_read"),
        (user_id, "chat_history_write"),
        (user_id, "chat_history_read"),
        (user_id, "chat_mode_activate"),
    ]


def test_pinata_encrypted_v2_save_payloads_and_cache_remain_opaque(client, monkeypatch):
    user_id = _fixture_user_id()
    chat_id = str(_fixture()["ids"]["chatId"])
    chat_document = app_module.snakeize_json(_encrypted_chat_document(chat_id))
    history_document = app_module.snakeize_json(_encrypted_chat_history_document(chat_id))
    sentinel = _fixture_sentinel()
    captured_uploads: list[dict] = []

    def _fake_replace_json(json_data, form_data, old_file_id=None):
        captured_uploads.append(
            {
                "json_data": json.loads(json.dumps(json_data)),
                "form_data": json.loads(json.dumps(form_data)),
                "old_file_id": old_file_id,
            }
        )
        return f"file-{len(captured_uploads)}"

    monkeypatch.setattr(pinata_module, "replace_json", _fake_replace_json)

    with client.application.app_context():
        client.application.config["PNT_ENCRYPTED_CHATS_GROUP_ID"] = "enc-chats"
        client.application.config["PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"] = "enc-history"
        pinata_module._invalidate_encrypted_chat_read_caches(user_id, chat_id)
        pinata_module._encrypted_chat_history_cache.invalidate(f"encrypted_chat_history:{user_id}")

        chat_file_id = pinata_module.save_encrypted_chat_document(chat_document, user_id, chat_id)
        history_file_id = pinata_module.save_encrypted_chat_history_document(history_document, user_id)
        cached_document, cached_file_id = pinata_module.get_encrypted_chat_document(user_id, chat_id)

    assert chat_file_id == "file-1"
    assert history_file_id == "file-2"
    assert cached_file_id == "file-1"
    assert cached_document == chat_document
    assert len(captured_uploads) == 2
    assert sentinel not in json.dumps(captured_uploads, sort_keys=True)
    assert sentinel not in json.dumps(cached_document, sort_keys=True)


def test_v2_chat_put_rejects_invalid_encryption_envelope(client):
    payload = _encrypted_chat_document()
    payload["encryption"]["wrappedKey"] = "not-base64url***"

    response = client.put(
        "/v2/chat",
        json={
            "userId": _fixture_user_id(),
            "chatId": payload["chatId"],
            "document": payload,
        },
    )

    assert response.status_code == 400
    assert "wrapped_key" in response.get_json()["error"]


def test_v2_chat_put_rejects_plaintext_looking_fields(client):
    payload = _encrypted_chat_document()
    payload["messages"][0]["plaintext"] = _fixture_sentinel()

    response = client.put(
        "/v2/chat",
        json={
            "userId": _fixture_user_id(),
            "chatId": payload["chatId"],
            "document": payload,
        },
    )

    assert response.status_code == 400
    assert "must not be present" in response.get_json()["error"]


def test_activate_encrypted_chat_v2_mode_sets_user_flag(client, monkeypatch):
    user_id = _fixture_user_id()
    activation_calls: list[tuple[str, bool]] = []

    monkeypatch.setattr(
        app_module,
        "set_user_encrypted_chat_v2_enabled",
        lambda next_user_id, enabled=True, enabled_at=None: activation_calls.append((next_user_id, enabled))
        or {
            "encrypted_chat_v2_enabled": enabled,
            "encrypted_chat_v2_enabled_at": 1760000000000,
        },
    )

    response = client.post(
        "/v2/chat-mode/activate",
        json={
            "userId": user_id,
        },
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "activated": True,
        "encryptedChatV2Enabled": True,
        "encryptedChatV2EnabledAt": 1760000000000,
    }
    assert activation_calls == [(user_id, True)]


def test_user_route_exposes_encrypted_chat_v2_status(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "get_user",
        lambda _user_id: (
            {
                "tier": "basic",
                "requests_by_model": {"gpt-5.4": 1},
                "usd_spent_in_period": 1.25,
                "period_begin_time": app_module.now(),
                "spent_on_model": {},
                "encrypted_chat_v2_enabled": True,
                "encrypted_chat_v2_enabled_at": 1760000000000,
            },
            "user-file",
        ),
    )
    monkeypatch.setattr(app_module, "calc_requests_left", lambda *_args, **_kwargs: 3)

    response = client.get(
        "/user",
        query_string={"userHash": _fixture_user_id()},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["user"]["encryptedChatV2Enabled"] is True
    assert body["user"]["encryptedChatV2EnabledAt"] == 1760000000000


def test_delete_chat_history_storage_legacy_preserves_encrypted_documents(client, monkeypatch):
    delete_calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        app_module,
        "delete_chat_history",
        lambda user_id, include_encrypted=True: delete_calls.append((user_id, include_encrypted)) or 0,
    )

    response = client.delete(
        "/chat-history",
        query_string={"storage": "legacy"},
        json={
            "userId": _fixture_user_id(),
        },
    )

    assert response.status_code == 204
    assert delete_calls == [(_fixture_user_id(), False)]


def test_pii_preview_encrypted_chat_v2_is_stateless_and_uses_client_pii_parameters(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("get_chat should not be called")))
    monkeypatch.setattr(app_module, "_pii_draft_store", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("draft store should not be used")))
    monkeypatch.setattr(
        app_module,
        "_anonymize_prompt_with_timeout",
        lambda prompt, entities=None, **_kwargs: {
            "clean_prompt": "Hi <PERSON_2>",
            "pii_parameters": {"<PERSON_2>": "Ada"},
        },
    )

    response = client.post(
        "/pii/preview",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "modelId": "gpt-5.4",
            "encryptedChatV2": True,
            "privacyMode": "confidential_compute",
            "chatPiiParameters": {"<EMAIL_1>": "ada@example.com"},
            "message": {
                "id": "msg-encrypted-v2-1234567890",
                "content": "Hi Ada",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["stateless"] is True
    assert body["encryptedChatV2"] is True
    assert body["privacyMode"] == "confidential_compute"
    assert body["draftId"] is None
    assert body["expiresAt"] is None
    assert body["piiParameters"] == {"<EMAIL_1>": "ada@example.com", "<PERSON_2>": "Ada"}


def test_preview_preserves_distinct_labels_across_reserved_history(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(
        app_module, "_anonymize_prompt_with_timeout",
        lambda *args, **kwargs: {
            "clean_prompt": "<EMAIL_1> then <EMAIL_2> and <EMAIL_1>",
            "pii_parameters": {"<EMAIL_1>": "A@example.org", "<EMAIL_2>": "a@example.org"},
        },
    )
    response = client.post("/pii/preview", json={
        "userId": "user-encrypted-v2-1234567890",
        "chatId": "chat-encrypted-v2-1234567890",
        "modelId": "gpt-5.4",
        "encryptedChatV2": True,
        "privacyMode": "confidential_compute",
        "chatPiiParameters": {"<EMAIL_1>": "<EMAIL_1>"},
        "message": {
            "id": "msg-encrypted-v2-1234567890",
            "content": "A@example.org then a@example.org and A@example.org",
            "role": "user",
            "createdAt": app_module.now(),
        },
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["preview"]["cleanPrompt"] == "<EMAIL_2> then <EMAIL_3> and <EMAIL_2>"
    assert body["piiParameters"] == {
        "<EMAIL_1>": "<EMAIL_1>", "<EMAIL_2>": "A@example.org", "<EMAIL_3>": "a@example.org",
    }


def test_prompt_encrypted_chat_v2_requires_no_save_and_skips_plaintext_chat_io(client, monkeypatch):
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
        "encrypted_chat_v2_enabled": True,
    }
    get_chat_calls: list[str] = []
    save_chat_calls: list[str] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: (dict(user_record), "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *_args, **_kwargs: save_chat_calls.append("called") or "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **kwargs: 0.0)

    response = client.post(
        "/prompt",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "modelId": "gpt-5.4",
            "privacyMode": "confidential_compute",
            "message": {
                "id": "msg-encrypted-v2-1234567890",
                "content": "hello from test",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "ENCRYPTED_CHAT_REQUIRES_NO_SAVE"
    assert get_chat_calls == []
    assert save_chat_calls == []


def test_prompt_encrypted_chat_v2_requires_explicit_privacy_mode(client, monkeypatch):
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
        "encrypted_chat_v2_enabled": True,
    }
    get_chat_calls: list[str] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: (dict(user_record), "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))

    response = client.post(
        "/prompt",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "modelId": "gpt-5.4",
            "noSave": True,
            "message": {
                "id": "msg-encrypted-v2-privacy-1234567890",
                "content": "hello privacy mode",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "PROMPT_PRIVACY_MODE_REQUIRED"
    assert get_chat_calls == []


def test_prompt_e2ee_private_archive_mode_rejects_plaintext_prompt_without_chat_io(client, monkeypatch):
    get_user_calls: list[str] = []
    get_chat_calls: list[str] = []
    save_chat_calls: list[str] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: get_user_calls.append("called") or ({}, None))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *_args, **_kwargs: save_chat_calls.append("called") or "chat-file")

    response = client.post(
        "/prompt",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "modelId": "gpt-5.4",
            "encryptedChatV2": True,
            "noSave": True,
            "privacyMode": "e2ee_private_archive",
            "message": {
                "id": "msg-encrypted-v2-e2ee-1234567890",
                "content": "strict e2ee prompt must not leave the client",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "E2EE_PROMPT_UNSUPPORTED"
    assert get_user_calls == []
    assert get_chat_calls == []
    assert save_chat_calls == []


@pytest.mark.parametrize("reserved_value", ["previous@example.com", "<EMAIL_ADDRESS_1>"])
def test_prompt_encrypted_chat_v2_async_accept_includes_pii_parameters_and_stays_stateless(client, monkeypatch, reserved_value):
    monkeypatch.setattr(app_module, "_lookup_existing_prompt_job", lambda **kwargs: (None, None))
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
        "encrypted_chat_v2_enabled": True,
    }
    sentinel = _fixture_sentinel()
    get_chat_calls: list[str] = []
    save_chat_calls: list[str] = []
    saved_prompt_jobs: list[dict] = []
    runtime_logs: list[dict] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: (dict(user_record), "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *_args, **_kwargs: save_chat_calls.append("called") or "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(str(text).split())))
    monkeypatch.setattr(
        app_module,
        "save_prompt_job",
        lambda job, *args, **kwargs: saved_prompt_jobs.append(json.loads(json.dumps(job))) or "job-file",
    )
    monkeypatch.setattr(
        app_module,
        "_mpp_runtime_log",
        lambda event, payload=None, **kwargs: runtime_logs.append(
            {"event": event, "payload": json.loads(json.dumps(payload or {})), **kwargs}
        ),
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_finalize_user_spend_best_effort", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "nacl_bindings", _FakeNaclBindings())
    monkeypatch.setattr(
        app_module,
        "_anonymize_prompt_with_timeout",
        lambda prompt, entities=None, **_kwargs: {
            "clean_prompt": f"{sentinel} <EMAIL_ADDRESS_2>",
            "pii_parameters": {"<EMAIL_ADDRESS_2>": "ada@example.com"},
        },
    )
    provider_calls = []

    def record_provider(*args, **kwargs):
        provider_calls.append(repr((args, kwargs)))
        return iter([[sentinel, "reply"]])

    monkeypatch.setattr(app_module, "stream_ai_response", record_provider)

    payload = {
        "userId": "user-encrypted-v2-1234567890",
        "chatId": "chat-encrypted-v2-1234567890",
        "modelId": "gpt-5.4",
        "noSave": True,
        "privacyMode": "confidential_compute",
        "chatPiiParameters": {"<EMAIL_ADDRESS_1>": reserved_value},
        "resultEncryption": _result_encryption_payload(),
        "message": {
            "id": "msg-encrypted-v2-1234567890",
            "content": f"hello {sentinel} ada@example.com",
            "role": "user",
            "createdAt": app_module.now(),
        },
    }
    payload["encryptedChatV2"] = True
    preview = client.post("/pii/preview", json=payload)
    assert preview.status_code == 200
    assert preview.get_json()["previewDigestSupported"] is True
    payload["previewDigest"] = preview.get_json()["draftDigest"]
    assert client.post("/prompt", json=payload).get_json()["code"] == "PREVIEW_REQUIRED"
    payload["previewReceipt"] = preview.get_json()["previewReceipt"]
    wrong_chat = client.post("/prompt", json={**payload, "chatId": "other-chat-1234567890"})
    assert wrong_chat.get_json()["code"] == "PREVIEW_RECEIPT_INVALID"
    changed = client.post("/prompt", json={**payload, "modelId": "gpt-6.3-astra"})
    assert changed.status_code == 409
    assert changed.get_json()["code"] == "PREVIEW_DIGEST_MISMATCH"
    assert not saved_prompt_jobs
    app = client.application
    with app.test_request_context(
        "/prompt",
        method="POST",
        json=payload,
        headers={"Prefer": "respond-async", "X-Request-Id": "req-encrypted-v2"},
        content_type="application/json",
    ):
        response = app.make_response(app.view_functions["prompt"]())

    assert response.status_code == 202
    assert response.headers["Cache-Control"] == "no-store"
    body = json.loads(response.get_data(as_text=True))
    assert body["accepted"] is True
    assert body["encryptedChatV2"] is True
    assert body["privacyMode"] == "confidential_compute"
    assert body["piiParameters"] == {
        "<EMAIL_ADDRESS_1>": reserved_value,
        "<EMAIL_ADDRESS_2>": "ada@example.com",
    }
    assert get_chat_calls == []
    assert save_chat_calls == []
    assert saved_prompt_jobs
    completed_jobs = [record for record in saved_prompt_jobs if record.get("status") == "completed"]
    assert len(provider_calls) == 1
    assert "<EMAIL_ADDRESS_2>" in provider_calls[0]
    assert "ada@example.com" not in provider_calls[0]
    assert "previous@example.com" not in provider_calls[0]
    assert completed_jobs
    assert isinstance(completed_jobs[-1].get("encryptedResult"), dict)
    assert all("outputPreview" not in record for record in saved_prompt_jobs)
    assert all("assistantMessage" not in record for record in saved_prompt_jobs)
    assert all("outputText" not in record for record in saved_prompt_jobs)
    assert sentinel not in json.dumps(saved_prompt_jobs, sort_keys=True)
    assert sentinel not in json.dumps(runtime_logs, sort_keys=True)


def test_prompt_encrypted_chat_v2_async_rejects_missing_result_encryption(client, monkeypatch):
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
        "encrypted_chat_v2_enabled": True,
    }
    get_chat_calls: list[str] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: (dict(user_record), "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {"has_subscription": True, "ui_state": "paid"},
    )

    response = client.post(
        "/prompt",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "modelId": "gpt-5.4",
            "noSave": True,
            "privacyMode": "confidential_compute",
            "message": {
                "id": "msg-encrypted-v2-1234567890",
                "content": "hello async",
                "role": "user",
                "createdAt": app_module.now(),
            },
        },
        headers={"Prefer": "respond-async", "X-Request-Id": "req-encrypted-v2-missing-key"},
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "RESULT_ENCRYPTION_REQUIRED_FOR_ASYNC"
    assert get_chat_calls == []


def test_prompt_accepts_snake_case_encrypted_chat_aliases(client, monkeypatch):
    user_record = {
        "tier": "basic",
        "period_begin_time": app_module.now(),
        "usd_spent_in_period": 0.0,
    }
    sentinel = _fixture_sentinel()
    get_chat_calls: list[str] = []
    save_chat_calls: list[str] = []
    saved_prompt_jobs: list[dict] = []

    monkeypatch.setattr(app_module, "get_user", lambda _user_id: (dict(user_record), "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: get_chat_calls.append("called") or ({"messages": [], "pii_parameters": {}}, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda *_args, **_kwargs: save_chat_calls.append("called") or "chat-file")
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {"has_subscription": True, "ui_state": "paid"},
    )
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(str(text).split())))
    monkeypatch.setattr(
        app_module,
        "save_prompt_job",
        lambda job, *args, **kwargs: saved_prompt_jobs.append(json.loads(json.dumps(job))) or "job-file",
    )
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _NoopExecutor())
    monkeypatch.setattr(app_module, "_finalize_user_spend_best_effort", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "nacl_bindings", _FakeNaclBindings())
    monkeypatch.setattr(
        app_module,
        "_anonymize_prompt_with_timeout",
        lambda prompt, entities=None, **_kwargs: {
            "clean_prompt": f"{sentinel} <PERSON_2>",
            "pii_parameters": {"<PERSON_2>": "Ada"},
        },
    )
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([[sentinel, "reply"]]))

    payload = {
        "userId": "user-encrypted-v2-1234567890",
        "chatId": "chat-encrypted-v2-1234567890",
        "modelId": "gpt-5.4",
        "no_save": True,
        "encrypted_chat_v2": True,
        "privacy_mode": "confidential_compute",
        "chat_pii_parameters": {"<EMAIL_0>": "previous@example.com"},
        "result_encryption": _result_encryption_payload(),
        "message": {
            "id": "msg-encrypted-v2-1234567890",
            "content": f"hello {sentinel} Ada",
            "role": "user",
            "createdAt": app_module.now(),
        },
    }
    preview = client.post("/pii/preview", json=payload).get_json()
    payload["preview_digest"] = preview["draftDigest"]
    payload["preview_receipt"] = preview["previewReceipt"]
    response = client.post(
        "/prompt",
        json=payload,
        headers={"Prefer": "respond-async", "X-Request-Id": "req-encrypted-v2-snake"},
    )

    assert response.status_code == 202
    body = response.get_json()
    assert body["accepted"] is True
    assert body["encryptedChatV2"] is True
    assert body["privacyMode"] == "confidential_compute"
    assert body["piiParameters"] == {
        "<EMAIL_0>": "previous@example.com",
        "<PERSON_2>": "Ada",
    }
    assert get_chat_calls == []
    assert save_chat_calls == []
    assert saved_prompt_jobs
    assert all(record["encryptedChatV2"] is True for record in saved_prompt_jobs)
    assert all(record["hasEncryptedResult"] is True for record in saved_prompt_jobs)
    completed_jobs = [record for record in saved_prompt_jobs if record.get("status") == "completed"]
    assert completed_jobs
    assert isinstance(completed_jobs[-1].get("encryptedResult"), dict)
    assert all("outputPreview" not in record for record in saved_prompt_jobs)
    assert all("assistantMessage" not in record for record in saved_prompt_jobs)
    assert all("outputText" not in record for record in saved_prompt_jobs)
    assert sentinel not in json.dumps(saved_prompt_jobs, sort_keys=True)


def test_chat_history_pin_rejected_for_encrypted_chat_v2_users(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)

    response = client.post(
        "/chat-history/pin",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"] == "Encrypted chat v2 pinning is client-managed."


def test_chat_history_unpin_rejected_for_encrypted_chat_v2_users(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(
        app_module,
        "set_chat_history_pin_state",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("legacy history write should not be called")),
    )

    response = client.post(
        "/chat-history/unpin",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"] == "Encrypted chat v2 pinning is client-managed."


def test_legacy_chat_read_rejected_for_encrypted_chat_v2_users(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(app_module, "get_chat", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("get_chat should not be called")))

    response = client.get(
        "/chat",
        query_string={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "ENCRYPTED_CHAT_V2_LEGACY_CHAT_READ_DISABLED"


def test_legacy_chat_read_allowed_for_encrypted_chat_v2_migration(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda _user_id, _chat_id: (
            {"id": "chat-encrypted-v2-1234567890", "messages": []},
            "legacy-file",
        ),
    )

    response = client.get(
        "/chat",
        query_string={
            "userId": "user-encrypted-v2-1234567890",
            "chatId": "chat-encrypted-v2-1234567890",
            "legacyMigration": "1",
        },
    )

    assert response.status_code == 200
    assert response.get_json()["id"] == "chat-encrypted-v2-1234567890"


def test_legacy_chat_history_read_rejected_for_encrypted_chat_v2_users(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(app_module, "get_chat_history", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("get_chat_history should not be called")))

    response = client.get(
        "/chat-history",
        query_string={"userId": "user-encrypted-v2-1234567890"},
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "ENCRYPTED_CHAT_V2_LEGACY_HISTORY_READ_DISABLED"


def test_legacy_chat_history_read_allowed_for_encrypted_chat_v2_migration(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)
    monkeypatch.setattr(
        app_module,
        "get_chat_history",
        lambda _user_id: [
            {
                "id": "chat-encrypted-v2-1234567890",
                "title": "Legacy chat",
                "created_at": 1,
                "updated_at": 2,
            }
        ],
    )

    response = client.get(
        "/chat-history",
        query_string={
            "userId": "user-encrypted-v2-1234567890",
            "legacyMigration": "1",
        },
    )

    assert response.status_code == 200
    assert response.get_json()[0]["id"] == "chat-encrypted-v2-1234567890"


def test_chat_branch_rejected_for_encrypted_chat_v2_users(client, monkeypatch):
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: True)

    response = client.post(
        "/chat/branch",
        json={
            "userId": "user-encrypted-v2-1234567890",
            "sourceChatId": "chat-encrypted-v2-source-1234567890",
            "branchFromMessageId": "msg-encrypted-v2-branch-1234567890",
            "newChatId": "chat-encrypted-v2-new-1234567890",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"] == "Encrypted chat v2 branching is client-managed."


@pytest.mark.parametrize("state", ["complete", "missing", "duplicate", "substituted", "changed_chat", "changed_history"])
def test_indexed_export_validates_every_reference_and_rechecks_storage(client, monkeypatch, state):
    user = _fixture_user_id()
    chat_id = _fixture()["ids"]["chatId"]
    history = app_module.snakeize_json(_encrypted_chat_history_document(chat_id))
    chat = app_module.snakeize_json(_encrypted_chat_document(chat_id))
    if state == "duplicate":
        history["items"].append(deepcopy(history["items"][0]))
    if state == "substituted":
        chat["chat_id"] = "another-chat-id"
    counts = {"history": 0, "chat": 0}

    def list_files(_config_key, keyvalues):
        # The export lists the history and the account's chat versions through the strict, uncached
        # lister: once for the page and once more for the final consistency check.
        kind = "history" if keyvalues["type"] == "encrypted_chat_history_v2" else "chat"
        assert keyvalues["user_id"] == user and keyvalues.get("chat_id", chat_id) == chat_id
        counts[kind] += 1
        if kind == "chat" and state == "missing":
            return []
        cid = kind + "-cid"
        if state == "changed_" + kind and counts[kind] > 1:
            cid += "-new"
        return [{"id": kind + "-file", "cid": cid, "keyvalues": {"chat_id": chat_id}}]

    def authorize(user_id, expected_action):
        assert (user_id, expected_action) == (user, "chat_export")
        return user, None

    monkeypatch.setattr(app_module, "_require_user_auth", authorize)
    monkeypatch.setattr(pinata_module, "_list_storage_files", list_files)
    monkeypatch.setattr(pinata_module, "get_json_from_cid", {"history-cid": history, "chat-cid": chat}.__getitem__)
    response = client.get("/v2/chat-export", query_string={"userId": user, "inventory": "indexed"})
    if state == "complete":
        assert response.status_code == 200
        assert counts == {"history": 2, "chat": 2}
        body = response.get_json()
        assert body["format"] == "pryv.indexed_encrypted_chat_export.v1"
        assert body["history"]["cid"] == "history-cid"
        assert [(entry["chatId"], entry["cid"]) for entry in body["chats"]] == [(chat_id, "chat-cid")]
    elif state == "missing":
        # A listed chat with no stored object (a deleted one) is reported, not fatal.
        assert response.status_code == 200
        assert response.get_json()["chats"] == [] and response.get_json()["missingChatIds"] == [chat_id]
    else:
        assert response.status_code == 409
        assert "chats" not in response.get_json()


def test_capabilities_distinguish_strict_tls_from_verified_inference(client, monkeypatch):
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("NITRO_TLS_PROFILE", "strict")
    response = client.get("/.well-known/pryv-capabilities")
    assert response.headers["Cache-Control"] == "no-store"
    body = response.get_json()
    assert body["configuredTlsProfile"] == "strict"
    assert body["clientVerifiedInference"] is False
    assert body["archive"]["writeVersions"] == [2]
    assert body["classicalTlsHosts"] == ["api.pinata.cloud"]
    monkeypatch.setenv("PRYV_CLASSICAL_TLS_HOSTS", "")
    assert client.get("/.well-known/pryv-capabilities").get_json()["classicalTlsHosts"] == []
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    body = client.get("/.well-known/pryv-capabilities").get_json()
    assert body["configuredTlsProfile"] is body["classicalTlsHosts"] is None


@pytest.mark.parametrize("route", ["/prompt", "/pii/preview", "/v1/chat/completions", "/v1/pii/preview",
                                   "/v1/pii/redact", "/internal/mcp/chat", "/internal/mpp/chat"])
def test_inference_boundaries_reject_unavailable_guarantees(client, route):
    for payload, status in [
        ({"privacyMode": "e2ee_private_archive"}, 409),
        ({"privacyMode": "local_only"}, 400),
        ({"require_client_verified_inference": True}, 409),
        ({"privacyMode": "confidential_compute", "privacy_mode": "private_archive"}, 409),
    ]:
        response = client.post(route, json=payload)
        assert response.status_code == status
    assert client.post(route + "?privacyMode=e2ee", json={"privacyMode": "confidential_compute"}).status_code == 409


def test_protected_video_is_rejected_before_processing(client):
    import io

    response = client.post("/prompt", data={
        "payload": json.dumps({"privacyMode": "confidential_compute"}),
        "file": (io.BytesIO(b"synthetic"), "clip.mp4"),
    })
    assert response.status_code == 409
    assert response.get_json()["code"] == "PROTECTED_VIDEO_UNSUPPORTED"


def test_public_model_catalog_has_only_display_fields(client):
    catalog = client.get("/.well-known/pryv-models").get_json()
    assert catalog["version"] == 1
    assert {model["id"] for model in catalog["models"]} == set(app_module.models)
    assert set(catalog["aliases"].values()) <= set(app_module.models)
    for model in catalog["models"]:
        assert set(model) == {"id", "name", "provider", "supportsVision", "supportsPdf",
                              "supportsCsvNative", "supportsWebSearch", "supportsVideo",
                              "reasoningEfforts", "defaultReasoningEffort"}


def test_verified_only_policy_stops_all_server_inference_before_parsing(client, monkeypatch):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    assert client.get("/.well-known/pryv-capabilities").get_json()["requiresVerifiedInference"] is True
    for route in (
        "/prompt", "/pii/preview", "/pii/approve", "/v1/chat/completions", "/v1/pii/preview",
        "/v1/pii/redact", "/internal/mpp/preview", "/internal/mpp/chat",
        "/internal/mcp/preview", "/internal/mcp/chat", "/internal/mcp/agent-command",
    ):
        # Plaintext inference is refused; the sealed channel is the only path (tests/test_sealed_channel.py).
        response = client.post(route, json={"requireClientVerifiedInference": False})
        assert response.status_code == 403
        assert response.get_json()["code"] == "VERIFIED_INFERENCE_REQUIRED"


def test_nitro_probe_binds_nonce_epoch_and_pinned_tls_key(client, monkeypatch, tmp_path):
    import hashlib
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    import nitro_attestation

    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "local.test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + timedelta(days=1))
            .sign(key, hashes.SHA256()))
    path = tmp_path / "tls.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = "sha256//" + base64.b64encode(hashlib.sha256(spki).digest()).decode()
    monkeypatch.setenv("NITRO_TLS_CERT_PATH", str(path))
    monkeypatch.setenv("PRYV_RELEASE_SECURITY_EPOCH", "1" * 32)
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("NITRO_TLS_PROFILE", "compatibility")
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", "invalid")
    nsm = Mock(return_value=b"synthetic")
    monkeypatch.setattr(nitro_attestation, "_attest", nsm)
    nonce = bytes(range(32))

    def post(body=nonce):
        return client.post("https://localhost/.well-known/pryv-attestation",
                           data=body, content_type="application/octet-stream")

    assert post().status_code == 404
    monkeypatch.setenv("NITRO_TLS_PROFILE", "strict")
    assert post(b"short").status_code == 400
    assert post().status_code == 503
    nsm.assert_not_called()
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", pin)
    response = post()
    assert response.status_code == 200
    assert response.data == b"synthetic"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.mimetype == "application/cose"
    nsm.assert_called_once_with(b"pryv.strict-tls.v1:" + b"1" * 32, nonce, spki)
    nsm.side_effect = OSError("sensitive diagnostic")
    failure = post()
    assert failure.status_code == 503 and not failure.data
    assert client.get("/.well-known/pryv-capabilities").get_json()["clientVerifiedInference"] is False
