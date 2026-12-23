"""Account-key storage: conditional writes, retention, epochs and rollback (pryv-chat-ui docs/ACCOUNT_KEYS.md)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import app as app_module
import pinata as pinata_module
import wallet_auth
from crypto_functions import salt_wallet_address
from pinata_fake import FakePinata, FakeResponse

USER = "a" * 64
KEY_ID = "0123456789abcdef0123456789abcdef"
# The rollback capability: the reopening device keeps the token and sends only its hash.
ROLLBACK_TOKEN = "ab" * 32
ROLLBACK_HASH = hashlib.sha256(bytes.fromhex(ROLLBACK_TOKEN)).hexdigest()
MANIFEST = pinata_module.ACCOUNT_KEY_MANIFEST_TYPE
T0 = 1766000000000
REAL_REQUIRE_USER_AUTH = app_module._require_user_auth
pytestmark = pytest.mark.encrypted_storage  # the real storage code, on the in-memory Pinata fake
HOLD_LOCK = (
    "import fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
    "fcntl.flock(fd, fcntl.LOCK_EX)\n"
    "print('locked', flush=True)\n"
    "sys.stdin.read()\n"
)


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _envelope() -> dict:
    return {"algorithm": "xchacha20poly1305", "nonce": _b64u(os.urandom(24)), "ciphertext": _b64u(os.urandom(40)), "aad": _b64u(b"a")}


def _key_envelope() -> dict:
    return {"algorithm": "xchacha20poly1305", "nonce": _b64u(os.urandom(24)), "wrappedKey": _b64u(os.urandom(48)), "aad": _b64u(b"a")}


def _chat(chat_id: str, revision: int, key_id: str | None = None) -> dict:
    document = {
        "version": 2,
        "chatId": chat_id,
        "revision": revision,
        "createdAt": T0,
        "updatedAt": T0,
        "encryption": _key_envelope(),
        "messages": [{"id": "message-0001", "role": "user", "createdAt": T0, "content": _envelope()}],
        "piiParameters": _envelope(),
    }
    return {**document, "keyEpoch": 1, "accountKeyId": key_id} if key_id else document


def _history(chat_ids: list[str], revision: int, key_id: str | None = None) -> dict:
    items = [
        {"id": chat_id, "createdAt": T0, "updatedAt": T0, "isPinned": False, "pinnedAt": None, "title": _envelope()}
        for chat_id in chat_ids
    ]
    document = {"version": 2, "revision": revision, "createdAt": T0, "updatedAt": T0, "encryption": _key_envelope(), "items": items}
    return {**document, "keyEpoch": 1, "accountKeyId": key_id} if key_id else document


def _manifest(*kinds: str, key_id: str = KEY_ID) -> dict:
    wraps = [{"kind": kind, "wrapId": f"{index:032x}", **_key_envelope()} for index, kind in enumerate(kinds or ("recovery",), start=1)]
    return {"version": 1, "keyEpoch": 1, "accountKeyId": key_id, "wraps": wraps}


def _inventory(history_revision: int, chats: dict[str, int]) -> dict:
    return {"historyRevision": history_revision, "chats": [{"chatId": key, "revision": value} for key, value in chats.items()]}


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name, value in {
        "PNT_GATEWAY_HOST": "pinata.local",
        "PNT_JWT": "pinata-jwt",
        "OPENAI_API_KEY": "openai-test",
        "XAI_API_KEY": "xai-test",
        "CLAUDE_API_KEY": "claude-test",
        "GOOGLE_API_KEY": "google-test",
        "PLAN_MAX_USD_SPENT_FREE": "0",
        "PLAN_MAX_USD_SPENT_BASIC": "6",
        "PLAN_MAX_USD_SPENT_PRO": "19",
        "WALLET_HASH_SALT": "wallet-salt",
        "PII_APPROVAL_HMAC_SECRET": "pii-secret",
        "PII_DRAFT_DB_PATH": str(tmp_path / "pii-drafts.sqlite3"),
        "API_KEY_INDEX_PEPPER": "pepper",
        "SKIP_FFMPEG_CHECK": "1",
        "PRYV_STORAGE_LOCK_DIR": str(tmp_path / "locks"),
        "PRYV_WALLET_AUTH_STATE_DIR": str(tmp_path / "wallet-auth"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)
    actions: list[str | None] = []
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: actions.append(expected_action)
        or (expected_user_id, None),
    )
    fake = FakePinata(max_page_size=3)
    # Named like production groups, so setup_pinata resolves these instead of creating new ones.
    fake.groups.update({
        "chat_encrypted_v2": "grp-chats", "chat_histories_encrypted_v2": "grp-history",
        "chat_msgs": "grp-plain-chats", "chat_histories": "grp-plain-history",
    })
    monkeypatch.setattr(pinata_module, "pinata_httpx", fake)
    for name in ("_encrypted_chat_file_cache", "_encrypted_chat_payload_cache", "_encrypted_chat_history_cache"):
        monkeypatch.setattr(pinata_module, name, pinata_module.TTLCache(ttl_seconds=60, max_size=1000))
    app_module._pii_draft_reset_store_for_testing()
    app = app_module.create_app()
    app.config.update(
        TESTING=True,
        PNT_ENCRYPTED_CHATS_GROUP_ID="grp-chats",
        PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID="grp-history",
    )
    return SimpleNamespace(app=app, client=app.test_client(), fake=fake, actions=actions)


def _put_chat(env, chat_id, document, expected=None, client=None, headers=None, token=None):
    body = {"userId": USER, "chatId": chat_id, "document": document}
    if expected is not None:
        body["expectedRevision"] = expected
    if token is not None:
        body["rollbackToken"] = token
    return (client or env.client).put("/v2/chat", json=body, headers=headers)


def _put_history(env, document, expected=None, token=None):
    body = {"userId": USER, "document": document}
    if expected is not None:
        body["expectedRevision"] = expected
    if token is not None:
        body["rollbackToken"] = token
    return env.client.put("/v2/chat-history", json=body)


def _put_manifest(env, draft, expected, headers=None):
    body = {"userId": USER, "expectedRevision": expected, "manifest": draft}
    return env.client.put("/v2/account-keys", json=body, headers=headers)


def _transition(env, name, expected, inventory=None, token_hash=ROLLBACK_HASH):
    body = {"userId": USER, "transition": name, "expectedRevision": expected, "inventory": inventory}
    if name == "reopen":
        body["rollbackTokenHash"] = token_hash
    return env.client.post("/v2/storage-epoch", json=body)


def _state(env):
    return env.client.get("/v2/account-keys", query_string={"userId": USER}).get_json()


def _seed_legacy(env, count: int) -> list[str]:
    chat_ids = [str(uuid.uuid4()) for _ in range(count)]
    for chat_id in chat_ids:
        assert _put_chat(env, chat_id, _chat(chat_id, 1), expected=0).status_code == 200
    assert _put_history(env, _history(chat_ids, 1), expected=0).status_code == 200
    return chat_ids


def _commit_one_chat(env) -> list[str]:
    chat_ids = _seed_legacy(env, 1)
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 2, KEY_ID), expected=1).status_code == 200
    assert _put_history(env, _history(chat_ids, 2, KEY_ID), expected=1).status_code == 200
    assert _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2})).status_code == 200
    return chat_ids


def _code(response):
    return response.status_code, (response.get_json() or {}).get("code")


def _formats(env, **keyvalues):
    return [(record["keyvalues"].get("format"), record["keyvalues"].get("revision")) for record in env.fake.objects(user_id=USER, **keyvalues)]


def _upload(env, record: dict, document: dict) -> None:
    """Storage serves an object again, as an operator who kept a copy could."""
    env.fake.post(
        "https://uploads.pinata.cloud/v3/files",
        data={"group_id": record["group_id"], "keyvalues": json.dumps(record["keyvalues"]), "name": record["name"]},
        files={"file": (record["name"], io.BytesIO(json.dumps(document).encode()), "application/json")},
    )


def test_users_who_never_migrate_keep_the_unconditional_replace(env):
    chat_id = str(uuid.uuid4())
    for revision in (1, 3, 2):
        response = _put_chat(env, chat_id, _chat(chat_id, revision))
        assert response.status_code == 200
        assert response.get_json() == {"chatId": chat_id, "encrypted": True, "version": 2}
    assert _formats(env, chat_id=chat_id) == [("legacy", "2")]
    assert _state(env) == {"storageEpoch": "legacy", "manifest": None}


def test_conditional_writes_refuse_stale_or_non_increasing_revisions_and_bound_retention(env):
    """Before any migration only the current version is kept; afterwards three prior ones."""
    chat_id = str(uuid.uuid4())
    created = _put_chat(env, chat_id, _chat(chat_id, 1), expected=0)
    assert created.status_code == 200 and created.get_json()["revision"] == 1
    stale = _put_chat(env, chat_id, _chat(chat_id, 2), expected=0)
    assert stale.status_code == 409
    assert stale.get_json() == {
        "error": "This document changed. Reload it and try again.",
        "code": "REVISION_CONFLICT",
        "currentRevision": 1,
    }
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1), expected=1)) == (409, "REVISION_CONFLICT")
    assert _put_chat(env, chat_id, _chat(chat_id, 2), expected=-1).status_code == 400
    for revision in range(2, 5):
        assert _put_chat(env, chat_id, _chat(chat_id, revision), expected=revision - 1).status_code == 200
    assert _formats(env, chat_id=chat_id) == [("legacy", "4")]
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    for revision in range(5, 10):
        assert _put_chat(env, chat_id, _chat(chat_id, revision, KEY_ID), expected=revision - 1).status_code == 200
    assert _formats(env, chat_id=chat_id) == [
        ("account", "9"),
        ("account", "8"),
        ("account", "7"),
        ("account", "6"),
        ("legacy", "4"),
    ]
    fresh = env.client.get("/v2/chat", query_string={"userId": USER, "chatId": chat_id, "fresh": "1"})
    assert fresh.get_json()["document"]["revision"] == 9


def test_storage_writes_are_atomic_across_threads(env):
    chat_id = str(uuid.uuid4())
    assert _put_chat(env, chat_id, _chat(chat_id, 1), expected=0).status_code == 200
    statuses: list[int] = []

    def write():
        statuses.append(_put_chat(env, chat_id, _chat(chat_id, 2), expected=1, client=env.app.test_client()).status_code)

    threads = [threading.Thread(target=write) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [200] + [409] * 7
    assert _formats(env, chat_id=chat_id) == [("legacy", "2")]


def test_storage_lock_excludes_other_workers_and_its_files_stay_bounded(env, monkeypatch):
    monkeypatch.setattr(pinata_module, "STORAGE_LOCK_TIMEOUT_S", 0.3)
    chat_id = str(uuid.uuid4())
    with env.app.app_context():
        lock_path = pinata_module._storage_lock_path(USER)
        paths = {pinata_module._storage_lock_path(f"{index:064x}") for index in range(5000)}
    assert len(paths) <= pinata_module.STORAGE_LOCK_STRIPES and {os.path.dirname(path) for path in paths} == {
        os.path.dirname(lock_path)
    }
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, lock_path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert _code(_put_chat(env, chat_id, _chat(chat_id, 1), expected=0)) == (503, "STORAGE_BUSY")
        assert _code(_transition(env, "commit", 1, _inventory(0, {}))) == (503, "STORAGE_BUSY")
    finally:
        holder.stdin.close()
        holder.wait(timeout=10)
    assert _put_chat(env, chat_id, _chat(chat_id, 1), expected=0).status_code == 200


def test_fresh_reads_bypass_worker_caches_and_reads_check_the_chat_id(env):
    chat_id = str(uuid.uuid4())
    assert _put_chat(env, chat_id, _chat(chat_id, 1), expected=0).status_code == 200
    query = {"userId": USER, "chatId": chat_id}
    assert env.client.get("/v2/chat", query_string=query).get_json()["document"]["revision"] == 1
    # Another worker process stores revision 2; this process still has revision 1 cached.
    record = {
        "group_id": "grp-chats",
        "name": "chat.json",
        "keyvalues": {"type": "encrypted_chat_v2", "user_id": USER, "chat_id": chat_id, "revision": "2", "format": "legacy"},
    }
    _upload(env, record, app_module.snakeize_json(_chat(chat_id, 2)))
    assert env.client.get("/v2/chat", query_string=query).get_json()["document"]["revision"] == 1
    assert env.client.get("/v2/chat", query_string={**query, "fresh": "1"}).get_json()["document"]["revision"] == 2
    # Storage serves another chat's document under this chat ID: the server refuses it.
    _upload(env, record, app_module.snakeize_json(_chat(str(uuid.uuid4()), 3)))
    swapped = env.client.get("/v2/chat", query_string={**query, "fresh": "1"})
    assert _code(swapped) == (502, "CHAT_ID_MISMATCH")


def test_manifest_holds_exactly_one_recovery_wrap_and_is_compare_and_swap(env):
    # The account key is never wrapped by a wallet-derived key, in any state.
    for draft in (_manifest("recovery", "wallet"), _manifest("wallet"), _manifest("recovery", "recovery"), _manifest("device")):
        assert _put_manifest(env, draft, 0).status_code == 400
    short = _manifest()
    short["wraps"][0]["wrappedKey"] = _b64u(os.urandom(32))
    assert _put_manifest(env, short, 0).status_code == 400
    assert _code(_put_manifest(env, _manifest(), 0, headers={"Authorization": "Bearer key"})) == (403, "WALLET_AUTH_REQUIRED")

    env.actions.clear()
    created = _put_manifest(env, _manifest(), 0)
    assert created.status_code == 200
    body = created.get_json()
    assert body["storageEpoch"] == "migrating"
    assert body["manifest"]["revision"] == 1 and body["manifest"]["accountKeyId"] == KEY_ID
    assert [wrap["kind"] for wrap in body["manifest"]["wraps"]] == ["recovery"]
    assert (body["manifest"]["everCommitted"], body["manifest"]["rollbackPending"], body["manifest"]["cleanupPending"]) == (
        False,
        False,
        False,
    )
    assert _state(env) == body
    assert _code(_put_manifest(env, _manifest(), 0)) == (409, "REVISION_CONFLICT")
    assert _put_manifest(env, _manifest(), 1).get_json()["manifest"]["revision"] == 2
    assert _code(_put_manifest(env, _manifest(key_id="f" * 32), 2)) == (409, "ACCOUNT_KEY_MISMATCH")
    assert _put_manifest(env, _manifest("recovery", "wallet"), 2).status_code == 400
    assert len(env.fake.objects(type=MANIFEST)) == 1
    _transition(env, "commit", 2, _inventory(0, {}))
    _transition(env, "retire", 2)
    assert env.actions == [
        "account_keys_write",
        "account_keys_read",
        "account_keys_write",
        "account_keys_write",
        "account_keys_write",
        "account_keys_write",
        "storage_epoch_commit",
        "storage_epoch_retire",
    ]


def test_storage_state_fails_closed_instead_of_reading_as_legacy(env, monkeypatch):
    real_list = env.fake._list
    monkeypatch.setattr(env.fake, "_list", lambda params: FakeResponse(502, {"error": {"message": "bad gateway"}}))
    assert _code(env.client.get("/v2/account-keys", query_string={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")
    chat_id = str(uuid.uuid4())
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1))) == (503, "STORAGE_UNAVAILABLE")
    monkeypatch.setattr(env.fake, "_list", real_list)
    env.app.config.pop("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID")
    monkeypatch.setattr(pinata_module, "setup_pinata", lambda: None)
    assert _code(env.client.get("/v2/account-keys", query_string={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1))) == (503, "STORAGE_UNAVAILABLE")


def test_format_guard_follows_the_storage_epoch(env):
    chat_id = str(uuid.uuid4())
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1, KEY_ID), expected=0)) == (409, "ACCOUNT_KEYS_NOT_ACTIVE")
    half = _chat(chat_id, 1)
    half["keyEpoch"] = 1
    assert _put_chat(env, chat_id, half, expected=0).status_code == 400
    assert _put_manifest(env, _manifest(), 0).status_code == 200

    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1, "e" * 32), expected=0)) == (409, "ACCOUNT_KEY_MISMATCH")
    # Old clients without expectedRevision still write unconverted chats while migrating; revisions increase.
    assert _put_chat(env, chat_id, _chat(chat_id, 1)).status_code == 200
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 1))) == (409, "REVISION_CONFLICT")
    assert _put_chat(env, chat_id, _chat(chat_id, 2, KEY_ID), expected=1).status_code == 200
    # Once a chat is in account format, a wallet-format write cannot replace it.
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3))) == (426, "UPGRADE_REQUIRED")
    assert _put_history(env, _history([chat_id], 1, KEY_ID), expected=0).status_code == 200
    assert _transition(env, "commit", 1, _inventory(1, {chat_id: 2})).get_json()["storageEpoch"] == "committed"

    upgrade = _put_chat(env, chat_id, _chat(chat_id, 3))
    assert upgrade.status_code == 426
    assert upgrade.get_json()["code"] == "UPGRADE_REQUIRED" and upgrade.get_json()["storageEpoch"] == "committed"
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    assert _code(_put_history(env, _history([chat_id], 2))) == (426, "UPGRADE_REQUIRED")
    assert _put_chat(env, chat_id, _chat(chat_id, 3, KEY_ID), expected=2).status_code == 200


def test_a_withheld_or_replayed_manifest_cannot_downgrade_account_format_documents(env):
    chat_ids = _seed_legacy(env, 1)
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    migrating = env.fake.objects(type=MANIFEST)[0]
    kept = (dict(migrating), env.fake.document(migrating))
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 2, KEY_ID), expected=1).status_code == 200
    assert _put_history(env, _history(chat_ids, 2, KEY_ID), expected=1).status_code == 200
    assert _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2})).status_code == 200

    _upload(env, *kept)  # storage serves the old migrating manifest again
    assert _state(env)["storageEpoch"] == "migrating"
    assert _code(_put_chat(env, chat_ids[0], _chat(chat_ids[0], 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    assert _code(_put_history(env, _history(chat_ids, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    for record in env.fake.objects(type=MANIFEST):  # storage withholds every manifest
        env.fake.files.pop(record["id"])
    assert _state(env) == {"storageEpoch": "legacy", "manifest": None}
    assert _code(_put_chat(env, chat_ids[0], _chat(chat_ids[0], 3))) == (426, "UPGRADE_REQUIRED")
    assert _code(_put_history(env, _history(chat_ids, 3))) == (426, "UPGRADE_REQUIRED")
    assert _formats(env, chat_id=chat_ids[0])[0] == ("account", "2")


def test_the_new_manifest_is_read_back_before_older_ones_are_deleted(env, monkeypatch):
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    real_upload = env.fake._upload
    monkeypatch.setattr(env.fake, "_upload", lambda form, part: FakeResponse(200, {"data": {"id": "lost", "cid": "lost"}}))
    assert _code(_put_manifest(env, _manifest(), 1)) == (503, "STORAGE_UNAVAILABLE")
    monkeypatch.setattr(env.fake, "_upload", real_upload)
    assert _state(env)["manifest"]["revision"] == 1


def test_commit_checks_every_stored_indexed_chat_and_requires_the_history(env):
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    absent = _transition(env, "commit", 1, _inventory(0, {}))
    assert _code(absent) == (409, "INVENTORY_MISMATCH") and absent.get_json()["historyMismatch"] is True
    for record in env.fake.objects(type=MANIFEST):
        env.fake.files.pop(record["id"])

    chat_ids = _seed_legacy(env, 3)
    with env.app.test_request_context("/"):  # a deleted chat stays listed until a client rewrites the history
        pinata_module.delete_encrypted_chat_document(USER, chat_ids[2])
    export = env.client.get("/v2/chat-export", query_string={"userId": USER, "inventory": "indexed"})
    assert export.status_code == 200 and export.get_json()["missingChatIds"] == [chat_ids[2]]
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    mismatch = _transition(env, "commit", 1, _inventory(1, {chat_id: 1 for chat_id in chat_ids[:2]}))
    assert mismatch.status_code == 409
    assert mismatch.get_json()["mismatchedChatIds"] == sorted(chat_ids[:2])
    assert mismatch.get_json()["historyMismatch"] is True

    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 2, KEY_ID), expected=1).status_code == 200
    assert _put_history(env, _history(chat_ids, 2, KEY_ID), expected=1).status_code == 200
    partial = _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2, chat_ids[1]: 1})).get_json()
    assert partial["mismatchedChatIds"] == [chat_ids[1]] and partial["historyMismatch"] is False
    assert _put_chat(env, chat_ids[1], _chat(chat_ids[1], 2, KEY_ID), expected=1).status_code == 200
    assert _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2, chat_ids[1]: 3})).status_code == 409
    assert _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2})).get_json()["mismatchedChatIds"] == [chat_ids[1]]
    assert _code(_transition(env, "commit", 0, _inventory(2, {chat_id: 2 for chat_id in chat_ids[:2]}))) == (409, "REVISION_CONFLICT")
    assert _transition(env, "commit", 1, {"historyRevision": 2, "chats": {"x": 2}}).status_code == 400
    assert _transition(env, "jump", 1).status_code == 400

    # The listed chat with no stored version is ignored, as in the history guard.
    committed = _transition(env, "commit", 1, _inventory(2, {chat_id: 2 for chat_id in chat_ids[:2]}))
    assert committed.status_code == 200
    manifest = committed.get_json()["manifest"]
    assert committed.get_json()["storageEpoch"] == "committed"
    assert manifest["revision"] == 2 and manifest["committedAt"] and manifest["everCommitted"] is True
    assert _code(_transition(env, "commit", 2, _inventory(2, {}))) == (409, "INVALID_TRANSITION")


def test_after_commit_the_history_cannot_list_a_chat_still_in_wallet_format(env):
    """Invariant 3: the Lean trace create, convert chat 0, write history, commit, list chat 1."""
    chat_ids = _seed_legacy(env, 1)
    stray = str(uuid.uuid4())
    assert _put_chat(env, stray, _chat(stray, 1), expected=0).status_code == 200
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 2, KEY_ID), expected=1).status_code == 200
    # While migrating, readers still hold the wallet key and the runner may list unconverted chats,
    # but commit's inventory check refuses such a history.
    assert _put_history(env, _history([chat_ids[0], stray], 2, KEY_ID), expected=1).status_code == 200
    mixed = _transition(env, "commit", 1, _inventory(2, {chat_ids[0]: 2, stray: 1}))
    assert _code(mixed) == (409, "INVENTORY_MISMATCH") and mixed.get_json()["mismatchedChatIds"] == [stray]
    assert _put_history(env, _history([chat_ids[0]], 3, KEY_ID), expected=2).status_code == 200
    assert _transition(env, "commit", 1, _inventory(3, {chat_ids[0]: 2})).status_code == 200

    refused = _put_history(env, _history([chat_ids[0], stray], 4, KEY_ID), expected=3)
    assert refused.status_code == 409
    assert refused.get_json() == {
        "error": "The history lists chats that still use the wallet key. Leave them out of the history.",
        "code": "LEGACY_CHAT_IN_HISTORY",
        "chatIds": [stray],
        "storageEpoch": "committed",
    }
    # Chats with no stored version (deleted ones) may stay listed.
    deleted = str(uuid.uuid4())
    assert _put_history(env, _history([chat_ids[0], deleted], 4, KEY_ID), expected=3).status_code == 200
    # Retirement never deletes the unindexed chat: the client converts it and lists it first.
    incomplete = _transition(env, "retire", 2)
    assert _code(incomplete) == (409, "RETIRE_INCOMPLETE") and incomplete.get_json()["chatIds"] == [stray]
    assert _put_chat(env, stray, _chat(stray, 2, KEY_ID), expected=1).status_code == 200
    assert _put_history(env, _history([chat_ids[0], deleted, stray], 5, KEY_ID), expected=4).status_code == 200
    assert _transition(env, "retire", 2).status_code == 200
    assert _formats(env, chat_id=stray) == [("account", "2")]


def test_rollback_needs_every_document_back_in_wallet_format(env):
    chat_ids = _seed_legacy(env, 1)
    chat_id = chat_ids[0]
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    assert _put_chat(env, chat_id, _chat(chat_id, 2, KEY_ID), expected=1).status_code == 200
    # Before commit too, the server never restores older wallet-format copies over account format.
    incomplete = _transition(env, "rollback", 1)
    assert _code(incomplete) == (409, "ROLLBACK_INCOMPLETE")
    assert incomplete.get_json()["chatIds"] == [chat_id] and incomplete.get_json()["history"] is False
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    assert _code(_transition(env, "reopen", 1, token_hash=None)) == (400, None)
    reopened = _transition(env, "reopen", 1).get_json()
    assert reopened["storageEpoch"] == "migrating" and reopened["manifest"]["rollbackPending"] is True
    # Only the reopening device's token lets a wallet-format write replace an account-format version.
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3), expected=2, token="cd" * 32)) == (426, "UPGRADE_REQUIRED")
    assert _put_chat(env, chat_id, _chat(chat_id, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    assert _transition(env, "rollback", 2).get_json() == {"storageEpoch": "legacy", "manifest": None}
    assert _formats(env, chat_id=chat_id) == [("legacy", "3"), ("legacy", "1")]
    assert env.fake.objects(type=MANIFEST) == []
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 4, KEY_ID), expected=3)) == (409, "ACCOUNT_KEYS_NOT_ACTIVE")
    assert _code(_transition(env, "rollback", 2)) == (409, "INVALID_TRANSITION")


def test_rollback_after_commit_keeps_post_commit_writes(env):
    """L3: an account-format write by a device that still believes the account is committed."""
    chat_ids = _commit_one_chat(env)
    chat_id = chat_ids[0]
    assert _code(_transition(env, "rollback", 2)) == (409, "INVALID_TRANSITION")
    reopened = _transition(env, "reopen", 2).get_json()["manifest"]
    assert reopened["everCommitted"] is True and reopened["rollbackPending"] is True and reopened["committedAt"] is None
    assert reopened["rollbackTokenHash"] == ROLLBACK_HASH
    assert _put_chat(env, chat_id, _chat(chat_id, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    assert _put_history(env, _history(chat_ids, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    assert _put_chat(env, chat_id, _chat(chat_id, 4, KEY_ID), expected=3).status_code == 200
    incomplete = _transition(env, "rollback", 3)
    assert _code(incomplete) == (409, "ROLLBACK_INCOMPLETE") and incomplete.get_json()["chatIds"] == [chat_id]
    assert _formats(env, chat_id=chat_id)[0] == ("account", "4")
    assert _put_chat(env, chat_id, _chat(chat_id, 5), expected=4, token=ROLLBACK_TOKEN).status_code == 200
    assert _transition(env, "rollback", 3).get_json()["storageEpoch"] == "legacy"
    assert _formats(env, chat_id=chat_id) == [("legacy", "5"), ("legacy", "3")]


def test_retire_keeps_current_versions_and_resumes_an_interrupted_cleanup(env, monkeypatch):
    chat_ids = _commit_one_chat(env)
    assert _code(_transition(env, "retire", 1)) == (409, "REVISION_CONFLICT")
    stale_legacy = [record["id"] for record in env.fake.objects(user_id=USER) if record["keyvalues"].get("format") == "legacy"]
    # Both a legacy version and the committed manifest object fail to delete the first time.
    failing = {stale_legacy[0], env.fake.objects(type=MANIFEST)[0]["id"]}
    real_delete = env.fake.delete
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.rsplit("/", 1)[-1] in failing else real_delete(url, **kw))
    interrupted = _transition(env, "retire", 2)
    assert _code(interrupted) == (503, "STORAGE_UNAVAILABLE")
    state = _state(env)
    assert state["storageEpoch"] == "retired" and state["manifest"]["cleanupPending"] is True
    assert [wrap["kind"] for wrap in state["manifest"]["wraps"]] == ["recovery"]
    monkeypatch.setattr(env.fake, "delete", real_delete)
    finished = _transition(env, "retire", 3)
    assert finished.status_code == 200
    manifest = finished.get_json()["manifest"]
    assert manifest["cleanupPending"] is False and manifest["revision"] == 4 and manifest["retiredAt"]
    assert {record["keyvalues"]["format"] for record in env.fake.objects(user_id=USER) if record["keyvalues"]["type"] != MANIFEST} == {"account"}
    assert len(env.fake.objects(type=MANIFEST)) == 1
    assert _transition(env, "retire", 4).get_json()["manifest"]["revision"] == 4
    assert _code(_transition(env, "rollback", 4)) == (409, "INVALID_TRANSITION")
    assert _code(_transition(env, "reopen", 4)) == (409, "INVALID_TRANSITION")
    assert _code(_put_chat(env, chat_ids[0], _chat(chat_ids[0], 3))) == (426, "UPGRADE_REQUIRED")
    assert _put_manifest(env, _manifest(), 4).get_json()["manifest"]["revision"] == 5
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 3, KEY_ID), expected=2).status_code == 200


@pytest.fixture
def wallet(env, monkeypatch):
    from eth_account import Account
    from eth_account.messages import encode_defunct

    monkeypatch.setattr(app_module, "_require_user_auth", REAL_REQUIRE_USER_AUTH)
    account = Account.create()

    def sign(action: str, body: bytes | None = None) -> dict:
        ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        message = f"Pryv TEE | action={action} | nonce={uuid.uuid4()} | ts={ts}"
        if body is not None:
            message += f" | body={hashlib.sha256(body).hexdigest()}"
        signature = Account.sign_message(encode_defunct(text=message), account.key).signature.hex()
        return {
            "x-wallet-address": account.address,
            "x-pryv-tee-auth-message": message,
            "x-pryv-tee-auth-signature": signature if signature.startswith("0x") else "0x" + signature,
        }

    return salt_wallet_address(account.address.lower()), sign


def test_wallet_auth_binds_the_body_and_the_transition_and_shares_nonces(env, wallet, tmp_path):
    user, sign = wallet

    def send(method, path, payload, headers):
        return env.client.open(path, method=method, data=payload, headers={**headers, "Content-Type": "application/json"})

    create = json.dumps({"userId": user, "expectedRevision": 0, "manifest": _manifest()}).encode()
    assert _code(send("PUT", "/v2/account-keys", create, sign("account_keys_write"))) == (403, "BODY_MISMATCH")
    other = json.dumps({"userId": user, "expectedRevision": 0, "manifest": _manifest(key_id="b" * 32)}).encode()
    assert _code(send("PUT", "/v2/account-keys", other, sign("account_keys_write", create))) == (403, "BODY_MISMATCH")
    headers = sign("account_keys_write", create)
    assert send("PUT", "/v2/account-keys", create, headers).status_code == 200
    assert _code(send("PUT", "/v2/account-keys", create, headers)) == (403, "NONCE_REPLAY")

    commit = json.dumps({"userId": user, "transition": "commit", "expectedRevision": 1, "inventory": _inventory(0, {})}).encode()
    retire = json.dumps({"userId": user, "transition": "retire", "expectedRevision": 1}).encode()
    assert _code(send("POST", "/v2/storage-epoch", retire, sign("storage_epoch_commit", retire))) == (403, "ACTION_MISMATCH")
    assert _code(send("POST", "/v2/storage-epoch", commit, sign("storage_epoch_write", commit))) == (403, "ACTION_MISMATCH")
    # The other routes keep the old message format.
    assert env.client.get("/v2/account-keys", query_string={"userId": user}, headers=sign("account_keys_read")).status_code == 200

    # Every worker process of the instance sees the same nonces.
    nonce = str(uuid.uuid4())
    assert wallet_auth._nonce_record(nonce, wallet_auth.now()) == "recorded"
    other_worker = subprocess.run(
        [sys.executable, "-c", f"import wallet_auth; print(wallet_auth._nonce_record({nonce!r}, wallet_auth.now()))"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.getcwd()},
        check=True,
    )
    assert other_worker.stdout.strip() == "replayed"
    os.environ["PRYV_WALLET_AUTH_STATE_DIR"] = str(tmp_path / "not-a-dir")
    (tmp_path / "not-a-dir").write_text("blocks the store")
    assert wallet_auth._nonce_record(str(uuid.uuid4()), wallet_auth.now()) == "unavailable"


def _signer():
    """A throwaway wallet that signs messages it is given, for tests that shape the message."""
    from eth_account import Account
    from eth_account.messages import encode_defunct

    account = Account.create()

    def headers(message: str) -> dict:
        signature = Account.sign_message(encode_defunct(text=message), account.key).signature.hex()
        return {
            "x-wallet-address": account.address,
            "x-pryv-tee-auth-message": message,
            "x-pryv-tee-auth-signature": signature if signature.startswith("0x") else "0x" + signature,
        }

    return salt_wallet_address(account.address.lower()), headers


def _message(action: str, nonce: str | None = None, extra: str = "") -> str:
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return f"Pryv TEE | action={action} | nonce={nonce or uuid.uuid4()} | ts={ts}{extra}"


def test_the_nonce_store_takes_only_short_nonces_and_admits_a_bounded_rate(env, wallet, monkeypatch):
    _user, _sign = wallet  # real wallet auth
    user, headers = _signer()

    def read(message):
        return env.client.get("/v2/account-keys", query_string={"userId": user}, headers=headers(message))

    assert _code(read(_message("account_keys_read", extra=" | pad=" + "x" * 1024))) == (403, "INVALID_MESSAGE")
    for nonce in ("a" * 65, "not/a-uuid", "x\\u00e9"):
        assert _code(read(_message("account_keys_read", nonce=nonce))) == (403, "INVALID_NONCE"), nonce
    assert read(_message("account_keys_read")).status_code == 200
    db = sqlite3.connect(Path(os.environ["PRYV_WALLET_AUTH_STATE_DIR"]) / "nonces.sqlite3")
    tables = {name: sql for name, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")}
    assert set(tables) == {"nonces"} and "WITHOUT ROWID" in tables["nonces"]
    assert {len(row[0]) for row in db.execute("SELECT hash FROM nonces")} == {16}  # no nonce text is stored

    # Per wallet, then across all wallets of the instance: refused for now, never evicted.
    monkeypatch.setattr(wallet_auth, "NONCE_MAX_PER_WALLET_PER_MINUTE", 2)
    assert read(_message("account_keys_read")).status_code == 200
    assert _code(read(_message("account_keys_read"))) == (429, "RATE_LIMITED")
    other, other_headers = _signer()
    monkeypatch.setattr(wallet_auth, "NONCE_MAX_INSERTS_PER_SECOND", 1)
    second = env.client.get("/v2/account-keys", query_string={"userId": other}, headers=other_headers(_message("account_keys_read")))
    assert _code(second) == (429, "RATE_LIMITED")


def test_chat_writes_bind_their_body_and_each_route_has_its_own_action(env, wallet):
    user, sign = wallet
    chat_id, other = str(uuid.uuid4()), str(uuid.uuid4())

    def send(method, path, payload, headers):
        return env.client.open(path, method=method, data=payload, headers={**headers, "Content-Type": "application/json"})

    mine = json.dumps({"userId": user, "chatId": chat_id, "document": _chat(chat_id, 1)}).encode()
    theirs = json.dumps({"userId": user, "chatId": other, "document": _chat(other, 1)}).encode()
    signed = sign("chat_write", mine)
    assert _code(send("PUT", "/v2/chat", theirs, signed)) == (403, "BODY_MISMATCH")
    assert _code(send("PUT", "/v2/chat", mine, sign("chat_write"))) == (403, "BODY_MISMATCH")
    assert send("PUT", "/v2/chat", mine, signed).status_code == 200
    history = json.dumps({"userId": user, "document": _history([chat_id], 1)}).encode()
    activate = json.dumps({"userId": user}).encode()
    assert _code(send("PUT", "/v2/chat-history", history, sign("chat_mode_activate", history))) == (403, "ACTION_MISMATCH")
    assert _code(send("POST", "/v2/chat-mode/activate", activate, sign("chat_history_write", activate))) == (403, "ACTION_MISMATCH")
    assert send("PUT", "/v2/chat-history", history, sign("chat_history_write", history)).status_code == 200
    pin = json.dumps({"userId": user, "chatId": chat_id}).encode()
    for path, action in (("/chat-history/pin", "chat_history_pin"), ("/chat-history/unpin", "chat_history_unpin")):
        assert _code(send("POST", path, pin, sign("chat_history_write"))) == (403, "ACTION_MISMATCH"), path
        assert _code(send("POST", path, pin, sign(action))) == (403, "BODY_MISMATCH"), path
    branch = json.dumps({"userId": user, "sourceChatId": chat_id, "branchFromMessageId": "message-0001", "newChatId": other}).encode()
    assert _code(send("POST", "/chat/branch", branch, sign("chat_write", branch))) == (403, "ACTION_MISMATCH")


def test_legacy_deletes_never_touch_v2_storage(env, monkeypatch):
    env.app.config.update(PNT_CHATS_GROUP_ID="grp-plain-chats", PNT_CHAT_HISTORIES_GROUP_ID="grp-plain-history")
    chat_ids = _seed_legacy(env, 2)
    plain = {"group_id": "grp-plain-chats", "keyvalues": {"user_id": USER, "chat_id": chat_ids[0]}, "name": "chat.json"}
    _upload(env, plain, {})
    v2_objects = len(env.fake.objects(type="encrypted_chat_v2")) + len(env.fake.objects(type="encrypted_chat_history_v2"))

    # An account with encrypted chats is told to use the V2 routes, never a silent 204.
    assert _code(env.client.delete("/chats?storage=all", json={"userId": USER})) == (409, "USE_V2_DELETE")
    assert _code(env.client.delete("/chat", json={"userId": USER, "chatId": chat_ids[1]})) == (409, "USE_V2_DELETE")
    assert len(env.fake.objects(type="encrypted_chat_v2")) + len(env.fake.objects(type="encrypted_chat_history_v2")) == v2_objects
    # Its pre-V2 plaintext leftovers go through DELETE /v2/chats with scope "plaintext".
    assert env.client.delete("/v2/chats", json={"userId": USER, "scope": "plaintext"}).status_code == 200
    assert len(env.fake.objects(type="encrypted_chat_v2")) + len(env.fake.objects(type="encrypted_chat_history_v2")) == v2_objects
    assert [r for r in env.fake.objects(user_id=USER) if r["group_id"] == "grp-plain-chats"] == []

    # For a legacy account, `storage` in the query string is ignored, plaintext objects only are
    # deleted, and a failed plaintext listing is reported, never 204.
    monkeypatch.setattr(pinata_module, "has_encrypted_chat_data", lambda _user_id: False)
    _upload(env, plain, {})
    assert env.client.delete("/chats?storage=all", json={"userId": USER}).status_code == 204
    assert [r for r in env.fake.objects(user_id=USER) if r["group_id"] == "grp-plain-chats"] == []
    real_list = env.fake._list
    monkeypatch.setattr(env.fake, "_list", lambda params: FakeResponse(502, {}) if params.get("group") == "grp-plain-chats" else real_list(params))
    assert _code(env.client.delete("/chat", json={"userId": USER, "chatId": chat_ids[0]})) == (503, "STORAGE_UNAVAILABLE")


def test_user_lookups_fail_closed_and_a_manifest_keeps_the_account_encrypted(env, monkeypatch):
    env.app.config.update(PNT_USERS="grp-users")
    env.fake.groups["users"] = "grp-users"
    monkeypatch.setattr(pinata_module, "_user_cache", pinata_module.TTLCache(ttl_seconds=0, max_size=10))
    assert env.client.post("/v2/chat-mode/activate", json={"userId": USER}).status_code == 200
    real_list = env.fake._list
    monkeypatch.setattr(env.fake, "_list", lambda params: FakeResponse(429, {}) if params.get("group") == "grp-users" else real_list(params))
    with env.app.test_request_context("/"):
        with pytest.raises(pinata_module.UserLookupError):
            pinata_module.get_user(USER)
        app_module._finalize_user_spend_best_effort(USER, "gpt-test", 0.01, "req-1")  # saves nothing
    monkeypatch.setattr(env.fake, "_list", real_list)
    assert len([r for r in env.fake.objects(user_id=USER) if r["group_id"] == "grp-users"]) == 1
    with env.app.test_request_context("/"):
        assert pinata_module.is_user_encrypted_chat_v2_enabled(USER) is True
        # Without the flag, stored encrypted data keeps /prompt and the legacy routes encrypted-only:
        # here the activation marker, before any chat or manifest exists.
        assert pinata_module.is_encrypted_chat_only(USER, {}) is True


def test_documents_and_exports_have_size_limits(env, monkeypatch):
    chat_ids = _seed_legacy(env, 2)
    monkeypatch.setattr(app_module, "MAX_ENCRYPTED_CHAT_BYTES", 2048)
    monkeypatch.setattr(app_module, "MAX_ENCRYPTED_HISTORY_BYTES", 2048)
    big = _chat(chat_ids[0], 2)
    big["messages"][0]["content"]["ciphertext"] = "A" * 4096
    assert _code(_put_chat(env, chat_ids[0], big, expected=1)) == (413, "DOCUMENT_TOO_LARGE")
    big_history = _history(chat_ids * 20, 2)
    assert _code(_put_history(env, big_history, expected=1)) == (413, "DOCUMENT_TOO_LARGE")
    monkeypatch.setattr(pinata_module, "MAX_EXPORT_CHATS", 1)
    for query in ({"inventory": "indexed"}, {}):
        export = env.client.get("/v2/chat-export", query_string={"userId": USER, **query})
        assert _code(export) == (413, "EXPORT_TOO_LARGE"), query


def test_the_plain_export_checks_the_chat_id_too(env):
    chat_id, other = str(uuid.uuid4()), str(uuid.uuid4())
    assert _put_chat(env, chat_id, _chat(chat_id, 1), expected=0).status_code == 200
    record = {"group_id": "grp-chats", "name": "chat.json",
              "keyvalues": {"type": "encrypted_chat_v2", "user_id": USER, "chat_id": chat_id, "revision": "2", "format": "legacy"}}
    _upload(env, record, app_module.snakeize_json(_chat(other, 2)))
    fresh = env.client.get("/v2/chat", query_string={"userId": USER, "chatId": chat_id, "fresh": "1"})
    assert _code(fresh) == (502, "CHAT_ID_MISMATCH")
    export = env.client.get("/v2/chat-export", query_string={"userId": USER, "chatId": chat_id})
    assert _code(export) == (502, "CHAT_ID_MISMATCH")


def test_partial_deletes_never_expose_an_older_manifest_or_leave_account_versions(env, monkeypatch):
    chat_ids = _commit_one_chat(env)
    chat_id = chat_ids[0]
    committed = env.fake.objects(type=MANIFEST)[0]["id"]
    real_delete = env.fake.delete
    failing = {committed}
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.rsplit("/", 1)[-1] in failing else real_delete(url, **kw))
    assert _transition(env, "reopen", 2).status_code == 200
    assert len(env.fake.objects(type=MANIFEST)) == 2  # the committed object failed to unpin
    assert _put_chat(env, chat_id, _chat(chat_id, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    assert _put_history(env, _history(chat_ids, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    # The committed object goes first and fails again: the current (reopened) manifest stays.
    assert _code(_transition(env, "rollback", 3)) == (503, "STORAGE_UNAVAILABLE")
    state = _state(env)
    assert state["storageEpoch"] == "migrating" and state["manifest"]["rollbackPending"] is True
    failing.clear()
    assert _transition(env, "rollback", 3).get_json() == {"storageEpoch": "legacy", "manifest": None}
    assert env.fake.objects(type=MANIFEST) == []


def test_a_failed_account_version_delete_keeps_the_rollback_open(env, monkeypatch):
    chat_ids = _commit_one_chat(env)
    real_delete = env.fake.delete
    failing: set[str] = set()
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.rsplit("/", 1)[-1] in failing else real_delete(url, **kw))
    assert _transition(env, "reopen", 2).status_code == 200
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    assert _put_history(env, _history(chat_ids, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200
    failing.update(r["id"] for r in env.fake.objects(user_id=USER) if r["keyvalues"].get("format") == "account")
    assert _code(_transition(env, "rollback", 3)) == (503, "STORAGE_UNAVAILABLE")
    assert _state(env)["storageEpoch"] == "migrating"
    failing.clear()
    assert _transition(env, "rollback", 3).status_code == 200
    assert {r["keyvalues"].get("format") for r in env.fake.objects(user_id=USER)} == {"legacy"}


def test_create_is_refused_while_account_format_versions_exist(env):
    _commit_one_chat(env)
    hidden = env.fake.objects(type=MANIFEST)[0]
    env.fake.files.pop(hidden["id"])  # storage withholds the manifest
    assert _state(env) == {"storageEpoch": "legacy", "manifest": None}
    assert _code(_put_manifest(env, _manifest(key_id="f" * 32), 0)) == (409, "ACCOUNT_FORMAT_DATA_EXISTS")


def test_a_repeated_page_token_fails_closed(env, monkeypatch):
    monkeypatch.setattr(env.fake, "_list", lambda params: FakeResponse(200, {"data": {"files": [{"id": "x", "cid": "y"}], "next_page_token": "again"}}))
    assert _code(env.client.get("/v2/account-keys", query_string={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")


def test_gateway_errors_are_never_cached_and_the_cid_cache_is_bounded_by_bytes(env, monkeypatch):
    _seed_legacy(env, 1)
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    manifest_cid = env.fake.objects(type=MANIFEST)[0]["cid"]
    pinata_module._cid_json_cache.invalidate(manifest_cid)
    real_get = env.fake.get
    failing = {manifest_cid}

    def get(url, params=None, **kw):
        cid = str(url).split("?")[0].rsplit("/", 1)[-1]
        if "gateway.fake" in str(url) and cid in failing:
            failing.discard(cid)
            return FakeResponse(502, {"error": {"message": "bad gateway"}})
        return real_get(url, params=params, **kw)

    monkeypatch.setattr(env.fake, "get", get)
    assert _code(env.client.get("/v2/account-keys", query_string={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")
    assert env.client.get("/v2/account-keys", query_string={"userId": USER}).status_code == 200

    cache = pinata_module._ByteBoundedTTLCache(ttl_seconds=60, max_size=10, max_bytes=100)
    cache.set("a", 1, 60)
    cache.set("b", 2, 60)  # over the byte bound: the least recently used entry goes
    cache.set("huge", 3, 101)  # never cached
    assert (cache.get("a"), cache.get("b"), cache.get("huge")) == (None, 2, None)


def test_a_replayed_reopen_manifest_unlocks_nothing_without_the_rollback_token(env):
    """The formal model's trace: commit, reopen, commit again, then storage replays the reopen manifest."""
    chat_ids = _commit_one_chat(env)
    chat_id = chat_ids[0]
    assert _transition(env, "reopen", 2).status_code == 200
    reopen_record = env.fake.objects(type=MANIFEST)[0]
    reopen_document = env.fake.document(reopen_record)
    assert reopen_document["rollback_pending"] is True and reopen_document["rollback_token_hash"] == ROLLBACK_HASH
    # The device abandons the rollback; the account is committed again.
    assert _transition(env, "commit", 3, _inventory(2, {chat_id: 2})).get_json()["manifest"]["rollbackTokenHash"] is None
    _upload(env, reopen_record, reopen_document)  # storage serves the reopen manifest as the newest
    assert _state(env)["manifest"]["rollbackPending"] is True
    # A device without the token cannot write the wallet format over the account-format chat.
    assert _code(_put_chat(env, chat_id, _chat(chat_id, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    assert _code(_put_history(env, _history(chat_ids, 3), expected=2)) == (426, "UPGRADE_REQUIRED")
    # Residual (docs/ACCOUNT_KEYS.md §12): only the device that holds the old token could.
    assert _put_chat(env, chat_id, _chat(chat_id, 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200


def test_a_rate_limited_request_says_when_to_retry(env, wallet, monkeypatch):
    user, sign = wallet
    monkeypatch.setattr(wallet_auth, "NONCE_MAX_PER_WALLET_PER_MINUTE", 1)
    assert env.client.get("/v2/account-keys", query_string={"userId": user}, headers=sign("account_keys_read")).status_code == 200
    limited = env.client.get("/v2/account-keys", query_string={"userId": user}, headers=sign("account_keys_read"))
    assert _code(limited) == (429, "RATE_LIMITED")
    wait = int(limited.headers["Retry-After"])
    assert 1 <= wait <= 60 and limited.get_json()["retryAfter"] == wait


def test_every_signed_route_reports_a_rate_limit_and_an_unusable_nonce_store(env, wallet, monkeypatch, tmp_path):
    """The migration client waits on 429 and 503 and gives up on anything else."""
    user, sign = wallet
    chat_id = str(uuid.uuid4())
    message = {"id": chat_id, "content": "hi", "role": "user", "createdAt": T0}
    routes = [
        ("PUT", "/v2/chat", {"chatId": chat_id, "document": {"a": 1}}, "chat_write"),
        ("PUT", "/v2/chat-history", {"document": {"a": 1}}, "chat_history_write"),
        ("PUT", "/v2/account-keys", {"expectedRevision": 0, "manifest": {}}, "account_keys_write"),
        ("POST", "/v2/storage-epoch", {"transition": "commit", "expectedRevision": 1}, "storage_epoch_commit"),
        ("DELETE", "/v2/chat", {"chatId": chat_id}, "chat_delete_v2"),
        ("DELETE", "/v2/chats", {}, "chats_delete_v2"),
        ("POST", "/v2/chat-mode/activate", {}, "chat_mode_activate"),
        ("POST", "/chat/branch", {"sourceChatId": chat_id, "branchFromMessageId": chat_id, "newChatId": str(uuid.uuid4())}, "chat_branch"),
        ("POST", "/pii/preview", {"chatId": chat_id, "modelId": app_module.DEFAULT_MODEL_ID, "message": message}, "pii_preview"),
        ("DELETE", "/account", {}, "account_delete"),
        ("GET", "/chat", None, "chat_read"),
        ("GET", "/user-hash", None, "user_hash"),
        ("GET", "/api/v1/keys", None, "list"),
    ]

    def send(method, path, payload, action):
        body = json.dumps({"userId": user, **payload}).encode() if payload is not None else b""
        headers = sign(action, body)
        query = {"userId": user, "chatId": chat_id, "walletAddress": headers["x-wallet-address"],
                 "message": headers["x-pryv-tee-auth-message"], "signature": headers["x-pryv-tee-auth-signature"]}
        kwargs = {"data": body, "content_type": "application/json"} if payload is not None else {"query_string": query}
        return env.client.open(path, method=method, headers=headers, **kwargs)

    def code(response):
        body = response.get_json()
        return body["error"]["code"] if isinstance(body["error"], dict) else body["code"]

    env.app.config["PROPAGATE_EXCEPTIONS"] = False
    monkeypatch.setattr(wallet_auth, "NONCE_MAX_PER_WALLET_PER_MINUTE", 1)
    assert env.client.get("/v2/account-keys", query_string={"userId": user}, headers=sign("account_keys_read")).status_code == 200
    for route in routes:
        limited = send(*route)
        assert (limited.status_code, code(limited)) == (429, "RATE_LIMITED"), route
        assert 1 <= int(limited.headers["Retry-After"]) <= 60, route

    (tmp_path / "a-file").write_text("blocks the store")
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path / "a-file"))
    for route in routes:
        refused = send(*route)
        assert (refused.status_code, code(refused)) == (503, "NONCE_STORE_UNAVAILABLE"), route


def test_the_indexed_export_pages_from_one_listing_and_checks_consistency(env, monkeypatch):
    chat_ids = _seed_legacy(env, 5)
    env.fake.files.pop(env.fake.objects(chat_id=chat_ids[1])[0]["id"])  # a deleted, still-listed chat
    lists = {"n": 0}
    real_list = env.fake._list
    monkeypatch.setattr(env.fake, "_list", lambda params: lists.update(n=lists["n"] + 1) or real_list(params))

    def page(cursor=None, limit=2):
        query = {"userId": USER, "inventory": "indexed", "limit": str(limit)}
        return env.client.get("/v2/chat-export", query_string={**query, **({"cursor": cursor} if cursor else {})})

    pages, cursor = [], None
    while True:
        body = page(cursor).get_json()
        pages.append(body)
        cursor = body["nextCursor"]
        if cursor is None:
            break
    assert [len(p["chats"]) + len(p["missingChatIds"]) for p in pages] == [2, 2, 1]
    assert "history" in pages[0] and all("history" not in p for p in pages[1:])
    assert [c["chatId"] for p in pages for c in p["chats"]] == [c for c in chat_ids if c != chat_ids[1]]
    assert [m for p in pages for m in p["missingChatIds"]] == [chat_ids[1]]
    assert lists["n"] < 20  # a few listings per page, not two per chat

    # A chat served on an earlier page changes before the last page: start again.
    first = page(limit=4).get_json()
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 2), expected=1).status_code == 200
    assert _code(page(first["nextCursor"], limit=4)) == (409, "EXPORT_CHANGED")
    # The history changes between pages: start again.
    first = page(limit=1).get_json()
    assert _put_history(env, _history(chat_ids, 2), expected=1).status_code == 200
    assert _code(page(first["nextCursor"], limit=1)) == (409, "EXPORT_CHANGED")
    assert page("not-a-cursor").status_code == 400
    assert page(limit=501).status_code == 400


def test_retire_waits_for_the_plaintext_cleanup(env):
    env.app.config.update(PNT_CHATS_GROUP_ID="grp-plain-chats", PNT_CHAT_HISTORIES_GROUP_ID="grp-plain-history")
    _commit_one_chat(env)
    _upload(env, {"group_id": "grp-plain-chats", "keyvalues": {"user_id": USER, "chat_id": "plain-chat-0001"}, "name": "chat.json"}, {})
    refused = _transition(env, "retire", 2)
    assert _code(refused) == (409, "RETIRE_INCOMPLETE") and refused.get_json()["legacyPlaintext"] is True
    assert env.client.delete("/v2/chats", json={"userId": USER, "scope": "plaintext"}).status_code == 200
    assert _transition(env, "retire", 2).get_json()["storageEpoch"] == "retired"


def test_one_stuck_object_blocks_only_its_own_document(env, monkeypatch):
    chat_ids = _seed_legacy(env, 4)
    stuck = env.fake.objects(chat_id=chat_ids[0])[0]["id"]
    real_delete = env.fake.delete
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.endswith("/" + stuck) else real_delete(url, **kw))
    assert _code(env.client.delete("/v2/chats", json={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")
    assert [r["id"] for r in env.fake.objects(type="encrypted_chat_v2")] == [stuck]  # every other chat went


def test_retire_attempts_every_stale_version_then_verifies(env, monkeypatch):
    chat_ids = _seed_legacy(env, 3)
    assert _put_manifest(env, _manifest(), 0).status_code == 200
    for chat_id in chat_ids:
        assert _put_chat(env, chat_id, _chat(chat_id, 2, KEY_ID), expected=1).status_code == 200
    assert _put_history(env, _history(chat_ids, 2, KEY_ID), expected=1).status_code == 200
    assert _transition(env, "commit", 1, _inventory(2, {c: 2 for c in chat_ids})).status_code == 200
    stuck = [r for r in env.fake.objects(user_id=USER) if r["keyvalues"].get("format") == "legacy"][0]["id"]
    real_delete = env.fake.delete
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.endswith("/" + stuck) else real_delete(url, **kw))
    assert _code(_transition(env, "retire", 2)) == (503, "STORAGE_UNAVAILABLE")
    assert [r["id"] for r in env.fake.objects(user_id=USER) if r["keyvalues"].get("format") == "legacy"] == [stuck]


def test_a_default_user_for_an_account_with_encrypted_chats_keeps_it_encrypted(env, monkeypatch):
    env.app.config.update(PNT_USERS="grp-users")
    env.fake.groups["users"] = "grp-users"
    monkeypatch.setattr(pinata_module, "_user_cache", pinata_module.TTLCache(ttl_seconds=0, max_size=10))
    with env.app.test_request_context("/"):
        assert not pinata_module.get_user(USER)[0].get("encrypted_chat_v2_enabled")  # a new account
    _seed_legacy(env, 1)
    with env.app.test_request_context("/"):
        user, file_id = pinata_module.get_user(USER)  # encrypted chats, no record listed
        assert file_id is None and user["encrypted_chat_v2_enabled"] is True
        app_module._finalize_user_spend_best_effort(USER, "gpt-test", 0.01, "req-1")
        saved, _ = pinata_module.get_user(USER)
    assert saved["encrypted_chat_v2_enabled"] is True  # a saved default can never turn it back to plaintext
    assert env.client.get("/user", query_string={"userHash": USER}).get_json()["user"]["encryptedChatV2Enabled"] is True


def test_the_encrypted_only_check_fails_closed_and_get_user_reports_it(env, monkeypatch):
    env.app.config.update(PNT_USERS="grp-users")
    env.fake.groups["users"] = "grp-users"
    with env.app.test_request_context("/"):
        pinata_module.save_user(pinata_module.create_new_user(), USER)  # a record without the flag
    _seed_legacy(env, 1)
    with env.app.test_request_context("/"):
        assert pinata_module.is_encrypted_chat_only(USER, {}) is True  # stored history, no flag
    assert env.client.get("/user", query_string={"userHash": USER}).get_json()["user"]["encryptedChatV2Enabled"] is True
    monkeypatch.setattr(pinata_module, "setup_pinata", lambda: None)
    with env.app.test_request_context("/"):
        env.app.config.pop("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID")
        with pytest.raises(pinata_module.StorageEpochError) as failed:
            pinata_module.is_encrypted_chat_only(USER, {})
    assert failed.value.status == 503


def test_the_server_honours_a_rollback_token_for_24_hours(env, monkeypatch):
    chat_ids = _commit_one_chat(env)
    assert _transition(env, "reopen", 2).get_json()["manifest"]["rollbackStartedAt"]
    started = pinata_module.now()
    monkeypatch.setattr(pinata_module, "now", lambda: started + pinata_module.ROLLBACK_TOKEN_TTL_MS + 1)
    assert _code(_put_chat(env, chat_ids[0], _chat(chat_ids[0], 3), expected=2, token=ROLLBACK_TOKEN)) == (426, "UPGRADE_REQUIRED")
    monkeypatch.setattr(pinata_module, "now", lambda: started + 1000)
    assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 3), expected=2, token=ROLLBACK_TOKEN).status_code == 200


def test_verify_legacy_refuses_a_withheld_manifest(env):
    _commit_one_chat(env)
    env.fake.files.pop(env.fake.objects(type=MANIFEST)[0]["id"])
    query = {"userId": USER, "verifyLegacy": "1"}
    assert _state(env)["storageEpoch"] == "legacy"
    assert _code(env.client.get("/v2/account-keys", query_string=query)) == (503, "STORAGE_UNAVAILABLE")


def test_api_keys_cannot_write_or_delete_stored_chats(env):
    bearer = {"Authorization": "Bearer pk_live"}
    chat_id = str(uuid.uuid4())
    requests = [
        ("put", "/v2/chat", {"userId": USER, "chatId": chat_id, "document": _chat(chat_id, 1)}),
        ("put", "/v2/chat-history", {"userId": USER, "document": _history([chat_id], 1)}),
        ("post", "/v2/chat-mode/activate", {"userId": USER}),
        ("post", "/v2/storage-epoch", {"userId": USER, "transition": "commit", "expectedRevision": 1}),
        ("delete", "/account", {"userId": USER}),
        ("delete", "/chat", {"userId": USER, "chatId": chat_id}),
        ("delete", "/chats", {"userId": USER}),
        ("delete", "/chat-history", {"userId": USER}),
        ("delete", "/v2/chat", {"userId": USER, "chatId": chat_id}),
        ("delete", "/v2/chats", {"userId": USER}),
    ]
    for method, path, body in requests:
        assert _code(getattr(env.client, method)(path, json=body, headers=bearer)) == (403, "WALLET_AUTH_REQUIRED"), path
    read = env.client.get("/v2/account-keys", query_string={"userId": USER}, headers=bearer)
    assert _code(read) == (403, "WALLET_AUTH_REQUIRED")
    assert env.actions == []


def test_v2_deletes_remove_every_version_and_keep_the_manifest(env, monkeypatch):
    env.app.config.update(PNT_CHATS_GROUP_ID="grp-plain-chats", PNT_CHAT_HISTORIES_GROUP_ID="grp-plain-history")
    chat_ids = _commit_one_chat(env)
    other = str(uuid.uuid4())
    assert _put_chat(env, other, _chat(other, 1, KEY_ID), expected=0).status_code == 200
    # A plaintext copy of the same chat in the old chats group goes too.
    _upload(env, {"group_id": "grp-plain-chats", "keyvalues": {"user_id": USER, "chat_id": chat_ids[0]}, "name": "chat.json"}, {})
    assert len(env.fake.objects(chat_id=chat_ids[0])) == 3  # wallet-format anchor, account version, plaintext copy

    deleted = env.client.delete("/v2/chat", json={"userId": USER, "chatId": chat_ids[0]})
    assert deleted.status_code == 200 and deleted.get_json() == {"chatId": chat_ids[0], "deleted": True}
    assert env.actions[-1] == "chat_delete_v2"
    assert env.fake.objects(chat_id=chat_ids[0]) == []
    assert _formats(env, chat_id=other) == [("account", "1")]
    assert env.fake.objects(type="encrypted_chat_history_v2")  # the client drops the item itself (CAS)

    # Nothing is reported deleted while an object remains.
    stuck = env.fake.objects(chat_id=other)[0]["id"]
    real_delete = env.fake.delete
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.endswith("/" + stuck) else real_delete(url, **kw))
    assert _code(env.client.delete("/v2/chats", json={"userId": USER})) == (503, "STORAGE_UNAVAILABLE")
    monkeypatch.setattr(env.fake, "delete", real_delete)
    assert env.client.delete("/v2/chats", json={"userId": USER}).get_json() == {"deleted": True}
    assert env.actions[-1] == "chats_delete_v2"
    assert [record["keyvalues"]["type"] for record in env.fake.objects(user_id=USER)] == [MANIFEST]
    assert _state(env)["storageEpoch"] == "committed"


def test_v2_delete_signatures_bind_the_target_and_work_in_verified_only_mode(env, wallet, monkeypatch):
    user, sign = wallet
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    env.app.config.update(PNT_CHATS_GROUP_ID="grp-plain-chats", PNT_CHAT_HISTORIES_GROUP_ID="grp-plain-history")

    def send(path, payload, headers):
        return env.client.open(path, method="DELETE", data=payload, headers={**headers, "Content-Type": "application/json"})

    mine, theirs = (json.dumps({"userId": user, "chatId": str(uuid.uuid4())}).encode() for _ in range(2))
    everything = json.dumps({"userId": user}).encode()
    signed = sign("chat_delete_v2", mine)
    # A proxy holding a signed delete can neither retarget it nor turn it into another delete.
    assert _code(send("/v2/chat", theirs, signed)) == (403, "BODY_MISMATCH")
    assert _code(send("/v2/chats", everything, sign("chat_delete_v2", everything))) == (403, "ACTION_MISMATCH")
    assert _code(send("/v2/chat", mine, sign("chat_delete", mine))) == (403, "ACTION_MISMATCH")
    assert _code(send("/v2/chat", mine, sign("chat_delete_v2"))) == (403, "BODY_MISMATCH")
    assert send("/v2/chat", mine, signed).status_code == 200
    assert _code(send("/v2/chat", mine, signed)) == (403, "NONCE_REPLAY")
    assert send("/v2/chats", everything, sign("chats_delete_v2", everything)).status_code == 200
    # Verified-only mode refuses the legacy delete routes and keeps these.
    for path in ("/chat", "/chats", "/chat-history"):
        assert _code(send(path, mine, sign("chat_delete"))) == (403, "VERIFIED_INFERENCE_REQUIRED"), path


def test_account_deletion_pages_through_everything_and_reports_leftovers(env, monkeypatch):
    chat_ids = _commit_one_chat(env)
    for index in range(7):
        assert _put_chat(env, chat_ids[0], _chat(chat_ids[0], 3 + index, KEY_ID), expected=2 + index).status_code == 200
    extra = [str(uuid.uuid4()) for _ in range(5)]
    for chat_id in extra:
        assert _put_chat(env, chat_id, _chat(chat_id, 1, KEY_ID), expected=0).status_code == 200
    assert len(env.fake.objects(user_id=USER)) > env.fake.max_page_size * 3

    real_delete = env.fake.delete
    history_object = env.fake.objects(type="encrypted_chat_history_v2")[0]["id"]
    monkeypatch.setattr(env.fake, "delete", lambda url, **kw: FakeResponse(500, {}) if url.endswith("/" + history_object) else real_delete(url, **kw))
    failed = env.client.delete("/account", json={"userId": USER})
    assert failed.status_code == 503 and failed.get_json()["success"] is False and failed.get_json()["errors"]
    assert env.fake.objects(type=MANIFEST) and env.fake.objects(type="encrypted_chat_history_v2")
    assert env.fake.objects(type="encrypted_chat_v2") == []

    monkeypatch.setattr(env.fake, "delete", real_delete)
    with env.app.test_request_context("/"):
        result = pinata_module.delete_user_account(USER)
    assert result["success"] is True, result["errors"]
    assert env.fake.objects(user_id=USER) == []
