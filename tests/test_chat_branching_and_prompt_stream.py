import json
import threading
import time

import pytest

import app as app_module
import pinata as pinata_module


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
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

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "_MPP_NONCE_CACHE", {})
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)
    app_module._pii_draft_reset_store_for_testing()

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_chat_branch_route_copies_prefix_and_lineage(client, monkeypatch):
    source_chat_id = "chat-source-1234567890"
    new_chat_id = "chat-branch-1234567890"
    branch_from_message_id = "msg-user-branch-1234567890"
    user_id = "user-1234567890"
    chats = {
        source_chat_id: {
            "messages": [
                {
                    "id": "msg-user-root-1234567890",
                    "content": "hello there",
                    "role": "user",
                    "created_at": 10,
                },
                {
                    "id": "msg-assistant-root-1234567890",
                    "content": "hi",
                    "role": "assistant",
                    "created_at": 20,
                },
                {
                    "id": branch_from_message_id,
                    "content": "take this in a different direction",
                    "role": "user",
                    "created_at": 30,
                },
                {
                    "id": "msg-assistant-later-1234567890",
                    "content": "later response",
                    "role": "assistant",
                    "created_at": 40,
                },
            ],
            "pii_parameters": {"<PII_EMAIL>": "user@example.com"},
        }
    }
    saved_history_entries = []

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )

    def _get_chat(_user_id, chat_id):
        chat = chats.get(chat_id)
        if chat is None:
            return {"messages": [], "pii_parameters": {}}, None
        return json.loads(json.dumps(chat)), f"{chat_id}-file"

    def _save_chat(chat, _user_id, chat_id, old_file_id=None):
        chats[chat_id] = json.loads(json.dumps(chat))
        return f"{chat_id}-file"

    def _update_chat_history(
        _user_id,
        chat_id,
        clean_context=None,
        pii_parameters=None,
        parent_chat_id=None,
        branched_from_message_id=None,
    ):
        saved_history_entries.append(
            {
                "chat_id": chat_id,
                "clean_context": clean_context,
                "pii_parameters": pii_parameters,
                "parent_chat_id": parent_chat_id,
                "branched_from_message_id": branched_from_message_id,
            }
        )

    monkeypatch.setattr(pinata_module, "get_chat", _get_chat)
    monkeypatch.setattr(pinata_module, "save_chat", _save_chat)
    monkeypatch.setattr(pinata_module, "update_chat_history", _update_chat_history)

    response = client.post(
        "/chat/branch",
        json={
            "userId": user_id,
            "sourceChatId": source_chat_id,
            "branchFromMessageId": branch_from_message_id,
            "newChatId": new_chat_id,
        },
    )

    assert response.status_code == 201
    payload = response.get_json()
    assert payload["chatId"] == new_chat_id
    assert payload["parentChatId"] == source_chat_id
    assert payload["branchedFromMessageId"] == branch_from_message_id
    assert payload["messageCount"] == 3

    assert source_chat_id in chats
    assert len(chats[source_chat_id]["messages"]) == 4
    assert new_chat_id in chats
    assert [message["id"] for message in chats[new_chat_id]["messages"]] == [
        "msg-user-root-1234567890",
        "msg-assistant-root-1234567890",
        branch_from_message_id,
    ]
    assert chats[new_chat_id]["parent_chat_id"] == source_chat_id
    assert chats[new_chat_id]["branched_from_message_id"] == branch_from_message_id
    assert chats[new_chat_id]["pii_parameters"] == {"<PII_EMAIL>": "user@example.com"}

    assert saved_history_entries == [
        {
            "chat_id": new_chat_id,
            "clean_context": "take this in a different direction",
            "pii_parameters": {"<PII_EMAIL>": "user@example.com"},
            "parent_chat_id": source_chat_id,
            "branched_from_message_id": branch_from_message_id,
        }
    ]


def test_prompt_cancel_is_idempotent_for_terminal_jobs(client, monkeypatch):
    job_id = "job-terminal-1234567890"
    request_id = "req-terminal-1234567890"
    user_id = "user-1234567890"
    chat_id = "chat-terminal-1234567890"
    job_store = {
        job_id: {
            "jobId": job_id,
            "requestId": request_id,
            "userId": user_id,
            "chatId": chat_id,
            "assistantMessageId": "assistant-terminal-1234567890",
            "status": "canceled",
        }
    }

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda next_job_id: (job_store.get(next_job_id), "job-file" if next_job_id in job_store else None),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda next_request_id: (
            job_store.get(job_id) if next_request_id == request_id else None,
            "job-file" if next_request_id == request_id else None,
        ),
    )

    first = client.post(
        "/prompt/cancel",
        json={"userId": user_id, "jobId": job_id, "chatId": chat_id},
    )
    second = client.post(
        "/prompt/cancel",
        json={"userId": user_id, "requestId": request_id, "chatId": chat_id},
    )

    assert first.status_code == 200
    assert first.get_json() == {
        "cancelRequested": False,
        "jobId": job_id,
        "requestId": request_id,
        "status": "canceled",
    }
    assert second.status_code == 200
    assert second.get_json() == {
        "cancelRequested": False,
        "jobId": job_id,
        "requestId": request_id,
        "status": "canceled",
    }


def test_prompt_job_stream_attach_replays_buffer_and_live_updates(client, monkeypatch):
    job_id = "job-stream-1234567890"
    request_id = "req-stream-1234567890"
    user_id = "user-1234567890"
    chat_id = "chat-stream-1234567890"
    assistant_message_id = "assistant-stream-1234567890"
    durable_job = {
        "jobId": job_id,
        "requestId": request_id,
        "userId": user_id,
        "chatId": chat_id,
        "assistantMessageId": assistant_message_id,
        "status": "running",
    }

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda next_job_id: (durable_job if next_job_id == job_id else None, "job-file" if next_job_id == job_id else None),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda _user_id, _chat_id: (
            {
                "messages": [
                    {
                        "id": assistant_message_id,
                        "role": "assistant",
                        "content": "hello world",
                        "created_at": 1234,
                    }
                ],
                "pii_parameters": {},
            },
            "chat-file",
        ),
    )

    app_module._PROMPT_JOBS = {
        job_id: {
            "job_id": job_id,
            "request_id": request_id,
            "user_id": user_id,
            "chat_id": chat_id,
            "assistant_message_id": assistant_message_id,
            "status": "running",
            "output_text": "hello",
        }
    }
    app_module._PROMPT_JOB_LISTENERS = {}

    def _emit_live_updates():
        time.sleep(0.1)
        app_module._prompt_job_broadcast(
            job_id,
            json.dumps({"w": ["world"], "assistantMessageId": assistant_message_id}) + "\n",
        )
        durable_job["status"] = "completed"
        app_module._PROMPT_JOBS[job_id]["status"] = "completed"
        app_module._PROMPT_JOBS[job_id]["output_text"] = "hello world"
        app_module._prompt_job_broadcast(
            job_id,
            json.dumps(
                {
                    "complete": True,
                    "assistantMessageId": assistant_message_id,
                    "assistantMessage": {
                        "id": assistant_message_id,
                        "role": "assistant",
                        "content": "hello world",
                        "created_at": 1234,
                    },
                }
            )
            + "\n",
        )

    emitter = threading.Thread(target=_emit_live_updates, daemon=True)
    emitter.start()

    response = client.get(
        f"/prompt/jobs/{job_id}/stream?userId={user_id}",
        buffered=False,
    )

    assert response.status_code == 200
    payloads = []
    for chunk in response.response:
        if not chunk:
            continue
        line = chunk.decode("utf-8").strip()
        if not line:
            continue
        payloads.append(json.loads(line))
        if payloads[-1].get("complete") is True:
            break

    emitter.join(timeout=2)

    assert payloads[0]["jobId"] == job_id
    assert payloads[0]["requestId"] == request_id
    assert payloads[1] == {
        "w": ["hello"],
        "jobId": job_id,
        "requestId": request_id,
        "assistantMessageId": assistant_message_id,
    }
    assert payloads[2] == {
        "w": ["world"],
        "assistantMessageId": assistant_message_id,
    }
    assert payloads[3]["complete"] is True
    assert payloads[3]["assistantMessage"]["content"] == "hello world"
