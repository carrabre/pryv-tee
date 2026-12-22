"""What storage keeps for an account, when storage fails and when the account's data is deleted.

The real app and storage code on the in-memory Pinata fake, with every storage group configured.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import httpx
import pytest

import api_auth
import app as app_module
import pinata as pinata_module
from pinata_fake import FakeResponse
from test_account_keys_storage import (  # noqa: F401 (env is a fixture)
    REAL_REQUIRE_USER_AUTH,
    T0,
    USER,
    _chat,
    _code,
    _commit_one_chat,
    _history,
    _put_chat,
    _put_history,
    _transition,
    env,
)
from test_prompt_job_recovery_contract import _ImmediateExecutor
from wallet_auth import WalletAuthResult

pytestmark = pytest.mark.encrypted_storage  # the real storage code

GROUPS = {
    "PNT_CHATS_GROUP_ID": ("chat_msgs", "grp-plain-chats"),
    "PNT_CHAT_HISTORIES_GROUP_ID": ("chat_histories", "grp-plain-history"),
    "PNT_PROMPT_JOBS_GROUP_ID": ("prompt_jobs", "grp-jobs"),
    "PNT_USERS": ("users", "grp-users"),
    "PNT_USER_SUBSCRIPTIONS_GROUP_ID": ("user_subscriptions", "grp-subscriptions"),
    "PNT_APPLE_IAP_EVENTS_GROUP_ID": ("apple_iap_events", "grp-apple-events"),
    "PNT_ERROR_LOGS": ("error_logs", "grp-error-logs"),
    "PNT_API_KEYS_GROUP_ID": ("api_keys", "grp-api-keys"),
    "PNT_API_BILLING_GROUP_ID": ("api_billing", "grp-api-billing"),
    "PNT_API_KEY_USAGE_GROUP_ID": ("api_key_usage", "grp-api-usage"),
}
READ_CACHES = (
    "_chat_file_cache", "_chat_payload_cache", "_chat_history_cache", "_user_cache", "_prompt_job_cache",
    "_subscription_cache", "_api_keys_cache", "_api_account_cache", "_api_ledger_cache", "_encrypted_chat_file_cache",
    "_encrypted_chat_payload_cache", "_encrypted_chat_history_cache",
)
MODEL = app_module.DEFAULT_MODEL_ID


@pytest.fixture
def full(env, monkeypatch):  # noqa: F811
    env.app.config.update({key: group_id for key, (_name, group_id) in GROUPS.items()})
    env.fake.groups.update({name: group_id for name, group_id in GROUPS.values()})
    env.app.config["PROPAGATE_EXCEPTIONS"] = False
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *_args, **_kwargs: 0.0)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    for name in ("PROMPT_FETCH_EXECUTOR", "PROMPT_JOB_EXECUTOR", "PROMPT_POST_EXECUTOR"):
        monkeypatch.setattr(app_module, name, _ImmediateExecutor())
    for name in ("_PROMPT_JOBS", "_PROMPT_JOBS_BY_REQUEST_ID", "_CHAT_OVERLAY"):
        monkeypatch.setattr(app_module, name, {})
    _forget_caches(monkeypatch)
    return env


def _forget_caches(monkeypatch):
    """What another worker process, or this one a minute later, would see."""
    for name in READ_CACHES:
        monkeypatch.setattr(pinata_module, name, pinata_module.TTLCache(ttl_seconds=60, max_size=1000))
    monkeypatch.setattr(pinata_module, "_cid_json_cache", pinata_module._ByteBoundedTTLCache(60, 1000, 1 << 24))


def _stored(env, group: str, **keyvalues) -> list[dict]:  # noqa: F811
    group_id = GROUPS[group][1]
    return [record for record in env.fake.objects(**keyvalues) if record["group_id"] == group_id]


def _message(content: str, role: str = "user") -> dict:
    return {"id": str(uuid.uuid4()), "content": content, "role": role, "created_at": app_module.now()}


def _plaintext_chat(env, *contents: str, user: str = USER) -> str:  # noqa: F811
    chat_id = str(uuid.uuid4())
    with env.app.test_request_context("/"):
        pinata_module.save_chat({"messages": [_message(text) for text in contents], "pii_parameters": {}}, user, chat_id)
        pinata_module.update_chat_history(user, chat_id, clean_context=contents[0])
    return chat_id


def _subscribed(env, user: str = USER, **record) -> None:  # noqa: F811
    record = {"subscription_id": "sub_1", "status": "active", "provider": "stripe", "tier": "basic",
              "plan_id": None, "current_period_start": T0, "current_period_end": T0 + 10**10, **record}
    with env.app.test_request_context("/"):
        pinata_module.save_user({**pinata_module.create_new_user(), "tier": "basic"}, user)
        pinata_module.replace_json(record, form_data={
            "network": "private", "group_id": GROUPS["PNT_USER_SUBSCRIPTIONS_GROUP_ID"][1],
            "keyvalues": json.dumps({"user_id": user}), "name": "stripe-subscription.json"})


def _prompt(env, chat_id: str, content: str, answer, monkeypatch, *, request_id=None, **body):  # noqa: F811
    """A legacy prompt; `answer` is the provider's text, or a generator function that yields words."""
    stream = answer if callable(answer) else lambda *_args, **_kwargs: iter([[answer]])
    monkeypatch.setattr(app_module, "stream_ai_response", stream)
    monkeypatch.setattr(app_module, "anonymize_prompt",
                        lambda text, *_args, **_kwargs: {"clean_prompt": text, "pii_parameters": {}})
    monkeypatch.setattr(app_module.time, "sleep", lambda *_args: None)
    message = _message(content)
    return env.client.post(
        "/prompt",
        json={"userId": USER, "chatId": chat_id, "modelId": MODEL, **body,
              "message": {"id": message["id"], "content": content, "role": "user", "createdAt": message["created_at"]}},
        headers={"Prefer": "respond-async", "X-Request-Id": request_id or f"req-{uuid.uuid4()}"},
    )


def _chat_texts(env, chat_id: str, monkeypatch) -> list[str]:  # noqa: F811
    _forget_caches(monkeypatch)
    response = env.client.get("/chat", query_string={"userId": USER, "chatId": chat_id})
    assert response.status_code == 200, response.get_json()
    return [message["content"] for message in response.get_json()["messages"]]


class Outage:
    """One kind of storage failure for the matching requests, a number of times (None: until lifted)."""

    def __init__(self, env, monkeypatch, *, listing=None, download=False, upload=None, times=None, error=None):  # noqa: F811
        self.times, self.hits, self.lifted = times, 0, False
        real_get, real_post = env.fake.get, env.fake.post
        failed = error or (lambda: FakeResponse(429, {"error": {"message": "Too Many Requests"}}))

        def hit() -> bool:
            if self.lifted or (self.times is not None and self.hits >= self.times):
                return False
            self.hits += 1
            return True

        def get(url, params=None, **kwargs):
            url = str(url)
            if url.endswith("/files/private") and listing and (params or {}).get("group") == _group_id(listing) and hit():
                return failed()
            if "gateway.fake" in url and download and hit():
                return failed()
            return real_get(url, params=params, **kwargs)

        def post(url, data=None, **kwargs):
            if str(url).endswith("/files") and upload and (data or {}).get("group_id") == _group_id(upload) and hit():
                return failed()
            return real_post(url, data=data, **kwargs)

        monkeypatch.setattr(env.fake, "get", get)
        monkeypatch.setattr(env.fake, "post", post)


def _group_id(key: str) -> str:
    return {"PNT_ENCRYPTED_CHATS_GROUP_ID": "grp-chats", "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID": "grp-history"}.get(
        key) or GROUPS[key][1]


def _connection_lost():
    raise OSError("connection reset")


# --- A storage error is an error, never an empty chat, "not found", "free" or "saved".


READS = {
    "/chat": "PNT_CHATS_GROUP_ID",
    "/chat-history": "PNT_CHAT_HISTORIES_GROUP_ID",
    "/v2/chat": "PNT_ENCRYPTED_CHATS_GROUP_ID",
    "/v2/chat-history": "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID",
    "/v2/chat-export": "PNT_ENCRYPTED_CHATS_GROUP_ID",
    "/subscription-status": "PNT_USER_SUBSCRIPTIONS_GROUP_ID",
    "/api/v1/keys": "PNT_API_KEYS_GROUP_ID",
}


@pytest.mark.parametrize("failure", ["listing refused", "connection lost", "download refused"])
@pytest.mark.parametrize("path", list(READS))
def test_a_failed_read_is_503(full, monkeypatch, path, failure):
    encrypted = path.startswith("/v2/")
    if encrypted:
        chat_id = str(uuid.uuid4())
        assert _put_chat(full, chat_id, _chat(chat_id, 1), expected=0).status_code == 200
        assert _put_history(full, _history([chat_id], 1), expected=0).status_code == 200
    else:
        chat_id = _plaintext_chat(full, "one")
    _subscribed(full)
    with full.app.test_request_context("/"):
        pinata_module.save_api_key(_api_key_record())
    monkeypatch.setattr(app_module, "verify_wallet_auth_message", lambda **_kwargs: WalletAuthResult(True, "OK"))
    monkeypatch.setattr(app_module, "salt_wallet_address", lambda *_args: USER)
    # Encrypted-only is decided elsewhere (and fails closed on its own); here the reads themselves fail.
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: encrypted)
    query = {"userId": USER, "chatId": chat_id, "walletAddress": "0x" + "1" * 40, "message": "m", "signature": "s"}
    if path == "/v2/chat-export":
        query.pop("chatId")
    assert full.client.get(path, query_string=query).status_code == 200

    _forget_caches(monkeypatch)
    Outage(full, monkeypatch, listing=None if failure == "download refused" else READS[path],
           download=failure == "download refused", error=_connection_lost if failure == "connection lost" else None)
    assert _code(full.client.get(path, query_string=query)) == (503, "STORAGE_UNAVAILABLE")


def _api_key_record(**changes) -> dict:
    return {"key_id": "key-0000000001", "key_index_hash": "a" * 64, "key_bcrypt_hash": None, "account_user_id": USER,
            "name": "ci", "created_at": T0, "last_used_at": None, "expires_at": None, "rate_limit_rpm": 60,
            "rate_limit_tpm": 1000, "daily_spend_limit_usd": None, "is_active": True, "metadata": {}, **changes}


@pytest.mark.parametrize("outage", [{"listing": "PNT_CHATS_GROUP_ID"}, {"download": True}])
def test_one_storage_error_during_a_prompt_never_replaces_the_chat(full, monkeypatch, outage):
    monkeypatch.setattr(app_module, "is_encrypted_chat_only", lambda *_args: False)
    _subscribed(full)
    chat_id = _plaintext_chat(full, *(f"turn {index}" for index in range(1, 7)))
    with full.app.test_request_context("/"):  # only the chat itself is not cached yet
        pinata_module.get_user(USER), pinata_module.get_user_subscription(USER)
    monkeypatch.setattr(pinata_module, "_chat_file_cache", pinata_module.TTLCache(60, 10))
    monkeypatch.setattr(pinata_module, "_chat_payload_cache", pinata_module.TTLCache(60, 10))
    if "download" in outage:
        chat_cid = _stored(full, "PNT_CHATS_GROUP_ID", chat_id=chat_id)[0]["cid"]
        pinata_module._cid_json_cache.invalidate(chat_cid)
    Outage(full, monkeypatch, times=1, **outage)
    asked = []
    refused = _prompt(full, chat_id, "turn 7", "never sent", monkeypatch)
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **_kwargs: asked.append(args) or iter([]))
    assert _code(refused) == (503, "STORAGE_UNAVAILABLE") and asked == []
    assert _chat_texts(full, chat_id, monkeypatch) == [f"turn {index}" for index in range(1, 7)]

    # The same while the answer is being saved: the save is retried on the stored chat.
    assert _prompt(full, chat_id, "turn 7", "turn 8", monkeypatch).status_code == 202
    assert _chat_texts(full, chat_id, monkeypatch) == [f"turn {index}" for index in range(1, 9)]


def test_a_storage_error_while_the_answer_is_saved_keeps_the_chat_and_its_list(full, monkeypatch):
    first, second = _plaintext_chat(full, "one"), _plaintext_chat(full, "two")
    _forget_caches(monkeypatch)
    monkeypatch.setattr(app_module.time, "sleep", lambda *_args: None)
    outage = Outage(full, monkeypatch, listing="PNT_CHATS_GROUP_ID", times=1)
    with full.app.test_request_context("/"):
        saved = app_module._persist_assistant_turn_sync_best_effort(
            user_id=USER, chat_id=first, assistant_message=_message("answer", "assistant"), clean_prompt=None, pii_parameters=None)
        assert saved == (True, None) and outage.hits == 1

        _forget_caches(monkeypatch)
        Outage(full, monkeypatch, listing="PNT_CHAT_HISTORIES_GROUP_ID", times=1)
        with pytest.raises(pinata_module.StorageEpochError):
            pinata_module.update_chat_history(USER, str(uuid.uuid4()), clean_context="third")
        _forget_caches(monkeypatch)
        assert {item["id"] for item in pinata_module.get_chat_history(USER)} == {first, second}
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: False)
    assert _chat_texts(full, first, monkeypatch) == ["one", "answer"]


def test_a_refused_upload_is_never_reported_or_served_as_saved(full, monkeypatch):
    chat_id = str(uuid.uuid4())
    assert _put_chat(full, chat_id, _chat(chat_id, 1)).status_code == 200  # the unconditional write of old clients
    outage = Outage(full, monkeypatch, upload="PNT_ENCRYPTED_CHATS_GROUP_ID")
    assert _code(_put_chat(full, chat_id, _chat(chat_id, 2))) == (503, "STORAGE_UNAVAILABLE")
    outage.lifted = True
    read = full.client.get("/v2/chat", query_string={"userId": USER, "chatId": chat_id})
    assert read.get_json()["document"]["revision"] == 1

    outage = Outage(full, monkeypatch, upload="PNT_CHATS_GROUP_ID")
    with full.app.test_request_context("/"):
        with pytest.raises(pinata_module.StorageEpochError):
            pinata_module.save_chat({"messages": [_message("lost")], "pii_parameters": {}}, USER, "plain-chat-0001")
        outage.lifted = True
        assert pinata_module.get_chat(USER, "plain-chat-0001")[0]["messages"] == []


def test_a_failed_read_of_the_api_balance_never_resets_it(full, monkeypatch):
    with full.app.test_request_context("/"):
        pinata_module.apply_api_balance_delta(user_id=USER, delta_microusd=5_000_000, reason="purchase")
        _forget_caches(monkeypatch)
        Outage(full, monkeypatch, listing="PNT_API_BILLING_GROUP_ID", times=1)
        with pytest.raises(pinata_module.StorageEpochError):
            pinata_module.apply_api_balance_delta(user_id=USER, delta_microusd=1_000_000, reason="purchase")
        _forget_caches(monkeypatch)
        assert pinata_module.get_api_account(USER)[0]["balance_microusd"] == 5_000_000


def _buy_credits(env, monkeypatch, event_id: str, microusd: int = 10_000_000) -> int:  # noqa: F811
    """Stripe reports a paid credits checkout. Returns the status: Stripe repeats the report unless it is 2xx."""
    monkeypatch.setattr(app_module, "verify_webhook_signature", lambda *_args: True)
    session = {"id": f"cs_{event_id}", "mode": "payment", "payment_intent": f"pi_{event_id}",
               "metadata": {"user_id": USER, "kind": "api_credits", "credit_microusd": str(microusd)}}
    event = {"id": event_id, "type": "checkout.session.completed", "data": {"object": session}}
    return env.client.post("/stripe/webhook", json=event, headers={"Stripe-Signature": "t=1,v1=x"}).status_code


def _credits(env, monkeypatch) -> tuple[int, list[int]]:  # noqa: F811
    """The balance, and what the ledger says was bought."""
    _forget_caches(monkeypatch)
    with env.app.test_request_context("/"):
        entries, _ = pinata_module.get_api_ledger(USER, time.strftime("%Y-%m", time.gmtime(app_module.now() / 1000)))
        bought = [entry["amount_microusd"] for entry in entries if entry["reason"] == "purchase"]
        return pinata_module.get_api_account(USER)[0]["balance_microusd"], bought


@pytest.mark.parametrize("outage", [
    {"listing": "PNT_API_BILLING_GROUP_ID"}, {"download": True}, {"upload": "PNT_API_BILLING_GROUP_ID"},
])
def test_a_purchase_during_a_storage_error_is_credited_once_when_stripe_repeats_it(full, monkeypatch, outage):
    assert _buy_credits(full, monkeypatch, "evt_1", 200_000_000) == 200
    failing = Outage(full, monkeypatch, **outage)
    assert _buy_credits(full, monkeypatch, "evt_2") >= 500
    failing.lifted = True
    assert _credits(full, monkeypatch) == (200_000_000, [200_000_000])
    for _ in range(2):
        assert _buy_credits(full, monkeypatch, "evt_2") == 200
        assert _credits(full, monkeypatch) == (210_000_000, [200_000_000, 10_000_000])


def test_a_purchase_whose_ledger_entry_was_lost_is_not_credited_twice(full, monkeypatch):
    assert _buy_credits(full, monkeypatch, "evt_1") == 200
    real_save, failures = pinata_module.save_api_ledger, iter([True])

    def save_api_ledger(*args, **kwargs):
        if next(failures, False):
            raise pinata_module.StorageEpochError(503, "STORAGE_UNAVAILABLE", "down")
        return real_save(*args, **kwargs)

    monkeypatch.setattr(pinata_module, "save_api_ledger", save_api_ledger)
    assert _buy_credits(full, monkeypatch, "evt_2") >= 500
    assert _credits(full, monkeypatch) == (20_000_000, [10_000_000])
    assert _buy_credits(full, monkeypatch, "evt_2") == 200
    assert _credits(full, monkeypatch) == (20_000_000, [10_000_000, 10_000_000])


SPENDER = """
import json, os, sys
sys.path[:0] = sys.argv[1:3]
import flask, pinata
from pinata_fake import FakePinata
pinata.pinata_httpx = FakePinata()
app = flask.Flask("another worker")
app.config["PNT_API_BILLING_GROUP_ID"] = "grp-api-billing"
with app.app_context(), pinata.storage_write_lock(sys.argv[3]):
    print("locked", flush=True)
    sys.stdin.readline()
    print("released", flush=True)
"""


def test_the_balance_is_changed_by_one_worker_process_at_a_time(full):
    repo = Path(app_module.__file__).parent
    worker = subprocess.Popen([sys.executable, "-c", SPENDER, str(repo), str(repo / "tests"), USER],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    changed = threading.Event()

    def change():
        with full.app.test_request_context("/"):
            pinata_module.apply_api_balance_delta(user_id=USER, delta_microusd=1, reason="purchase")
        changed.set()

    try:
        assert worker.stdout.readline().strip() == "locked", worker.stderr.read()
        thread = threading.Thread(target=change)
        thread.start()
        assert not changed.wait(0.5)
        worker.communicate("go\n", timeout=30)
        assert changed.wait(10)
        thread.join(10)
    finally:
        worker.kill()
        worker.wait()


def test_a_payment_buys_one_key_and_one_credit_however_often_it_is_reported(full, monkeypatch):
    from test_mpp_internal_routes import _sign_headers

    monkeypatch.setenv("MPP_INTERNAL_SHARED_SECRET", "mpp-secret")
    body = json.dumps({"usdAmount": 10}).encode()

    def report(challenge_id: str):
        """The gateway reports a payment. Each request has its own nonce, so it is no plain replay."""
        headers = _sign_headers(path="/internal/mpp/issue-key", body=body, secret="mpp-secret",
                                challenge_id=challenge_id, nonce=uuid.uuid4().hex)
        return full.client.post("/internal/mpp/issue-key", data=body, headers=headers)

    def keys():
        return _stored(full, "PNT_API_KEYS_GROUP_ID")

    # Storage fails after the credit was stored and before the key was.
    outage = Outage(full, monkeypatch, upload="PNT_API_KEYS_GROUP_ID")
    assert report("challenge-1").status_code >= 500
    outage.lifted = True
    assert keys() == []
    first = report("challenge-1")
    assert (first.status_code, first.get_json()["balanceMicrousd"]) == (200, 10_000_000)

    answers = []
    threads = [threading.Thread(target=lambda: answers.append(report("challenge-1"))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert [answer.status_code for answer in answers] == [409] * 8
    assert answers[0].get_json() == {"error": "This payment already has its API key.", "code": "key_already_issued",
                                     "key_id": first.get_json()["key_id"]}
    second = report("challenge-2")
    assert (second.status_code, second.get_json()["balanceMicrousd"]) == (200, 20_000_000)
    assert len(keys()) == 2


def test_records_of_a_payment_do_not_name_the_wallet_behind_the_account(full, monkeypatch):
    from test_mpp_internal_routes import _sign_headers

    monkeypatch.setenv("MPP_INTERNAL_SHARED_SECRET", "mpp-secret")
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: iter([["An answer."]]))
    wallet = "0x" + "ab" * 20
    chat = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "stream": True}
    for path, body in (("/internal/mpp/issue-key", {"usdAmount": 10}), ("/internal/mpp/preview", chat), ("/internal/mpp/chat", chat)):
        raw = json.dumps(body).encode()
        headers = _sign_headers(path=path, body=raw, secret="mpp-secret", payer_source=f"did:pkh:eip155:1:{wallet}", nonce=uuid.uuid4().hex)
        response = full.client.post(path, data=raw, headers=headers, buffered=True)
        assert response.status_code == 200, response.get_data()
    assert {"api_keys", "api_billing"} <= _holding(full, "challenge_123")  # what is stored about the payments
    assert _holding(full, wallet) == set()
    assert not [record for record in full.fake.files.values() if wallet in json.dumps(record["keyvalues"])]


def test_an_api_key_that_cannot_be_looked_up_is_503_not_401(full, monkeypatch):
    from api_key_functions import generate_api_key

    key, index_hash, bcrypt_hash = generate_api_key()
    with full.app.test_request_context("/"):
        pinata_module.save_api_key(_api_key_record(key_index_hash=index_hash, key_bcrypt_hash=bcrypt_hash))
    headers = {"Authorization": f"Bearer {key}"}
    outage = Outage(full, monkeypatch, listing="PNT_API_KEYS_GROUP_ID")
    refused = full.client.get("/v1/models", headers=headers)
    assert (refused.status_code, refused.get_json()["error"]["code"]) == (503, "storage_unavailable")
    outage.lifted = True
    assert full.client.get("/v1/models", headers=headers).status_code == 200


def test_a_job_status_that_cannot_be_read_is_503_not_404(full, monkeypatch):
    query = {"userId": USER, "requestId": "req-unknown-0001"}
    job = f"/jobs/{uuid.uuid4()}"
    for path in (job, "/jobs", f"/prompt/jobs/{uuid.uuid4()}/stream"):
        assert full.client.get(path, query_string=query).status_code == 404, path
    _forget_caches(monkeypatch)
    Outage(full, monkeypatch, listing="PNT_PROMPT_JOBS_GROUP_ID")
    for path in (job, "/jobs", f"/prompt/jobs/{uuid.uuid4()}/stream"):
        assert full.client.get(path, query_string=query).status_code == 503, path
    cancel = full.client.post("/prompt/cancel", json={"userId": USER, "jobId": str(uuid.uuid4()), "chatId": "chat-000001"})
    assert _code(cancel) == (503, "STORAGE_UNAVAILABLE")


# --- API keys.


def _new_api_key(env, **changes) -> tuple[str, dict]:  # noqa: F811
    from api_key_functions import generate_api_key

    key, index_hash, bcrypt_hash = generate_api_key()
    record = _api_key_record(**{"key_id": str(uuid.uuid4()), "key_index_hash": index_hash, "key_bcrypt_hash": bcrypt_hash, **changes})
    with env.app.test_request_context("/"):
        pinata_module.save_api_key(dict(record))
    return key, record


def _stored_key(env, record: dict) -> dict:  # noqa: F811
    return env.fake.document(_stored(env, "PNT_API_KEYS_GROUP_ID", key_id=record["key_id"])[0])  # the newest


def test_a_revoked_api_key_stays_revoked_while_it_is_in_use(full, monkeypatch):
    _key, record = _new_api_key(full)
    with full.app.test_request_context("/"):
        in_use, _file_id = pinata_module.get_api_key_by_index_hash(record["key_index_hash"])
        assert pinata_module.revoke_api_key(USER, record["key_id"]) is True
        pinata_module.touch_api_key_last_used(in_use)  # a request that read the key before
    assert _stored_key(full, record)["is_active"] is False

    # The owner revokes while a request is writing the time of its use.
    _key, record = _new_api_key(full)
    writing, real_save = threading.Event(), pinata_module.save_api_key

    def slow_save(api_key, old_file_id=None):
        if threading.current_thread() is use:
            writing.set()
            time.sleep(0.3)
        return real_save(api_key, old_file_id=old_file_id)

    def touch():
        with full.app.app_context():
            pinata_module.touch_api_key_last_used(dict(record))

    monkeypatch.setattr(pinata_module, "save_api_key", slow_save)
    use = threading.Thread(target=touch)
    use.start()
    assert writing.wait(5)
    with full.app.test_request_context("/"):
        assert pinata_module.revoke_api_key(USER, record["key_id"]) is True
    use.join()
    assert _stored_key(full, record)["is_active"] is False


def test_every_worker_refuses_a_revoked_key_at_once(full, monkeypatch):
    api_auth._reset_api_key_auth_caches_for_testing()
    key, record = _new_api_key(full)
    headers = {"Authorization": f"Bearer {key}"}
    assert full.client.get("/v1/models", headers=headers).status_code == 200  # now cached for a minute
    # Another worker revokes it: this worker's caches are not cleared for it.
    listing_cache = pinata_module._api_keys_cache
    monkeypatch.setattr(api_auth, "invalidate_api_key_cache", lambda **_kwargs: None)
    monkeypatch.setattr(pinata_module, "_api_keys_cache", pinata_module.TTLCache(60, 10))
    with full.app.test_request_context("/"):
        assert pinata_module.revoke_api_key(USER, record["key_id"]) is True
    monkeypatch.setattr(pinata_module, "_api_keys_cache", listing_cache)
    assert full.client.get("/v1/models", headers=headers).status_code == 401


def test_the_last_use_of_a_key_is_recorded_for_v1_calls(full):
    api_auth._reset_api_key_auth_caches_for_testing()
    key, record = _new_api_key(full)
    started = app_module.now()
    assert full.client.get("/v1/models", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    deadline = time.monotonic() + 5
    while not _stored_key(full, record)["last_used_at"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert _stored_key(full, record)["last_used_at"] >= started
    assert _stored_key(full, record)["is_active"] is True


# --- Answers live in the chat, not in the job record.


SECRET = "Dear Maria Keller, your diagnosis is confirmed."


def _holding(env, text: str) -> set[str]:  # noqa: F811
    """The storage groups with an object that contains the text."""
    names = {group_id: name for name, group_id in env.fake.groups.items()}
    return {names[record["group_id"]] for record in env.fake.files.values() if text in json.dumps(env.fake.document(record))}


def test_an_api_key_opens_nothing_outside_v1(full, monkeypatch):
    """Developers are told that a key is for /v1/* only, so they hand it to servers and colleagues."""
    monkeypatch.setattr(app_module, "_require_user_auth", REAL_REQUIRE_USER_AUTH)
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: pytest.fail("a prompt ran"))
    monkeypatch.setattr(pinata_module, "get_active_stripe_httpx", lambda: pytest.fail("Stripe was asked"))
    chat_id = _plaintext_chat(full, "private")
    _subscribed(full)
    headers = {"Authorization": f"Bearer {_new_api_key(full)[0]}"}
    assert full.client.get("/v1/models", headers=headers).status_code == 200
    fields = {"userId": USER, "userHash": USER, "chatId": chat_id, "requestId": "req-0000001", "jobId": "job-0000001",
              "sourceChatId": chat_id, "newChatId": str(uuid.uuid4()), "branchFromMessageId": "m-1", "tier": "pro",
              "modelId": MODEL, "message": _message("hello"), "document": _chat(chat_id, 1)}
    opened, asked = [], 0
    for rule in full.app.url_map.iter_rules():
        if rule.rule.startswith(("/v1/", "/static/", "/stripe/prices", "/stripe/price-details")):
            continue  # the last two ask Stripe for the public price list
        path = re.sub(r"<[^>]*>", USER, rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            body = {} if method == "GET" else {"json": fields}
            anonymous = full.client.open(path, method=method, query_string=fields, **body)
            answer = full.client.open(path, method=method, query_string=fields, headers=headers, **body)
            asked += 1
            if answer.status_code != 403 and answer.status_code != anonymous.status_code or b"private" in answer.data:
                opened.append((method, path, answer.status_code))
    assert asked > 60 and opened == []


@pytest.fixture
def legacy(full, monkeypatch):
    """An account whose chats are plaintext, with a subscription."""
    monkeypatch.setattr(app_module, "is_encrypted_chat_only", lambda *_args: False)
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda _user_id: False)
    _subscribed(full)
    return full


def test_a_finished_answer_is_not_kept_in_the_job_record(legacy, monkeypatch):
    chat_id = str(uuid.uuid4())
    assert _prompt(legacy, chat_id, "What does my report say?", SECRET, monkeypatch, request_id="req-kept-0001").status_code == 202
    assert _holding(legacy, SECRET) == {"chat_msgs"}
    [job] = _stored(legacy, "PNT_PROMPT_JOBS_GROUP_ID")
    assert legacy.fake.document(job)["status"] == "completed"
    # noSave means that nothing is stored, in the job record neither.
    assert _prompt(legacy, str(uuid.uuid4()), "Again?", "Not to be saved.", monkeypatch, noSave=True).status_code == 202
    assert _holding(legacy, "Not to be saved.") == set()


def test_an_answer_that_could_not_be_saved_stays_in_the_job_record_until_it_is(legacy, monkeypatch):
    legacy.app.config["TESTING"] = False  # run the background retries
    chat_id = _plaintext_chat(legacy, "one")
    kept, real_save = [], app_module.save_chat
    failures = iter([True] * 3)

    def save_chat(chat, *args, **kwargs):
        if chat["messages"][-1]["role"] == "assistant":
            if next(failures, False):
                raise pinata_module.StorageEpochError(503, "STORAGE_UNAVAILABLE", "down")
            kept.append(_holding(legacy, SECRET))
        return real_save(chat, *args, **kwargs)

    monkeypatch.setattr(app_module, "save_chat", save_chat)
    assert _prompt(legacy, chat_id, "two", SECRET, monkeypatch).status_code == 202
    assert kept == [{"prompt_jobs"}]  # recoverable from there while the chat could not be saved
    assert _holding(legacy, SECRET) == {"chat_msgs"}
    assert _chat_texts(legacy, chat_id, monkeypatch) == ["one", "two", SECRET]


# --- Deleting a chat or an account.


def test_every_worker_finds_an_answer_that_another_one_just_saved(legacy, monkeypatch):
    """This worker read the chat before the answer came, and its caches last up to 30 seconds."""
    chat_id = _plaintext_chat(legacy, "one")
    assert _chat_texts(legacy, chat_id, monkeypatch) == ["one"]
    before = {name: dict(getattr(pinata_module, name)._cache) for name in ("_chat_file_cache", "_chat_payload_cache")}

    def ask(path: str) -> str:
        for name, entries in before.items():
            cache = pinata_module.TTLCache(ttl_seconds=60, max_size=10)
            cache._cache.update(entries)
            monkeypatch.setattr(pinata_module, name, cache)
        return legacy.client.get(path, query_string={"userId": USER}).get_data(as_text=True)

    job_id = _prompt(legacy, chat_id, "two", "the answer", monkeypatch).get_json()["jobId"]
    for name in ("_PROMPT_JOBS", "_PROMPT_JOBS_BY_REQUEST_ID"):
        monkeypatch.setattr(app_module, name, {})
    last = json.loads(ask(f"/prompt/jobs/{job_id}/stream").strip().splitlines()[-1])
    assert last["complete"] is True and last["assistantMessage"]["content"] == "the answer"
    status = json.loads(ask(f"/prompt/jobs/{job_id}"))
    assert (status["status"], status["persistence"]["chatMessage"]) == ("completed", "stored")


def _job(env, chat_id: str, **record) -> str:  # noqa: F811
    job_id = str(uuid.uuid4())
    with env.app.test_request_context("/"):
        pinata_module.save_prompt_job(
            {"jobId": job_id, "userId": USER, "chatId": chat_id, "status": "completed", **record},
            job_id=job_id, user_id=USER, chat_id=chat_id, request_id=f"req-{job_id}")
    return job_id


@pytest.mark.parametrize("path, body", [
    ("/chat", {"chatId": True}), ("/chats", {}), ("/chat-history", {}), ("/v2/chat", {"chatId": True}),
    ("/v2/chats", {}), ("/v2/chats", {"scope": "plaintext"}), ("/account", {}),
])
def test_every_delete_removes_the_job_records_and_what_the_server_still_holds(legacy, monkeypatch, path, body):
    chat_id = str(uuid.uuid4())
    assert _prompt(legacy, chat_id, "What does my report say?", SECRET, monkeypatch, request_id="req-gone-0001").status_code == 202
    _job(legacy, chat_id, assistantMessage={"id": "m", "content": SECRET}, outputText=SECRET)  # as stored before
    app_module._chat_overlay_add(USER, chat_id, {**_message(SECRET, "assistant")})
    app_module._pii_draft_store("draft-1", {
        "created_at": T0, "expires_at": app_module.now() + 60_000, "draft_digest": "d", "user_id": USER, "chat_id": chat_id,
        "model_id": MODEL, "message_id": "m", "clean_prompt": "<PERSON_1>", "pii_parameters": {"<PERSON_1>": "Maria Keller"}})
    status = {"userId": USER}
    assert legacy.client.get("/prompt/requests/req-gone-0001", query_string=status).status_code == 200
    if body.get("scope") == "plaintext":
        assert _put_chat(legacy, chat_id, _chat(chat_id, 1)).status_code == 200  # only a converted chat may go

    response = legacy.client.delete(path, json={"userId": USER, **body, **({"chatId": chat_id} if "chatId" in body else {})})
    assert response.status_code in (200, 204), response.get_json()
    assert _holding(legacy, SECRET) == set()
    assert _stored(legacy, "PNT_PROMPT_JOBS_GROUP_ID") == []
    _forget_caches(monkeypatch)
    assert legacy.client.get("/prompt/requests/req-gone-0001", query_string=status).status_code == 404
    assert _chat_texts(legacy, chat_id, monkeypatch) == []
    assert app_module._pii_draft_load("draft-1")[0] is None


def test_other_chats_and_encrypted_job_records_survive_a_plaintext_cleanup(legacy, monkeypatch):
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    _job(legacy, first), _job(legacy, second)
    assert legacy.client.delete("/chat", json={"userId": USER, "chatId": first}).status_code == 204
    assert [record["keyvalues"]["chat_id"] for record in _stored(legacy, "PNT_PROMPT_JOBS_GROUP_ID")] == [second]
    # The encrypted answer of an async prompt may still have to be fetched.
    encrypted = _job(legacy, second, encryptedChatV2=True, encryptedResult={"ciphertext": "x"})
    assert legacy.client.delete("/v2/chats", json={"userId": USER, "scope": "plaintext"}).status_code == 200
    assert [record["keyvalues"]["job_id"] for record in _stored(legacy, "PNT_PROMPT_JOBS_GROUP_ID")] == [encrypted]
    assert legacy.client.delete("/v2/chats", json={"userId": USER}).status_code == 200
    assert _stored(legacy, "PNT_PROMPT_JOBS_GROUP_ID") == []


def test_the_plaintext_cleanup_never_deletes_the_only_version_of_a_chat(full, monkeypatch):
    converted, unlisted, empty = _plaintext_chat(full, "one"), _plaintext_chat(full, "two"), _plaintext_chat(full, "three")
    [record] = _stored(full, "PNT_CHATS_GROUP_ID", chat_id=empty)
    full.fake.blobs[record["cid"]] = json.dumps({"messages": [], "pii_parameters": {}}).encode()
    assert _put_chat(full, converted, _chat(converted, 1)).status_code == 200
    before = dict(full.fake.files)

    def cleanup():
        return full.client.delete("/v2/chats", json={"userId": USER, "scope": "plaintext"})

    refused = cleanup()
    assert _code(refused) == (409, "PLAINTEXT_NOT_CONVERTED")
    assert refused.get_json()["chatIds"] == [unlisted]  # the client can still convert it
    for outage in ({"listing": "PNT_CHATS_GROUP_ID"}, {"listing": "PNT_ENCRYPTED_CHATS_GROUP_ID"}, {"download": True}):
        _forget_caches(monkeypatch)
        failing = Outage(full, monkeypatch, **outage)
        assert cleanup().status_code == 503
        failing.lifted = True
    assert full.fake.files == before

    assert _put_chat(full, unlisted, _chat(unlisted, 1)).status_code == 200
    assert cleanup().status_code == 200
    assert _stored(full, "PNT_CHATS_GROUP_ID") == []
    assert {record["keyvalues"]["chat_id"] for record in full.fake.objects(type="encrypted_chat_v2")} == {converted, unlisted}


def test_retirement_waits_until_no_job_record_can_hold_plaintext(full):
    _commit_one_chat(full)
    _job(full, "chat-000001", encryptedChatV2=True)
    _job(full, "chat-000002", assistantMessage={"id": "m", "content": SECRET})
    refused = _transition(full, "retire", 2)
    assert _code(refused) == (409, "RETIRE_INCOMPLETE") and refused.get_json()["legacyPlaintext"] is True
    assert full.client.delete("/v2/chats", json={"userId": USER, "scope": "plaintext"}).status_code == 200
    assert _transition(full, "retire", 2).get_json()["storageEpoch"] == "retired"
    assert _holding(full, SECRET) == set()


def _groups_with_data(env) -> set[str]:  # noqa: F811
    names = {group_id: name for name, group_id in env.fake.groups.items()}
    return {names[record["group_id"]] for record in env.fake.objects(user_id=USER)}


def test_account_deletion_removes_everything_but_billing_and_says_so(legacy):
    key, _record = _new_api_key(legacy)
    _new_api_key(legacy, is_active=False)
    _plaintext_chat(legacy, "one")
    _job(legacy, "chat-000001", outputText=SECRET)
    with legacy.app.test_request_context("/"):
        for _ in range(3):  # parallel prompts leave more than one profile
            pinata_module.save_user({**pinata_module.create_new_user(), "tier": "basic"}, USER)
        pinata_module.apply_api_balance_delta(user_id=USER, delta_microusd=5_000_000, reason="purchase")
    headers = {"Authorization": f"Bearer {key}"}
    assert legacy.client.get("/v1/models", headers=headers).status_code == 200

    body = legacy.client.delete("/account", json={"userId": USER}).get_json()
    assert body["success"] is True
    assert body["deleted"] == {"chats": 1, "chatHistory": True, "subscription": False, "user": True, "apiKeys": 2, "promptJobs": 1}
    assert body["remaining"] == {
        "subscription": {"provider": "stripe", "status": "active", "cancelAtPeriodEnd": False, "currentPeriodEnd": T0 + 10**10},
        "apiCreditMicrousd": 5_000_000,
    }
    assert "Stripe subscription was not cancelled" in body["message"]
    assert _groups_with_data(legacy) == {"user_subscriptions", "api_billing"}
    assert legacy.client.get("/v1/models", headers=headers).status_code == 401


def test_account_deletion_removes_an_ended_subscription_record(full):
    _subscribed(full, status="canceled")
    body = full.client.delete("/account", json={"userId": USER}).get_json()
    assert body["deleted"]["subscription"] is True and body["remaining"] == {}
    assert body["message"] == "Your account data has been deleted."
    assert _groups_with_data(full) == set()


def test_deleting_the_account_starts_no_new_monthly_cap(legacy, monkeypatch):
    """The plan is still paid for, so its owner can sign in again and use it, but not from zero."""
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    used = {"usd_spent_in_period": 6.0, "period_begin_time": app_module.now() - 86_400_000}
    with legacy.app.test_request_context("/"):
        _user, file_id = pinata_module.get_user(USER)
        pinata_module.save_user({**pinata_module.create_new_user(), "tier": "basic", **used}, USER, file_id)
    for _ in range(2):  # the second time without having used anything again
        assert legacy.client.delete("/account", json={"userId": USER}).get_json()["success"] is True
        _forget_caches(monkeypatch)
        answer = _prompt(legacy, str(uuid.uuid4()), "hello", "answer", monkeypatch)
        assert answer.get_json()["limit_reached"] is True
    # The next month starts from zero, as for everybody, and so does another plan after this one has ended.
    with monkeypatch.context() as later:
        later.setattr(app_module, "now", lambda now=app_module.now: now() + app_module.MONTH_MILLISECONDS)
        _forget_caches(monkeypatch)
        assert _prompt(legacy, str(uuid.uuid4()), "hello", "answer", monkeypatch).status_code == 202
    assert legacy.client.delete("/account", json={"userId": USER}).get_json()["success"] is True
    with legacy.app.test_request_context("/"):
        pinata_module.remove_user_subscription(USER, "sub_1")
        assert pinata_module.get_user(USER)[0]["usd_spent_in_period"] == pinata_module.create_new_user()["usd_spent_in_period"]


@pytest.mark.parametrize("group", ["PNT_API_KEYS_GROUP_ID", "PNT_PROMPT_JOBS_GROUP_ID", "PNT_USERS", "PNT_USER_SUBSCRIPTIONS_GROUP_ID"])
def test_account_deletion_never_reports_success_while_something_is_left(legacy, monkeypatch, group):
    _new_api_key(legacy)
    _job(legacy, "chat-000001")
    outage = Outage(legacy, monkeypatch, listing=group)
    failed = legacy.client.delete("/account", json={"userId": USER})
    assert failed.status_code == 503 and failed.get_json()["success"] is False and failed.get_json()["errors"]
    outage.lifted = True
    assert legacy.client.delete("/account", json={"userId": USER}).get_json()["success"] is True
    assert _groups_with_data(legacy) == {"user_subscriptions"}


@pytest.mark.parametrize("path", ["/account", "/chat", "/chats"])
def test_a_prompt_still_running_cannot_bring_deleted_data_back(legacy, monkeypatch, path):
    streaming, deleted = threading.Event(), threading.Event()
    chat_id = _plaintext_chat(legacy, "one")

    def answer(*_args, **_kwargs):
        yield ["late", "private"]
        streaming.set()
        assert deleted.wait(10)
        yield ["answer"]
        raise AssertionError("the job went on after the deletion")

    monkeypatch.setattr(app_module, "PROMPT_JOB_CANCEL_POLL_MS", 1)
    asked = threading.Thread(target=lambda: _prompt(legacy, chat_id, "two", answer, monkeypatch))
    asked.start()
    assert streaming.wait(10)
    response = legacy.client.delete(path, json={"userId": USER, **({"chatId": chat_id} if path == "/chat" else {})})
    assert response.status_code in (200, 204), response.get_json()
    deleted.set()
    asked.join(20)

    left = _groups_with_data(legacy)
    assert left == ({"user_subscriptions"} if path == "/account" else {"user_subscriptions", "users"})
    assert _holding(legacy, "private") == set()
    app_module._prune_prompt_jobs(app_module.now(), deleted=True)  # as the timer does in every worker
    assert app_module._PROMPT_JOBS == {} and app_module._CHAT_OVERLAY == {}


LATE_WRITER = """
import json, os, sys
sys.path[:0] = sys.argv[1:3]
import flask, pinata
from pinata_fake import FakePinata
pinata.pinata_httpx = fake = FakePinata()
app = flask.Flask("another worker")
app.config["PNT_CHATS_GROUP_ID"] = "grp-plain-chats"
form = {"group_id": "grp-plain-chats", "name": "chat.json",
        "keyvalues": json.dumps({"user_id": sys.argv[3], "chat_id": "chat-000001"})}
with app.app_context():
    pinata.begin_storage_request()  # a prompt starts here
    print("started", flush=True)
    sys.stdin.readline()
    for _ in range(2):
        try:
            pinata.save_json({"messages": ["late"]}, form)
            print("stored", flush=True)
        except pinata.DataDeletedError:
            print("refused", flush=True)
        pinata.begin_storage_request()  # the owner is back and starts again
"""


def test_a_job_in_another_worker_process_cannot_write_after_the_deletion(full):
    repo = Path(app_module.__file__).parent
    worker = subprocess.Popen([sys.executable, "-c", LATE_WRITER, str(repo), str(repo / "tests"), USER],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert worker.stdout.readline().strip() == "started", worker.stderr.read()
        assert full.client.delete("/account", json={"userId": USER}).status_code == 200
        out, err = worker.communicate("go\n", timeout=30)
        assert out.split() == ["refused", "stored"], err
    finally:
        worker.kill()
        worker.wait()


def test_a_worker_that_dies_during_a_deletion_does_not_lock_the_user_out(full):
    """Its mark refuses every write while the deletion runs, up to an hour."""
    repo = Path(app_module.__file__).parent
    program = ("import sys; sys.path.insert(0, sys.argv[1]); import pinata\n"
               "with pinata._deleting('chats-deleted', sys.argv[2]):\n    print('deleting', flush=True); sys.stdin.read()")

    def save_a_new_chat():
        chat_id = str(uuid.uuid4())
        return _put_chat(full, chat_id, _chat(chat_id, 1))

    worker = subprocess.Popen([sys.executable, "-c", program, str(repo), USER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert worker.stdout.readline().strip() == "deleting"
        assert [_code(save_a_new_chat()) for _ in range(2)] == [(409, "DATA_DELETED")] * 2
    finally:
        worker.kill()
        worker.wait()
    save_a_new_chat()  # may have begun before anybody noticed
    assert [save_a_new_chat().status_code for _ in range(2)] == [200, 200]


def _webhook(env, monkeypatch, status: str, **changes):  # noqa: F811
    """A genuine Stripe event about the user's subscription."""
    subscription = {"id": "sub_1", "status": status, "customer": "cus_1", "metadata": {"user_id": USER},
                    "items": {"data": [{"price": {"id": "price_basic"}}]}, "current_period_start": T0 // 1000,
                    "current_period_end": T0 // 1000 + 10**7, **changes}
    monkeypatch.setattr(pinata_module, "get_plan_by_id", lambda _plan_id: {"tier": "basic", "plan_id": "price_basic"})
    monkeypatch.setattr(app_module, "verify_webhook_signature", lambda *_args: True)
    monkeypatch.setattr(app_module, "get_subscription_from_stripe", lambda _subscription_id: subscription)
    event = {"id": f"evt_{uuid.uuid4().hex}", "type": "customer.subscription.updated", "data": {"object": subscription}}
    return env.client.post("/stripe/webhook", json=event, headers={"Stripe-Signature": "t=1,v1=x"})


def test_a_storage_error_never_reads_as_a_subscription_without_an_owner(full, monkeypatch):
    _subscribed(full, original_transaction_id="tx-1", apple={"app_account_token": "a" * 36})
    lookups = {
        pinata_module.find_user_id_by_subscription_id: "sub_1",
        pinata_module.find_user_id_by_app_account_token: "a" * 36,
        pinata_module.find_user_id_by_original_transaction_id: "tx-1",
    }
    [record] = _stored(full, "PNT_USER_SUBSCRIPTIONS_GROUP_ID")
    record["keyvalues"]["original_transaction_id"] = "tx-1"
    with full.app.test_request_context("/"):
        for lookup, value in lookups.items():
            assert (lookup(value), lookup("b" * 36)) == (USER, None)
            for failure in ({"listing": "PNT_USER_SUBSCRIPTIONS_GROUP_ID"}, {"download": True}):
                _forget_caches(monkeypatch)
                outage = Outage(full, monkeypatch, **failure)
                with pytest.raises(pinata_module.StorageEpochError):
                    lookup(value)
                outage.lifted = True

    # The owner of a pricing-table subscription is only in storage: Stripe has to repeat the event.
    outage = Outage(full, monkeypatch, listing="PNT_USER_SUBSCRIPTIONS_GROUP_ID")
    assert _webhook(full, monkeypatch, "active", metadata={}).status_code == 500
    outage.lifted = True
    assert _webhook(full, monkeypatch, "past_due", metadata={}).status_code == 200
    [record] = _stored(full, "PNT_USER_SUBSCRIPTIONS_GROUP_ID")
    assert full.fake.document(record)["status"] == "past_due"


def test_a_late_webhook_does_not_create_a_deleted_account_again(full, monkeypatch):
    _subscribed(full)
    assert full.client.delete("/account", json={"userId": USER}).status_code == 200
    assert _groups_with_data(full) == {"user_subscriptions"}

    # The subscription is still billed, so its record follows it. The profile stays deleted.
    assert _webhook(full, monkeypatch, "active").status_code == 200
    assert _groups_with_data(full) == {"user_subscriptions"}
    [record] = _stored(full, "PNT_USER_SUBSCRIPTIONS_GROUP_ID")
    assert full.fake.document(record)["current_period_end"] == (T0 // 1000 + 10**7) * 1000
    # The end of another, older subscription is not the end of this one.
    assert _webhook(full, monkeypatch, "canceled", id="sub_0").status_code == 200
    assert _groups_with_data(full) == {"user_subscriptions"}
    # When it ends, nothing of the account is left, and an old event or checkout link changes nothing.
    for _ in range(2):
        assert _webhook(full, monkeypatch, "canceled").status_code == 200
        assert _groups_with_data(full) == set()

    # The owner signs in again: an account like any other.
    with full.app.test_request_context("/"):
        pinata_module.begin_storage_request()
        pinata_module.storage_request_authenticated(USER)
        pinata_module.save_user(pinata_module.create_new_user(), USER)
        pinata_module.begin_storage_request()
    _forget_caches(monkeypatch)
    assert _webhook(full, monkeypatch, "active").status_code == 200
    assert _groups_with_data(full) == {"users", "user_subscriptions"}
    [profile] = _stored(full, "PNT_USERS", user_id=USER)
    assert full.fake.document(profile)["tier"] == "basic"


# --- The operator's clean-up of records written before answers were kept out of them.


def test_the_cleanup_script_deletes_only_old_plaintext_answers_and_only_when_told(full, capsys):
    from scripts.ops import clean_prompt_jobs

    chat_id = _plaintext_chat(full, "one")
    old_answer = _job(full, chat_id, assistantMessage={"id": "m", "content": SECRET}, outputText=SECRET)
    recent_answer = _job(full, chat_id, assistantMessage={"id": "m", "content": "recent"})
    kept = {recent_answer, _job(full, chat_id), _job(full, chat_id, encryptedChatV2=True, encryptedResult={"ciphertext": "x"})}
    for record in _stored(full, "PNT_PROMPT_JOBS_GROUP_ID"):
        record["created_at"] = f"{'2100' if record['keyvalues']['job_id'] == recent_answer else '2020'}-01-01T00:00:00.123456Z"
    everything = dict(full.fake.files)

    assert clean_prompt_jobs.main([]) == 0
    assert "1 of these with a plaintext answer, of 1 accounts" in capsys.readouterr().out
    assert full.fake.files == everything
    assert clean_prompt_jobs.main(["--apply"]) == 0
    assert {record["keyvalues"]["job_id"] for record in _stored(full, "PNT_PROMPT_JOBS_GROUP_ID")} == kept
    assert len(full.fake.files) == len(everything) - 1 and old_answer not in kept
    full.fake.groups.pop("prompt_jobs")
    assert clean_prompt_jobs.main(["--apply"]) == 1  # a wrong name creates no group and deletes nothing
    assert "prompt_jobs" not in full.fake.groups


def test_the_cleanup_script_makes_progress_when_storage_limits_the_requests(full, monkeypatch, capsys):
    from scripts.ops import clean_prompt_jobs

    for _ in range(12):
        _job(full, "chat-000001", outputText=SECRET)
    for record in _stored(full, "PNT_PROMPT_JOBS_GROUP_ID"):
        record["created_at"] = "2020-01-01T00:00:00.123456Z"
    left, waits = [10], []
    for name in ("get", "post", "delete"):  # ten requests a minute
        def limited(*args, _request=getattr(full.fake, name), **kwargs):
            left[0] -= 1
            return _request(*args, **kwargs) if left[0] >= 0 else FakeResponse(429, {"error": {"message": "Too Many Requests"}})
        monkeypatch.setattr(full.fake, name, limited)
    monkeypatch.setattr(clean_prompt_jobs.time, "sleep", lambda seconds: (waits.append(seconds), left.__setitem__(0, 10)))
    _forget_caches(monkeypatch)
    broken = _stored(full, "PNT_PROMPT_JOBS_GROUP_ID")[-1]  # one that can never be read stops nothing
    full.fake.blobs.pop(broken["cid"])
    assert clean_prompt_jobs.main(["--apply"]) == 1
    printed = capsys.readouterr()
    assert "Deleted 11 records" in printed.out and "1 more records could not be read" in printed.err
    assert _stored(full, "PNT_PROMPT_JOBS_GROUP_ID") == [broken] and set(waits) == {60}


# --- What people without an account can make the server do.


class _Stripe:
    """Records the paths it is asked for."""

    def __init__(self, answer):
        self.answer, self.paths = answer, []

    def get(self, url, **_kwargs):
        self.paths.append(httpx.URL(url).path)
        return self.answer(self.paths[-1])


def test_rejected_anonymous_requests_store_nothing(full, monkeypatch):
    stripe = _Stripe(lambda _path: FakeResponse(404, {"error": {"message": "No such checkout.session"}}))
    monkeypatch.setattr(pinata_module, "get_active_stripe_httpx", lambda: stripe)
    monkeypatch.setattr(app_module, "verify_webhook_signature", lambda *_args: False)
    before = dict(full.fake.files)
    assert full.client.post("/stripe/webhook", data=b"{}").status_code == 400
    assert full.client.post("/stripe/webhook", data=b"{}", headers={"Stripe-Signature": "t=1,v1=x"}).status_code == 400
    for path in ("/success", "/mobile/success-close"):
        for session_id in (None, "", "cs_test_unknown", "../../customers/cus_9", "cs_test_1/line_items", "cs_test_1?expand[]=customer"):
            full.client.get(path, query_string={"session_id": session_id} if session_id is not None else {})
    assert full.fake.files == before
    # The id is part of the URL that the secret key is used for.
    assert stripe.paths == ["/v1/checkout/sessions/cs_test_unknown"] * 2


def test_the_public_price_list_asks_stripe_once_and_never_shows_its_errors(full, monkeypatch):
    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: {"basic": f"price_{uuid.uuid4().hex}"})
    stripe = _Stripe(lambda _path: FakeResponse(401, {"error": {"message": "Invalid API Key provided: sk_live_abcd"}}))
    monkeypatch.setattr(pinata_module, "get_active_stripe_httpx", lambda: stripe)
    failed = full.client.get("/stripe/price-details")
    assert failed.status_code == 400 and b"sk_live" not in failed.data

    prices = {"basic": f"price_{uuid.uuid4().hex}"}
    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: prices)
    stripe = _Stripe(lambda _path: FakeResponse(200, {"id": "price", "unit_amount": 2000, "currency": "usd"}))
    monkeypatch.setattr(pinata_module, "get_active_stripe_httpx", lambda: stripe)
    answers = [full.client.get("/stripe/price-details").get_json() for _ in range(5)]
    assert len(stripe.paths) == 1 and answers == [answers[0]] * 5
    assert answers[0]["prices"]["basic"]["unit_amount"] == 2000

    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: (_ for _ in ()).throw(RuntimeError("internal detail")))
    assert b"internal detail" not in full.client.get("/stripe/prices").data


def test_made_up_api_keys_cost_a_bounded_number_of_storage_calls(full, monkeypatch):
    def ask(key):
        return full.client.get("/v1/models", headers={"Authorization": f"Bearer {key}"})

    def untagged(**changes) -> str:
        """A key as they were issued before keys carried a tag."""
        key = "pryv_" + uuid.uuid4().hex * 2
        _new_api_key(full, key_index_hash=api_auth.compute_api_key_index_hash(key), key_bcrypt_hash=None, **changes)
        return key

    monkeypatch.setattr(api_auth, "_UNKNOWN_KEY_LOOKUPS", deque(), raising=False)
    monkeypatch.setattr(api_auth, "_LISTED_KEYS", (float("-inf"), frozenset()), raising=False)
    in_use, idle, issued = untagged(), untagged(), _new_api_key(full)[0]
    assert ask(in_use).status_code == 200
    lookups, listings, real_get = [], [], full.fake.get

    def get(url, params=None, **kwargs):
        lookups.append((params or {}).get("keyvalues[key_index_hash]"))
        if "keyvalues[type]" in (params or {}) and lookups[-1] is None:
            listings.append(params["keyvalues[type]"])
        return real_get(url, params=params, **kwargs)

    monkeypatch.setattr(full.fake, "get", get)
    made_up = ["pryv_" + uuid.uuid4().hex * 2 for _ in range(100)]
    answers = [ask(key) for key in made_up]
    assert {answer.status_code for answer in answers} == {401, 429}
    asked = {api_auth.compute_api_key_index_hash(key) for key in made_up} & set(lookups)
    assert len(asked) == api_auth._UNKNOWN_KEY_LOOKUPS_PER_MINUTE
    assert answers[-1].get_json()["error"]["code"] == "rate_limited" and int(answers[-1].headers["Retry-After"]) > 0

    # Meanwhile the keys that people use go on working, also after their verification has expired.
    monkeypatch.setattr(api_auth, "_API_KEY_CACHE_TTL_MS", -1)
    assert [ask(key).status_code for key in (issued, in_use, issued, in_use)] == [200] * 4
    # And so does an old key that this worker has not seen: made-up ones cannot keep its owner out.
    assert [ask(idle).status_code for _ in range(3)] == [200] * 3
    assert listings == ["api_key"]  # one listing told that, for all of them


# --- A chat goes to the provider that the user chose, and to no other.


@pytest.mark.parametrize("model_id", [MODEL, "claude-sonnet-5-5", "gemini-4-neon", "grok-4.7"])
def test_titles_summaries_and_branches_ask_no_provider(legacy, monkeypatch, model_id):
    import ai_functions

    asked = []
    monkeypatch.setattr(ai_functions, "get_ai_response", lambda *args, **kwargs: asked.append(kwargs) or "By a model")
    chat_id, branch_id = str(uuid.uuid4()), str(uuid.uuid4())
    question = "My name is Zelda Quibble, SSN 536-90-4399, please explain my HIV test result to me in simple words."
    answer = " ".join(["A long answer."] * 40)
    assert _prompt(legacy, chat_id, question, answer, monkeypatch, modelId=model_id).status_code == 202
    [asked_message, given] = legacy.client.get("/chat", query_string={"userId": USER, "chatId": chat_id}).get_json()["messages"]
    # The client sends the summary back as context. Without a model it is the whole redacted answer, as in encrypted chats.
    assert (given["summary"], given["content"]) == (answer, answer)
    branch = {"userId": USER, "sourceChatId": chat_id, "branchFromMessageId": asked_message["id"], "newChatId": branch_id}
    assert legacy.client.post("/chat/branch", json=branch).status_code == 201
    history = legacy.client.get("/chat-history", query_string={"userId": USER}).get_json()
    title = question[:77] + "..."
    assert {item["id"]: item["title"] for item in history} == {chat_id: title, branch_id: title}
    assert asked == []


def test_a_title_is_the_beginning_of_what_the_user_wrote():
    names = {"<PERSON_1>": "Zelda Quibble", "<EMAIL_ADDRESS_1>": "z@example.com"}
    title = pinata_module.generate_title
    assert title("  I am <PERSON_1>.\n", names) == "I am Zelda Quibble."
    cut = title("Write to <EMAIL_ADDRESS_1> about " + "x" * 100, names)
    assert cut == "Write to z@example.com about " + "x" * 48 + "..." and len(cut) == 80
    assert (title("   ", names), title("Hi", None)) == ("New Chat", "Hi")
