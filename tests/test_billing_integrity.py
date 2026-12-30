"""Money must survive storage errors, parallel workers, repeated events and events about other subscriptions."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import io
import json
import os
import random
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import ai_functions
import app as app_module
import apple_iap
import pinata
import stripe_links
from pinata_fake import FakePinata, FakeResponse

USER, OTHER = "a" * 64, "b" * 64
DAY = 86_400_000
PERIOD_END = int(time.time() * 1000) + DAY  # of the current Apple period
pytestmark = pytest.mark.encrypted_storage  # the real storage code, on the in-memory Pinata fake


class _Limiter:
    def check_rate_limit(self, **_kwargs):
        return True, {}


class _Stripe:
    """Stripe's side: the current state of every subscription."""

    headers: dict = {}

    def __init__(self):
        self.subscriptions: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.down = False

    def get(self, url, **_kwargs):
        if self.down:
            raise ConnectionError("Stripe does not answer")
        record = {**self.subscriptions, **self.sessions}[url.rsplit("/", 1)[-1]]
        return SimpleNamespace(status_code=200, text="", json=lambda: dict(record))

    def post(self, _url, **_kwargs):
        return SimpleNamespace(status_code=200, text="", json=dict)


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name, value in {
        "PNT_GATEWAY_HOST": "pinata.local", "PNT_JWT": "jwt", "OPENAI_API_KEY": "x", "XAI_API_KEY": "x", "CLAUDE_API_KEY": "x",
        "GOOGLE_API_KEY": "x", "PLAN_MAX_USD_SPENT_FREE": "0", "PLAN_MAX_USD_SPENT_BASIC": "6", "PLAN_MAX_USD_SPENT_PRO": "19",
        "WALLET_HASH_SALT": "salt", "PII_APPROVAL_HMAC_SECRET": "pii", "API_KEY_INDEX_PEPPER": "pepper", "MCP_INTERNAL_SHARED_SECRET": "mcp",
        "PRYV_STORAGE_LOCK_DIR": str(tmp_path / "locks"), "PII_DRAFT_DB_PATH": str(tmp_path / "pii.sqlite3"),
    }.items():
        monkeypatch.setenv(name, value)
    fake, stripe = FakePinata(), _Stripe()
    monkeypatch.setattr(pinata, "pinata_httpx", fake)
    monkeypatch.setattr(pinata, "stripe_httpx", stripe)
    monkeypatch.setattr(pinata, "STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(pinata, "STRIPE_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setattr(pinata, "get_plan_by_id", lambda plan_id: {"tier": plan_id} if plan_id in ("basic", "pro") else None)
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _Limiter())
    monkeypatch.setattr(app_module, "anonymize_prompt", lambda text, *a, **k: {"clean_prompt": text, "pii_parameters": {}})
    for cache in (pinata._subscription_cache, pinata._user_cache, pinata._api_account_cache, pinata._api_ledger_cache, pinata._cid_json_cache):
        cache._cache.clear()
    pinata._recent_subscription_events.clear()
    before = set(threading.enumerate())
    app = app_module.create_app()
    yield SimpleNamespace(app=app, client=app.test_client(), fake=fake, stripe=stripe, monkeypatch=monkeypatch)
    # Background writes must end here: later they would meet the real storage client.
    for name in ("PROMPT_JOB_EXECUTOR", "PROMPT_FETCH_EXECUTOR", "PROMPT_POST_EXECUTOR"):
        executor = getattr(app_module, name, None)
        if executor is not None:
            executor.shutdown(wait=True)
            setattr(app_module, name, None)
    for thread in set(threading.enumerate()) - before:
        if thread.name != "job-pruner":  # runs for as long as the process
            thread.join(10)


def _send(env, event_type: str, obj: dict, event_id: str | None = None, **event):
    body = json.dumps({"id": event_id or f"evt_{uuid.uuid4().hex}", "type": event_type, "created": 1, "data": {"object": obj}, **event}).encode()
    ts = str(int(time.time()))
    signature = hmac.new(b"whsec_test", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return env.client.post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={ts},v1={signature}"})


def _purchase(usd: int, payment: str) -> dict:
    return {"id": "cs_1", "mode": "payment", "payment_intent": payment,
            "metadata": {"user_id": USER, "kind": "api_credits", "credit_microusd": str(usd * 1_000_000)}}


def _fail_once(env, matches, nth: int = 1):
    """The nth storage request from now on that matches is answered with an error."""
    state = {"left": nth}

    def wrap(name):
        original = getattr(env.fake, name)

        def call(url, *args, **kwargs):
            if state["left"] and matches(name, str(url), kwargs):
                state["left"] -= 1
                if state["left"] == 0:
                    return FakeResponse(429, {"error": {"message": "rate limited"}})
            return original(url, *args, **kwargs)

        env.monkeypatch.setattr(env.fake, name, call)

    for name in ("get", "post"):
        wrap(name)


def _is_listing(kind: str):
    return lambda name, url, kwargs: name == "get" and (kwargs.get("params") or {}).get("keyvalues[type]") == kind


def _is_upload(file_name: str):
    return lambda name, url, kwargs: name == "post" and (kwargs.get("data") or {}).get("name") == file_name


def _balance(env) -> int:
    with env.app.app_context():
        return pinata.get_api_account(USER, bypass_cache=True)[0]["balance_microusd"]


def _ledger(env, reason: str | None = None) -> list[dict]:
    with env.app.app_context():
        entries, _ = pinata.get_api_ledger(USER, time.strftime("%Y-%m", time.gmtime()), bypass_cache=True)
    return [entry for entry in entries if reason in (None, entry["reason"])]


@pytest.mark.parametrize(
    ("failure", "nth"),
    [(_is_listing("api_account"), 1), (_is_listing("api_ledger"), 1), (_is_upload("api-account.json"), 1)],
    ids=["balance-read", "ledger-read", "balance-write"],
)
def test_a_storage_error_during_a_top_up_keeps_the_balance_and_asks_stripe_to_repeat(env, failure, nth):
    assert _send(env, "checkout.session.completed", _purchase(100, "pi_1")).status_code == 200
    pinata._api_ledger_cache._cache.clear()
    _fail_once(env, failure, nth)
    assert _send(env, "checkout.session.completed", _purchase(10, "pi_2"), "evt_same").status_code >= 500
    assert _balance(env) == 100_000_000
    assert _send(env, "checkout.session.completed", _purchase(10, "pi_2"), "evt_same").status_code == 200
    assert _balance(env) == 110_000_000
    assert [entry["amount_microusd"] for entry in _ledger(env, "purchase")] == [100_000_000, 10_000_000]


def test_a_payment_is_credited_once_across_months_and_event_ids(env, monkeypatch):
    assert _send(env, "checkout.session.completed", _purchase(10, "pi_1"), "evt_1").status_code == 200
    # The same payment again: a week later in the next month, and as a second event object.
    real = pinata.now
    monkeypatch.setattr(pinata, "_utc_year_month", lambda ts_ms: "next" if ts_ms > real() else time.strftime("%Y-%m", time.gmtime()))
    monkeypatch.setattr(pinata, "now", lambda: real() + 60_000)
    with env.app.app_context():
        for event_id in ("evt_1", "evt_2"):
            pinata.apply_api_balance_delta(user_id=USER, delta_microusd=10_000_000, reason="purchase", stripe_event_id=event_id, stripe_payment_intent="pi_1")
        assert pinata.get_api_ledger(USER, "next", bypass_cache=True)[0] == []
    assert _balance(env) == 10_000_000


def test_balance_changes_wait_for_other_worker_processes(env, monkeypatch):
    monkeypatch.setattr(pinata, "STORAGE_LOCK_TIMEOUT_S", 0.05)
    with env.app.app_context():
        fd = os.open(pinata._storage_lock_path(USER), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)  # as another worker would hold it
        try:
            with pytest.raises(pinata.StorageEpochError):
                pinata.apply_api_balance_delta(user_id=USER, delta_microusd=1, reason="purchase")
        finally:
            os.close(fd)


def test_delivered_output_takes_what_is_left_of_the_balance(env):
    with env.app.app_context():
        pinata.apply_api_balance_delta(user_id=USER, delta_microusd=1_000, reason="purchase")
        with pytest.raises(ValueError, match="INSUFFICIENT_CREDITS"):
            pinata.apply_api_balance_delta(user_id=USER, delta_microusd=-5_000, reason="usage")
        _account, entry = pinata.apply_api_balance_delta(user_id=USER, delta_microusd=-5_000, reason="usage", floor_at_zero=True)
    assert entry["amount_microusd"] == -1_000
    assert _balance(env) == 0


def test_a_debit_that_could_not_be_booked_costs_nothing(env):
    with env.app.app_context():
        pinata.apply_api_balance_delta(user_id=USER, delta_microusd=1_000, reason="purchase")
        _fail_once(env, _is_upload(f"api-ledger-{time.strftime('%Y-%m', time.gmtime())}.json"))
        with pytest.raises(pinata.StorageEpochError):
            pinata.apply_api_balance_delta(user_id=USER, delta_microusd=-400, reason="usage")
    assert _balance(env) == 1_000
    assert [entry["reason"] for entry in _ledger(env)] == ["purchase"]


# One storage server for several worker processes, as the enclave's four share Pinata.
WORKER = """
import base64, http.client, json, os, sys, threading
sys.path[:0] = sys.argv[1:3]
port, jobs = int(sys.argv[3]), json.loads(sys.argv[4])
import flask, app, pinata
from pinata_fake import FakeResponse

connections = threading.local()

class SharedPinata:
    headers = {}
    def call(self, method, url, **kwargs):
        kwargs = {key: kwargs[key] for key in ("params", "data", "files", "json") if kwargs.get(key) is not None}
        if "files" in kwargs:
            name, stream, mime = kwargs["files"]["file"]
            kwargs["files"] = [name, base64.b64encode(stream.read()).decode(), mime]
        if not hasattr(connections, "client"):
            connections.client = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        connections.client.request("POST", "/", json.dumps([method, str(url), kwargs]).encode())
        status, payload = json.loads(connections.client.getresponse().read())
        return FakeResponse(status, payload)
    get = lambda self, url, **kwargs: self.call("get", url, **kwargs)
    post = lambda self, url, **kwargs: self.call("post", url, **kwargs)
    delete = lambda self, url, **kwargs: self.call("delete", url, **kwargs)

pinata.pinata_httpx = SharedPinata()
flask_app = flask.Flask("worker")
flask_app.config.update({"PNT_API_BILLING_GROUP_ID": "billing", "PNT_USERS": "users"})
print("ready", flush=True)
sys.stdin.readline()
results = []

def work(kind, user, *args):
    with flask_app.app_context():
        try:
            if kind == "debit":
                pinata.apply_api_balance_delta(user_id=user, delta_microusd=-args[0], reason="usage")
            elif kind == "pay":
                pinata.apply_api_balance_delta(user_id=user, delta_microusd=args[0], reason="purchase",
                                               stripe_event_id=args[1], stripe_payment_intent=args[2])
            else:
                app._finalize_user_spend_best_effort(user, "gpt-6.2-sol", args[0])
            results.append([kind, user, "ok"])
        except ValueError as error:
            results.append([kind, user, str(error)])

threads = [threading.Thread(target=lambda mine=jobs[start::6]: [work(*job) for job in mine]) for start in range(6)]
for thread in threads: thread.start()
for thread in threads: thread.join()
print(json.dumps(results), flush=True)
"""


@pytest.fixture
def storage_server():
    fake = FakePinata()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            method, url, kwargs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "files" in kwargs:
                name, body, mime = kwargs["files"]
                kwargs["files"] = {"file": (name, io.BytesIO(base64.b64decode(body)), mime)}
            response = getattr(fake, method)(url, **kwargs)
            answer = json.dumps([response.status_code, response.json()]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(fake=fake, port=server.server_address[1])
    server.shutdown()
    server.server_close()


def _store(fake, document: dict, group: str, **keyvalues) -> None:
    fake.post("https://uploads.pinata.cloud/v3/files", data={"group_id": group, "keyvalues": json.dumps(keyvalues), "name": "x.json"},
              files={"file": ("x.json", io.BytesIO(json.dumps(document).encode()), "application/json")})


def _stored(fake, **keyvalues):
    return fake.document(fake.objects(**keyvalues)[0])


def _in_three_workers(storage_server, tmp_path, jobs: list[list]) -> Counter:
    """Do the jobs at once in three processes with six threads each. Returns how often each had which outcome."""
    random.Random(7).shuffle(jobs)
    repo = str(Path(app_module.__file__).parent)
    env = {**os.environ, "PRYV_STORAGE_LOCK_DIR": str(tmp_path / "locks"), "PNT_JWT": "jwt", "PNT_GATEWAY_HOST": "pinata.local"}
    workers = [subprocess.Popen([sys.executable, "-c", WORKER, repo, f"{repo}/tests", str(storage_server.port), json.dumps(jobs[start::3])],
                                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for start in range(3)]
    try:
        for worker in workers:
            assert worker.stdout.readline().strip() == "ready", worker.stderr.read()
        for worker in workers:
            worker.stdin.write("go\n")
            worker.stdin.flush()
        return Counter(tuple(row) for worker in workers for row in json.loads(worker.communicate(timeout=90)[0]))
    finally:
        for worker in workers:
            worker.kill()
            worker.wait()


def test_credits_are_exact_across_processes_and_threads(storage_server, tmp_path):
    spender, buyer, fake = "1" * 64, "2" * 64, storage_server.fake
    for user, microusd in ((spender, 1_000_000), (buyer, 50_000_000)):
        _store(fake, {"user_id": user, "balance_microusd": microusd, "created_at": 1, "updated_at": 1}, "billing", user_id=user, type="api_account")
    # $1.00 pays for 20 calls at $0.05. One $100 payment is reported by two events, each delivered three times.
    outcomes = _in_three_workers(storage_server, tmp_path, [
        *[["debit", spender, 50_000]] * 40, *[["debit", buyer, 50_000]] * 40,
        *[["pay", buyer, 100_000_000, f"evt_{number % 2}", "pi_1"] for number in range(6)],
    ])
    assert outcomes[("debit", spender, "ok")] == outcomes[("debit", spender, "INSUFFICIENT_CREDITS")] == 20
    assert _stored(fake, user_id=spender, type="api_account")["balance_microusd"] == 0
    assert len(_stored(fake, user_id=spender, type="api_ledger")) == 20
    assert _stored(fake, user_id=buyer, type="api_account")["balance_microusd"] == 148_000_000
    assert Counter(entry["reason"] for entry in _stored(fake, user_id=buyer, type="api_ledger")) == {"usage": 40, "purchase": 1}


def test_monthly_usage_is_exact_across_processes_and_threads(storage_server, tmp_path):
    subscriber, fake = "3" * 64, storage_server.fake
    _store(fake, {**pinata.create_new_user(), "tier": "basic"}, "users", user_id=subscriber)
    _in_three_workers(storage_server, tmp_path, [["spend", subscriber, 0.05]] * 40)
    user = _stored(fake, user_id=subscriber)
    assert (round(user["usd_spent_in_period"], 6), user["requests_by_model"]) == (2.0, {"gpt-6.2-sol": 40})


# --- Subscriptions


def _subscribe(env, subscription_id: str, tier: str = "pro", status: str = "active"):
    now_s = int(time.time())
    env.stripe.subscriptions[subscription_id] = {
        "id": subscription_id, "status": status, "customer": "cus_1", "metadata": {"user_id": USER}, "cancel_at_period_end": False,
        "current_period_start": now_s, "current_period_end": now_s + 86400, "items": {"data": [{"price": {"id": tier}}]},
    }
    return _send(env, "checkout.session.completed", {"id": "cs_1", "mode": "subscription", "metadata": {"user_id": USER}, "subscription": subscription_id})


def _apple(env, status: str, *, original: str = "orig_1", tier: str = "pro", ends: int = PERIOD_END, signed: int | None = None,
           environment: str = "Production", **terms) -> None:
    """What the notification route stores for one statement of Apple about a subscription."""
    with env.app.app_context():
        pinata.save_user_subscription(
            user_id=USER, subscription_id=f"tx_{original}", status=status, provider="apple", original_transaction_id=original, tier=tier,
            plan_id=f"pryv.{tier}", webhook_data={"environment": environment, "current_period_start": ends - 30 * DAY,
                                                  "current_period_end": ends, "expires_at": ends, "last_seen_at": signed, **terms})


def _plan(env, **kwargs) -> tuple:
    """What the customer gets: provider, status and tier while there is access, else None."""
    pinata._forget_cached_profile(USER)
    with env.app.app_context():
        status = pinata.check_user_has_active_subscription(USER, **{"allow_live_refresh": False, "apple_environment": "Production", **kwargs})
    return (status["provider"], status["status"], status["tier"]) if status["has_subscription"] else (None, status["status"])


def test_a_paid_subscription_that_could_not_be_stored_is_delivered_again(env):
    _fail_once(env, _is_upload(pinata.PNT_STRIPE_SUB_FILE_NAME))
    assert _subscribe(env, "sub_1").status_code == 500
    assert _plan(env) == (None, None)
    assert _subscribe(env, "sub_1").status_code == 200  # not swallowed as a duplicate of the failed one
    assert _plan(env) == ("stripe", "active", "pro")


@pytest.mark.parametrize("event_type", ["invoice.payment_succeeded", "invoice.payment_failed"])
def test_an_invoice_event_that_could_not_be_stored_is_delivered_again(env, event_type):
    _subscribe(env, "sub_1")
    env.stripe.subscriptions["sub_1"]["status"] = "past_due"
    _fail_once(env, _is_upload(pinata.PNT_STRIPE_SUB_FILE_NAME))
    assert _send(env, event_type, {"id": "in_1", "subscription": "sub_1"}).status_code == 500
    assert _send(env, event_type, {"id": "in_1", "subscription": "sub_1"}).status_code == 200
    assert _plan(env) == (None, "past_due")


def test_events_about_another_subscription_do_not_end_or_downgrade_the_running_one(env):
    _subscribe(env, "sub_old", tier="basic")
    _subscribe(env, "sub_new")
    running = ("stripe", "active", "pro")
    old = env.stripe.subscriptions["sub_old"]
    for change in ({"cancel_at_period_end": True}, {"status": "past_due"}, {"status": "canceled"}):  # cancelled in the portal, not paid, over
        old.update(change)
        assert _send(env, "customer.subscription.updated", old).status_code == 200
        assert _plan(env) == running, change
    assert _send(env, "customer.subscription.deleted", old).status_code == 200
    assert _plan(env) == running
    _apple(env, "expired", original="orig_before", tier="basic")
    _apple(env, "active", original="orig_before", tier="basic", auto_renew_status=False)
    _apple(env, "active", original="orig_testflight", tier="basic", environment="Sandbox")
    assert _plan(env) == running
    assert _send(env, "customer.subscription.deleted", env.stripe.subscriptions["sub_new"]).status_code == 200
    assert _plan(env) == (None, None)


def test_the_end_of_one_apple_subscription_is_not_the_end_of_another(env):
    _apple(env, "active", original="orig_new")
    _apple(env, "expired", original="orig_old", ends=PERIOD_END + DAY)
    assert _plan(env) == ("apple", "active", "pro")


def test_an_ended_subscription_does_not_hide_one_that_still_has_to_be_paid(env):
    _subscribe(env, "sub_new", status="past_due")
    env.stripe.subscriptions["sub_old"] = {**env.stripe.subscriptions["sub_new"], "id": "sub_old", "status": "canceled"}
    _send(env, "customer.subscription.updated", env.stripe.subscriptions["sub_old"])
    with env.app.app_context():
        assert pinata.get_user_subscription(USER)["subscription_id"] == "sub_new"


def test_a_late_event_does_not_undo_what_stripe_says_now(env):
    _subscribe(env, "sub_1")
    late = dict(env.stripe.subscriptions["sub_1"], status="incomplete")
    assert _send(env, "customer.subscription.created", late).status_code == 200
    env.stripe.down = True  # nobody can say whether the snapshot is still true
    assert _send(env, "customer.subscription.created", late).status_code == 500
    assert _send(env, "customer.subscription.updated", dict(late, status="past_due")).status_code == 500
    assert _plan(env) == ("stripe", "active", "pro")


@pytest.mark.parametrize("status", ["active", "billing_retry"])
@pytest.mark.parametrize("ending", ["expired", "refunded", "revoked"])
def test_an_apple_subscription_ends_when_apple_says_so(env, status, ending):
    _apple(env, status, signed=1_000_000_000_000)
    assert _plan(env) == ("apple", status, "pro")
    _apple(env, ending, signed=1_000_000_001_000)
    assert _plan(env) == (None, ending)


def test_only_apples_latest_statement_about_the_current_period_counts(env):
    signed = 1_000_000_000_000
    _apple(env, "active", signed=signed)
    _apple(env, "refunded", ends=PERIOD_END - 30 * DAY, signed=signed + 9_000)  # last month was refunded, not this one
    assert _plan(env) == ("apple", "active", "pro")
    _apple(env, "refunded", signed=signed + 1_000)
    _apple(env, "active", signed=signed + 500, tier="basic")  # delivered late
    assert _plan(env) == (None, "refunded")
    _apple(env, "active", signed=signed + 3_000)  # the refund was reversed
    _apple(env, "refunded", signed=signed + 1_000)  # delivered again
    assert _plan(env) == ("apple", "active", "pro")
    _apple(env, "revoked", signed=signed, last_reconciled_at=int(time.time() * 1000))  # the App Store's live answer
    assert _plan(env) == (None, "revoked")


def test_only_a_refund_counts_as_a_refund():
    states = {name: apple_iap._status_from_components(notification_type=name, expires_at_ms=int(time.time() * 1000) + 60_000)[0]
              for name in ("REFUND", "REFUND_REVERSED", "REFUND_DECLINED", "CONSUMPTION_REQUEST")}
    assert states == {"REFUND": "refunded", "REFUND_REVERSED": "active", "REFUND_DECLINED": "active", "CONSUMPTION_REQUEST": "active"}


def test_apples_live_answer_beats_an_older_receipt_but_not_a_newer_purchase():
    def entitlement(status: str, expires: int, signed: int):
        return SimpleNamespace(normalized_status=status, expires_at_ms=expires, last_seen_at_ms=signed)

    receipt, live = entitlement("active", 9, 100), entitlement("revoked", 9, 200)
    assert apple_iap.select_best_entitlement(receipt, live) is live
    bought_again = entitlement("active", 20, 150)  # the live answer does not know this period yet
    assert apple_iap.select_best_entitlement(bought_again, live) is bought_again


def test_a_lost_message_about_the_end_is_made_up_for_by_asking_once(env, monkeypatch):
    asked, ends = [], int(time.time() * 1000) + 60_000

    def live_answer(original_transaction_id, _environment):
        asked.append(original_transaction_id)
        return apple_iap.AppleEntitlement(
            provider="apple", subscription_id="tx", latest_transaction_id="tx", original_transaction_id=original_transaction_id, product_id="pryv.pro",
            tier="pro", status="expired", normalized_status="expired", current_period_start_ms=1, current_period_end_ms=ends, expires_at_ms=ends,
            grace_period_expires_at_ms=None, auto_renew_status=None, environment="Production", subscription_group_identifier=None,
            app_account_token=None, apple_status="EXPIRED", last_seen_at_ms=ends, raw_signed_transaction="", raw_signed_renewal_info="",
            raw_signed_notification="")

    monkeypatch.setattr(apple_iap, "fetch_latest_apple_entitlement", live_answer)
    real = pinata.now
    _apple(env, "active", original="orig_1234567", ends=ends)
    assert _plan(env, allow_live_refresh=True) == ("apple", "active", "pro")
    assert asked == []  # not before the period ends
    monkeypatch.setattr(pinata, "now", lambda: real() + 120_000)
    assert _plan(env, allow_live_refresh=True) == (None, "expired")
    assert asked == ["orig_1234567"]

    _subscribe(env, "sub_1")
    env.stripe.subscriptions["sub_1"]["status"] = "canceled"
    monkeypatch.setattr(pinata, "now", lambda: real() + 2 * DAY)
    assert _plan(env, allow_live_refresh=True) == (None, "canceled")


def test_apple_repeats_a_notification_that_could_not_be_processed(env, monkeypatch):
    monkeypatch.setattr(apple_iap, "APPLE_IAP_ENABLED", True)
    transaction = SimpleNamespace(originalTransactionId="orig_1", transactionId="tx_1", appAccountToken=None)
    payload = SimpleNamespace(data=None, notificationUUID="uuid-1", rawNotificationType="EXPIRED", rawSubtype=None)
    monkeypatch.setattr(apple_iap, "decode_signed_notification_components", lambda _signed: (payload, transaction, None, "Production"))
    monkeypatch.setattr(apple_iap, "find_user_by_original_transaction_id", lambda _id: USER)
    monkeypatch.setattr(apple_iap, "notification_to_entitlement", lambda _signed: (_ for _ in ()).throw(RuntimeError("broken")))
    assert env.client.post("/apple-iap/notifications", json={"signedPayload": "x"}).status_code == 500


def test_one_apple_purchase_is_claimed_by_one_account(env, monkeypatch):
    ends = int(time.time() * 1000) + DAY
    entitlement = apple_iap.AppleEntitlement(
        provider="apple", subscription_id="tx", latest_transaction_id="tx", original_transaction_id="orig_1", product_id="pryv.pro", tier="pro",
        status="active", normalized_status="active", current_period_start_ms=1, current_period_end_ms=ends, expires_at_ms=ends,
        grace_period_expires_at_ms=None, auto_renew_status=True, environment="Production", subscription_group_identifier=None, app_account_token=None,
        apple_status="ACTIVE", last_seen_at_ms=1_000_000_000_000, raw_signed_transaction="", raw_signed_renewal_info="", raw_signed_notification="")
    monkeypatch.setattr(apple_iap, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(apple_iap, "normalize_from_signed_transaction_with_diagnostics",
                        lambda *_args: (entitlement, apple_iap._make_verification_diagnostics("Production")))
    monkeypatch.setattr(apple_iap, "fetch_latest_apple_entitlement", lambda *_args: entitlement)
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    look_up, together = pinata.find_user_id_by_original_transaction_id, threading.Barrier(2)

    def look_up_together(original_transaction_id):
        owner = look_up(original_transaction_id)
        with contextlib.suppress(threading.BrokenBarrierError):
            together.wait(1)  # both accounts have looked before either saves, if nothing keeps the second one out
        return owner

    monkeypatch.setattr(pinata, "find_user_id_by_original_transaction_id", look_up_together)
    answers = {}

    def claim(user_id: str):
        answers[user_id] = env.app.test_client().post("/apple-iap/verify", json={"userId": user_id, "signedTransaction": "x"}).status_code

    threads = [threading.Thread(target=claim, args=(user_id,)) for user_id in (USER, OTHER)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers.values()) == [200, 409]


def test_no_owner_is_never_assumed_when_storage_cannot_answer(env):
    _fail_once(env, lambda name, url, kwargs: "keyvalues[original_transaction_id]" in (kwargs.get("params") or {}))
    with env.app.app_context(), pytest.raises(pinata.StorageEpochError):
        pinata.find_user_id_by_original_transaction_id("orig_1")


def test_a_subscriber_cannot_buy_a_second_subscription(env, monkeypatch):
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: {"pro": "price_pro"})
    buy = lambda: env.client.post("/stripe/create-checkout-session", json={"userId": USER, "tier": "pro"})  # noqa: E731
    monkeypatch.setattr(env.stripe, "post", lambda *_args, **_kwargs: SimpleNamespace(status_code=200, json=lambda: {"id": "cs_1", "url": "https://x"}))
    assert buy().status_code == 200
    _subscribe(env, "sub_1", tier="basic")
    refused = buy()
    assert (refused.status_code, refused.get_json()["code"], refused.get_json()["provider"]) == (409, "ALREADY_SUBSCRIBED", "stripe")
    pinata._forget_cached_profile(USER)
    _fail_once(env, lambda name, url, kwargs: name == "get" and (kwargs.get("params") or {}).get("keyvalues[user_id]") == USER)
    assert buy().status_code == 503


def test_the_success_page_tells_the_truth(env):
    _subscribe(env, "sub_1")
    env.stripe.subscriptions["sub_unpaid"] = {**env.stripe.subscriptions["sub_1"], "id": "sub_unpaid", "status": "incomplete"}
    for session, subscription in (("cs_test_paid", "sub_1"), ("cs_test_unpaid", "sub_unpaid"), ("cs_test_open", None)):
        env.stripe.sessions[session] = {"id": session, "metadata": {"user_id": USER}, "subscription": subscription}
    pages = {session: env.client.get("/success", query_string={"session_id": session}).get_data(as_text=True)
             for session in ("cs_test_paid", "cs_test_unpaid", "cs_test_open", "cs_test_unknown", "")}
    assert {session: "Your subscription is active" in page for session, page in pages.items()} == {
        "cs_test_paid": True, "cs_test_unpaid": False, "cs_test_open": False, "cs_test_unknown": False, "": False}
    assert {session: "payment=success" in page for session, page in pages.items()} == {
        "cs_test_paid": True, "cs_test_unpaid": False, "cs_test_open": False, "cs_test_unknown": False, "": False}
    assert _plan(env) == ("stripe", "active", "pro")


# --- Paid model calls need a payment


def _use(env, usd: float) -> None:
    with env.app.app_context():
        user, file_id = pinata.get_user(USER)
        pinata.save_user({**user, "usd_spent_in_period": usd}, USER, file_id)


def _used(env) -> float:
    pinata._forget_cached_profile(USER)
    with env.app.app_context():
        return pinata.get_user(USER)[0]["usd_spent_in_period"]


def _wait_for(condition) -> None:
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert condition()


def _send_video(env, monkeypatch, describe):
    """A prompt with a video of six frames, described five at a time. `describe` stands in for the model."""
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    monkeypatch.setattr(app_module, "_run_ffprobe_json", lambda _path: {"format": {"duration": "18.0"}})
    pixel = io.BytesIO()
    Image.new("RGB", (200, 200), "white").save(pixel, "PNG")
    frame = "data:image/png;base64," + base64.b64encode(pixel.getvalue()).decode()
    monkeypatch.setattr(app_module, "_extract_frame_data_url", lambda **_kwargs: frame)
    monkeypatch.setattr(app_module, "get_ai_response", describe)
    payload = {"message": {"id": str(uuid.uuid4()), "content": "what is this", "role": "user", "createdAt": int(time.time() * 1000)},
               "modelId": "gpt-6.2-sol", "userId": USER, "chatId": str(uuid.uuid4()), "noSave": True, "video": {"minFrames": 6, "maxFrames": 6}}
    return env.client.post("/prompt", data={"payload": json.dumps(payload), "video": (io.BytesIO(b"clip"), "clip.mp4", "video/mp4")},
                           content_type="multipart/form-data")


def test_a_video_needs_a_plan_with_something_left(env, monkeypatch):
    describe = lambda **_kwargs: pytest.fail("a model was called without a plan or beyond its cap")  # noqa: E731
    response = _send_video(env, monkeypatch, describe)
    assert (response.status_code, response.get_json()["code"]) == (402, "SUBSCRIPTION_REQUIRED")
    _subscribe(env, "sub_1", tier="basic")
    _use(env, 6.0)
    assert _send_video(env, monkeypatch, describe).get_json()["limit_reached"] is True


@pytest.mark.parametrize("fails", [False, True])
def test_a_described_video_counts_towards_the_plan_whatever_happens_next(env, monkeypatch, fails):
    _subscribe(env, "sub_1", tier="basic")
    _use(env, 1.0)
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 1.0001)  # enough for the video, not for the prompt after it
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: pytest.fail("the cap was reached"))
    described = []

    def describe(**_kwargs):
        if fails and described:
            raise RuntimeError("the provider is down")
        described.append("frames")
        return "word " * 100

    response = _send_video(env, monkeypatch, describe)
    if fails:
        assert (response.status_code, len(described)) == (500, 1)
    else:
        assert (response.get_json()["limit_reached"], len(described)) == (True, 2)
    assert _used(env) > 1.0001


def _mcp(env, path: str, body: dict):
    raw, ts, nonce = json.dumps(body).encode(), str(int(time.time() * 1000)), uuid.uuid4().hex
    digest = hashlib.sha256(raw).hexdigest()
    signature = hmac.new(b"mcp", "\n".join(["POST", path, ts, nonce, digest, USER]).encode(), hashlib.sha256).hexdigest()
    return env.client.post(path, data=raw, headers={
        "Content-Type": "application/json", "X-Pryv-Mcp-Ts": ts, "X-Pryv-Mcp-Nonce": nonce, "X-Pryv-Mcp-Body-Sha256": digest,
        "X-Pryv-Mcp-User-Id": USER, "X-Pryv-Mcp-Signature": signature,
    })


MCP_CALLS = {
    "/internal/mcp/chat": {"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hi"}]},
    "/internal/mcp/agent-command": {"model": "gpt-6.2-sol", "instruction": "write code"},
}


@pytest.mark.parametrize("path", MCP_CALLS)
def test_the_plan_cap_covers_mcp(env, monkeypatch, path):
    asked = []

    def answer(*_args, **_kwargs):
        for _ in range(100):
            asked.append(1)
            yield ["word"] * 100

    monkeypatch.setattr(app_module, "stream_ai_response", answer)
    _subscribe(env, "sub_1", tier="basic")
    whole = _mcp(env, path, MCP_CALLS[path])
    assert (whole.status_code, whole.get_json().get("limitReached"), len(asked)) == (200, None, 100)
    _wait_for(lambda: _used(env) > 0)
    price = _used(env)

    _use(env, 6.0 - price / 2)  # enough for half an answer: it ends there, as in /prompt
    asked.clear()
    half = _mcp(env, path, MCP_CALLS[path])
    assert (half.status_code, half.get_json()["limitReached"]) == (200, True)
    assert 40 <= len(asked) <= 60
    _wait_for(lambda: _used(env) >= 6.0)

    asked.clear()
    refused = _mcp(env, path, MCP_CALLS[path])
    assert (refused.status_code, refused.get_json()["error"]["code"], len(asked)) == (429, "limit_reached", 0)


def test_a_plan_is_not_missing_while_the_enclave_looks_up_its_storage(env, monkeypatch):
    """The enclave answers requests while a thread still asks storage for the ids of its groups."""
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    _subscribe(env, "sub_1")

    def ask():
        for key in pinata.PINATA_GROUP_SPECS:
            env.app.config.pop(key, None)
        pinata._subscription_cache.clear()
        return env.client.get("/subscription-status", query_string={"userId": USER})

    assert ask().get_json()["has_subscription"] is True
    real_get = env.fake.get
    monkeypatch.setattr(env.fake, "get", lambda url, **kwargs: FakeResponse(429, {}) if "/groups/" in str(url) else real_get(url, **kwargs))
    refused = ask()
    assert (refused.status_code, refused.get_json()["code"]) == (503, "STORAGE_UNAVAILABLE")


def _api_key(env, usd: float, **options) -> str:
    from api_key_functions import generate_api_key

    plain, index_hash, bcrypt_hash = generate_api_key()
    with env.app.app_context():
        pinata.apply_api_balance_delta(user_id=USER, delta_microusd=round(usd * 1_000_000), reason="purchase")
        pinata.save_api_key({"key_id": "key-0001", "key_index_hash": index_hash, "key_bcrypt_hash": bcrypt_hash, "account_user_id": USER,
                             "is_active": True, "metadata": {}, **options})
    return plain


def _ask(env, key: str, content: str = "hello " * 50, **body):
    return env.app.test_client().post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                      json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": content}], **body})


@pytest.mark.parametrize("path,body", [
    ("/v1/chat/completions", {"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hello"}]}),
    ("/v1/pii/preview", {"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hello"}]}),
    ("/v1/pii/redact", {"text": "hello"}),
])
def test_a_busy_storage_is_no_billing_error(env, monkeypatch, path, body):
    """The balance of an account changes one call at a time, and a call can wait too long for its turn."""
    key = _api_key(env, 1)

    def busy(**_kwargs):
        raise pinata.StorageEpochError(503, "STORAGE_BUSY", "Storage is busy. Try again.")

    monkeypatch.setattr(app_module, "apply_api_balance_delta", busy)
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: pytest.fail("not paid for"))
    refused = env.client.post(path, json=body, headers={"Authorization": f"Bearer {key}"})
    assert (refused.status_code, refused.get_json()["error"]["code"]) == (503, "storage_unavailable")


@pytest.mark.parametrize("stream", [False, True])
def test_an_api_call_without_an_answer_costs_nothing(env, monkeypatch, stream):
    def broken(*_args, **_kwargs):
        raise RuntimeError("the provider is down")
        yield

    monkeypatch.setattr(app_module, "stream_ai_response", broken)
    key = _api_key(env, 1, daily_spend_limit_usd=0.00001)
    for _ in range(2):  # the refund also counts for the daily limit
        response = _ask(env, key, stream=stream)
        response.get_data()
        assert response.status_code == (200 if stream else 502)
    assert [entry["reason"] for entry in _ledger(env)] == ["purchase", *["usage", "refund"] * 2]
    assert _balance(env) == 1_000_000


def _answer_of(chunks: int, usd_each: float, monkeypatch) -> list:
    """The model streams `chunks` words that cost the customer `usd_each`. Returns the words asked for so far."""
    asked = []

    def answer(*_args, **_kwargs):
        for number in range(chunks):
            asked.append(number)
            yield [f"w{number}"]

    monkeypatch.setattr(app_module, "stream_ai_response", answer)
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda _text, kind, _model, **_kwargs: usd_each / 1.25 if kind == "output" else 0.000008)
    return asked


def test_an_answer_ends_when_the_balance_is_used_up_and_what_was_paid_is_delivered(env, monkeypatch):
    asked = _answer_of(100, 0.01, monkeypatch)
    response = _ask(env, _api_key(env, 0.05))
    error = response.get_json()["error"]
    assert (response.status_code, error["code"]) == (402, "insufficient_credits")
    assert error["details"]["partialContent"] == " ".join(f"w{number}" for number in asked)
    assert len(asked) == 5
    assert _balance(env) == 0


def test_many_calls_at_once_cannot_share_the_last_cents(env, monkeypatch):
    asked = _answer_of(100, 0.01, monkeypatch)
    key, together = _api_key(env, 0.05), threading.Barrier(8)
    stream = app_module.stream_ai_response

    def start_together(*args, **kwargs):
        together.wait(10)  # every call has paid for its input
        yield from stream(*args, **kwargs)

    monkeypatch.setattr(app_module, "stream_ai_response", start_together)
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(_ask(env, key).status_code)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert answers == [402] * 8
    assert len(asked) <= 5 + 8  # what the balance paid for, and at most one step for each call
    assert _balance(env) == 0


def test_a_finished_answer_is_delivered_for_what_is_left_and_the_next_call_is_refused(env, monkeypatch):
    asked = _answer_of(1, 0.004, monkeypatch)
    key = _api_key(env, 0.001)
    for stream in (False, True):
        assert _ask(env, key, stream=stream).status_code == (402 if stream else 200)
    assert len(asked) == 1
    assert _balance(env) == 0


def test_a_customer_who_hangs_up_pays_for_what_arrived(env, monkeypatch):
    _answer_of(100, 0.0001, monkeypatch)
    response = _ask(env, _api_key(env, 1), stream=True)
    received = b""
    for part in response.response:
        received += part if isinstance(part, bytes) else part.encode()
        if b"w9 " in received:
            break
    response.close()
    _wait_for(lambda: _balance(env) < 999_990)
    assert 900 <= 1_000_000 - _balance(env) <= 1_200


def test_answers_with_restored_data_are_not_cached(env, monkeypatch):
    _answer_of(2, 0.0001, monkeypatch)
    key = _api_key(env, 1)
    for stream in (False, True):
        response = _ask(env, key, stream=stream)
        response.get_data()
        assert "no-store" in response.headers["Cache-Control"]


# --- Test money


def test_sandbox_credits_buy_no_model_call(env, monkeypatch):
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")
    monkeypatch.setenv("PNT_SANDBOX_HOSTS", "api-sandbox.example.com")
    monkeypatch.setattr(ai_functions, "_get_openai_client", lambda **_kwargs: pytest.fail("the real provider was asked"))
    with env.app.test_request_context(headers={"Host": "api-sandbox.example.com"}):
        words = [word for chunk in ai_functions.stream_ai_response("hi", "gpt-6.2-sol", None) for word in chunk]
        assert " ".join(words) == ai_functions.get_ai_response("gpt-6.2-sol", [{"role": "user", "content": "hi"}]) == ai_functions.SANDBOX_ANSWER
    with env.app.test_request_context(headers={"Host": "api.example.com"}), pytest.raises(pytest.fail.Exception):
        list(ai_functions.stream_ai_response("hi", "gpt-6.2-sol", None))


@pytest.mark.parametrize(("key", "livemode", "status"), [
    ("sk_live_x", True, 200), ("sk_live_x", False, 400), ("rk_live_x", False, 400), ("sk_test_x", False, 200), ("sk_test_x", True, 400),
])
def test_a_test_payment_never_credits_a_real_account(env, monkeypatch, key, livemode, status):
    monkeypatch.setattr(pinata, "STRIPE_SECRET_KEY", key)
    assert _send(env, "checkout.session.completed", _purchase(10, "pi_1"), livemode=livemode).status_code == status
    assert _balance(env) == (10_000_000 if status == 200 else 0)


def test_credits_wait_for_the_payment(env):
    session = {**_purchase(10, "pi_1"), "payment_status": "unpaid"}
    assert _send(env, "checkout.session.completed", session).status_code == 200
    assert _balance(env) == 0


@pytest.mark.parametrize("invoice", [
    {"subscription": "sub_1"}, {"parent": {"subscription_details": {"subscription": "sub_1"}}},
], ids=["until 2025-02-24", "since 2025-03-31"])
def test_a_failed_invoice_is_understood_in_both_formats_of_stripe(env, invoice):
    _subscribe(env, "sub_1")
    env.stripe.subscriptions["sub_1"]["status"] = "past_due"
    assert _send(env, "invoice.payment_failed", {"id": "in_1", **invoice}).status_code == 200
    assert _plan(env) == (None, "past_due")


def test_stripe_is_asked_in_the_format_this_code_reads():
    assert pinata._build_stripe_httpx("sk_test_x").headers["Stripe-Version"] == "2025-02-24.acacia"


# --- Limits and their errors


def _refusal(env, path: str, body: dict, **kwargs) -> tuple[int, str]:
    response = env.client.post(path, json=body, **kwargs)
    error = response.get_json()["error"]
    return response.status_code, error["message"] if isinstance(error, dict) else error


def test_a_message_that_is_too_long_is_told_the_limit(env, monkeypatch):
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    long = "a" * 20_001
    message = {"id": str(uuid.uuid4()), "content": long, "role": "user", "createdAt": int(time.time() * 1000)}
    prompt = {"message": message, "modelId": "gpt-6.2-sol", "userId": USER, "chatId": str(uuid.uuid4())}
    for path in ("/prompt", "/pii/preview"):
        assert _refusal(env, path, prompt) == (400, "This message has 20,001 characters. The limit is 20,000."), path
        details = env.client.post(path, json=prompt).get_json()
        assert (details["code"], details["details"]["max"], details["details"]["length"]) == ("MESSAGE_TOO_LONG", 20_000, 20_001)
    key = {"headers": {"Authorization": f"Bearer {_api_key(env, 1)}"}}
    assert _refusal(env, "/v1/chat/completions", {"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": long}]}, **key) == (
        400, "The last message has 20,001 characters. The limit is 20,000.")
    assert _refusal(env, "/v1/pii/redact", {"text": long}, **key) == (400, "The text has 20,001 characters. The limit is 20,000.")


@pytest.mark.parametrize(("attachments", "status", "text"), [
    ({"images": [{"url": "data:image/png;base64,AAAA"}] * 6}, 400, "Too many pictures. The limit is 5 per request."),
    ({"images": [{"url": "data:image/png;base64," + "A" * 2_200_000}]}, 413, "This picture is empty or larger than the limit of 1.5 MiB."),
    ({"pdfs": [{"base64": "AAAA"}] * 4}, 400, "Too many PDFs. The limit is 3 per request."),
    ({"csvs": [{"text": "a,b", "name": "x.csv"}] * 6}, 400, "Too many tables. The limit is 5 per request."),
    ({"csvs": [{"text": "a," * 100_001, "name": "x.csv"}]}, 413, "The tables have 200,002 characters. The limit is 200,000."),
])
def test_every_limit_on_attachments_is_named(env, attachments, status, text):
    key = {"headers": {"Authorization": f"Bearer {_api_key(env, 1)}"}}
    assert _refusal(env, "/v1/pii/redact", {"text": "hi", **attachments}, **key) == (status, text)


def test_a_body_that_is_too_large_is_told_the_limit(env):
    assert _refusal(env, "/api/v1/keys", {"name": "x" * 2**21}) == (413, "This request is too large. The limit is 1 MiB.")


@pytest.fixture
def owner(env, monkeypatch):
    """Requests to /api/v1/* as the owner of USER's account."""
    monkeypatch.setattr(app_module, "salt_wallet_address", lambda _address: USER)
    monkeypatch.setattr(app_module, "verify_wallet_auth_message", lambda **_kwargs: SimpleNamespace(ok=True, code="OK"))
    wallet = {"walletAddress": "0x" + "1" * 40, "message": "m", "signature": "0x1"}
    return lambda path, **body: env.client.post(path, json={**wallet, **body})


def test_the_owner_of_a_key_learns_the_limits_that_apply(owner):
    limits = lambda **options: {name: value for name, value in owner("/api/v1/keys", **options).get_json().items() if "limit" in name}  # noqa: E731
    assert limits() == {"rate_limit_rpm": 60, "rate_limit_tpm": 100_000, "daily_spend_limit_usd": None}
    assert limits(rate_limit_rpm=1_000, rateLimitTpm=5_000_000, dailySpendLimitUsd=0) == {
        "rate_limit_rpm": 300, "rate_limit_tpm": 1_000_000, "daily_spend_limit_usd": 0}
    assert limits(rate_limit_rpm="", daily_spend_limit_usd=None)["rate_limit_rpm"] == 60  # an empty field of a form
    for options in ({"rate_limit_rpm": 0}, {"rateLimitTpm": 500}):
        refused = owner("/api/v1/keys", **options)
        assert (refused.status_code, refused.get_json()["error"]) == (400, "rateLimitRpm must be at least 1 and rateLimitTpm at least 1,000")


def test_a_daily_cap_of_zero_spends_nothing(env, monkeypatch, owner):
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: pytest.fail("the cap is zero"))
    _api_key(env, 1)
    key = owner("/api/v1/keys", daily_spend_limit_usd=0).get_json()["api_key"]
    refused = _ask(env, key)
    assert (refused.status_code, refused.get_json()["error"]["code"]) == (429, "daily_spend_limit_exceeded")
    assert _balance(env) == 1_000_000


@pytest.mark.parametrize("amount", ["NaN", "0.5", "inf"])
def test_an_impossible_purchase_is_refused_with_the_range(owner, amount):
    refused = owner("/api/v1/billing/checkout", usdAmount=amount)
    assert (refused.status_code, refused.get_json()["error"]) == (400, "usdAmount must be between 1.00 and 1,000,000.00")


def test_streamed_answers_never_reach_a_disk_cache(env, monkeypatch):
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *_args, **_kwargs: iter([["Maria", "Keller"]]))
    _subscribe(env, "sub_1", tier="basic")
    prompt = {"message": {"id": str(uuid.uuid4()), "content": "hi", "role": "user", "createdAt": int(time.time() * 1000)},
              "modelId": "gpt-6.2-sol", "userId": USER, "chatId": str(uuid.uuid4()), "noSave": True}
    response = env.client.post("/prompt", json=prompt)
    assert "Maria" in response.get_data(as_text=True)
    assert response.headers["Cache-Control"] == "no-store, no-transform"


def test_mcp_learns_that_an_account_was_deleted(env):
    def asked() -> int | None:
        path, ts, nonce, digest = "/internal/mcp/account-status?refresh=live", str(int(time.time() * 1000)), uuid.uuid4().hex, hashlib.sha256(b"").hexdigest()
        signature = hmac.new(b"mcp", "\n".join(["GET", path, ts, nonce, digest, USER]).encode(), hashlib.sha256).hexdigest()
        return env.client.get(path, headers={"X-Pryv-Mcp-Ts": ts, "X-Pryv-Mcp-Nonce": nonce, "X-Pryv-Mcp-Body-Sha256": digest,
                                             "X-Pryv-Mcp-User-Id": USER, "X-Pryv-Mcp-Signature": signature}).get_json()["accountDeletedAt"]

    _subscribe(env, "sub_1")
    assert asked() is None
    before = int(time.time() * 1000)
    with env.app.app_context():
        pinata.delete_user_account(USER)
    assert before <= asked() <= int(time.time() * 1000)


def test_usage_waits_for_its_turn_longer_than_a_request_may(env, monkeypatch):
    _subscribe(env, "sub_1", tier="basic")
    monkeypatch.setattr(pinata, "STORAGE_LOCK_TIMEOUT_S", 0.2)
    with env.app.app_context():
        fd = os.open(pinata._storage_lock_path(USER), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)  # as other workers would hold it, one after the other
        threading.Timer(0.5, os.close, [fd]).start()
        app_module._finalize_user_spend_best_effort(USER, "gpt-6.2-sol", 0.25)
    assert _used(env) == 0.25


def test_mobile_checkout_returns_only_to_its_own_success_handler(env, monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from eth_account import Account
    from eth_account.messages import encode_defunct

    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("PUBLIC_API_BASE_URL", "https://api.example.com")
    monkeypatch.setenv("PRYV_ALLOWED_REDIRECT_ORIGINS", "https://www.example.com")
    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: {"pro": "price_pro"})
    wallet = Account.create()
    sent = []

    def checkout(_url, data):
        sent.append(data)
        return SimpleNamespace(status_code=200, json=lambda: {"id": "cs_test_1", "url": "https://checkout.example.com"})

    monkeypatch.setattr(env.stripe, "post", checkout)

    def buy(url):
        ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        message = f"Pryv TEE | action=stripe_create_checkout_session | nonce={uuid.uuid4()} | ts={ts}"
        signature = wallet.sign_message(encode_defunct(text=message)).signature.hex()
        return env.client.post("/api/mobile/subscribe-simple", json={
            "walletAddress": wallet.address.lower(), "authMessage": message, "message": message,
            "signature": "0x" + signature.removeprefix("0x"), "tier": "pro", "priceId": "price_pro",
            "successRedirect": url, "cancelRedirect": "pryvapp://chat?cancelled=true",
        })

    success = "https://api.example.com/mobile/success-close?session_id={CHECKOUT_SESSION_ID}&redirect=pryvapp%3A%2F%2Fclose"
    for invalid in (success.replace("api.", "other."), success + "&extra=1", success.replace("success-close", "other")):
        assert buy(invalid).get_json()["error"] == "Invalid successRedirect URL"
    response = buy(success)
    assert response.status_code == 200, response.get_json()
    assert len(sent) == 1
    assert sent[0]["success_url"] == success
    assert sent[0]["mode"] == "subscription"
    assert sent[0]["line_items[0][price]"] == "price_pro"

    user_id = sent[0]["metadata[user_id]"]
    monkeypatch.setattr(pinata, "get_plan_by_id", lambda price: {"tier": "pro"} if price == "price_pro" else None)
    session = {"id": "cs_test_1", "mode": "subscription", "metadata": {"user_id": user_id}, "subscription": "sub_1"}
    env.stripe.sessions["cs_test_1"] = session
    now = int(time.time())
    env.stripe.subscriptions["sub_1"] = {
        "id": "sub_1", "status": "active", "customer": "cus_1", "cancel_at_period_end": False,
        "current_period_start": now, "current_period_end": now + 86400, "items": {"data": [{"price": {"id": "price_pro"}}]},
    }
    assert env.client.get("/mobile/success-close?session_id=cs_test_1&redirect=pryvapp%3A%2F%2Fclose").status_code == 200
    assert _send(env, "checkout.session.completed", session).status_code == 200
    pinata._forget_cached_profile(user_id)
    with env.app.app_context():
        plan = pinata.check_user_has_active_subscription(user_id, allow_live_refresh=False)
    assert (plan["has_subscription"], plan["provider"], plan["tier"]) == (True, "stripe", "pro")
    assert buy(success).status_code == 409


# --- Plans sold through Payment Links, without a Stripe key

LINKS = {"basic": {"id": "plink_basic", "url": "https://pay.example.com/b/basic", "unit_amount": 1000},
         "pro": {"id": "plink_pro", "url": "https://pay.example.com/b/pro", "unit_amount": 2500}}
PORTAL = "https://pay.example.com/p/login/1"


@pytest.fixture
def keyless(env, monkeypatch):
    monkeypatch.setenv("STRIPE_PAYMENT_LINKS", json.dumps(LINKS))
    monkeypatch.setenv("STRIPE_PORTAL_LOGIN_URL", PORTAL)
    monkeypatch.setattr(pinata, "STRIPE_SECRET_KEY", None)
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    monkeypatch.setattr(app_module, "get_available_price_ids", lambda: {"basic": "basic", "pro": "pro"})
    for tier in ("basic", "pro"):
        monkeypatch.setitem(app_module.plans[tier], "plan_id", tier)
    env.stripe.down = True
    monkeypatch.setattr(env.stripe, "post", lambda *_args, **_kwargs: pytest.fail("Stripe was asked"))
    return env


def _bought(env, tier="pro", account=USER, subscription="sub_1", at=1_000, **session):
    session = {"id": "cs_1", "mode": "subscription", "payment_status": "paid", "payment_link": f"plink_{tier}", "customer": "cus_1",
               "client_reference_id": account, "subscription": subscription, "created": int(time.time()), "metadata": {}, **session}
    return _send(env, "checkout.session.completed", session, livemode=True, created=at)


def _changed(env, kind="updated", tier="pro", status="active", at=2_000, ends=None, **subscription):
    ends = ends or int(time.time()) + 30 * 86_400
    period = {"current_period_start": ends - 30 * 86_400, "current_period_end": ends}
    subscription = {"id": "sub_1", "status": status, "customer": "cus_1", "metadata": {},
                    "items": {"data": [{"price": {"id": tier}, **period}]}, **subscription}
    return _send(env, f"customer.subscription.{kind}", subscription, livemode=True, created=at)


def test_a_payment_link_names_the_account_and_no_key_is_needed(keyless):
    prices = keyless.client.get("/stripe/price-details").get_json()["prices"]
    assert {tier: (plan["unit_amount"], plan["currency"], plan["recurring"]["interval"]) for tier, plan in prices.items()} == {
        "basic": (1000, "usd", "month"), "pro": (2500, "usd", "month")}
    buy = lambda: keyless.client.post("/stripe/create-checkout-session", json={"userId": USER, "tier": "pro"})  # noqa: E731
    assert buy().get_json() == {"sessionId": None, "url": f"{LINKS['pro']['url']}?client_reference_id={USER}"}
    assert _bought(keyless).status_code == 200
    assert _plan(keyless) == ("stripe", "active", "pro")
    assert buy().get_json()["code"] == "ALREADY_SUBSCRIBED"
    portal = keyless.client.post("/stripe/create-portal-session", json={"userId": USER})
    assert (portal.status_code, portal.get_json()) == (200, {"url": PORTAL})


@pytest.mark.parametrize("session", [
    {"payment_link": "plink_of_another_product"}, {"payment_status": "unpaid"}, {"mode": "payment"},
    {"client_reference_id": None}, {"client_reference_id": "019b2f6c-visitor"},
])
def test_other_purchases_unlock_nothing(keyless, session):
    assert _bought(keyless, **session).status_code == 200
    assert _plan(keyless) == (None, None)


def test_only_live_events_count_without_a_key(keyless):
    session = {"mode": "subscription", "payment_status": "paid", "payment_link": "plink_pro", "client_reference_id": USER,
               "subscription": "sub_1", "created": 1_000}
    for mode in ({"livemode": False}, {}):
        assert _send(keyless, "checkout.session.completed", session, **mode).status_code == 400
    assert _plan(keyless) == (None, None)


def test_the_newest_event_counts_whatever_the_order_of_arrival(keyless):
    assert _changed(keyless, "created", status="incomplete", at=999).status_code == 200  # nobody knows this subscription yet
    _bought(keyless, "basic", at=1_000)
    _changed(keyless, tier="basic", status="incomplete", at=1_000)  # sent in the same second as the purchase
    assert _plan(keyless) == ("stripe", "active", "basic")
    _changed(keyless, tier="pro", at=3_000)  # switched in the portal
    _changed(keyless, tier="basic", at=2_000)
    assert _plan(keyless) == ("stripe", "active", "pro")
    _changed(keyless, status="past_due", at=5_000)
    _changed(keyless, status="active", at=4_000)
    assert _plan(keyless) == (None, "past_due")
    _changed(keyless, status="active", at=6_000)
    assert _plan(keyless) == ("stripe", "active", "pro")
    _changed(keyless, "deleted", status="canceled", at=7_000)
    assert _plan(keyless) == (None, None)
    _changed(keyless, status="active", at=6_500)
    assert _plan(keyless) == (None, None)


def test_a_purchase_that_could_not_be_stored_is_delivered_again_without_a_key(keyless):
    _fail_once(keyless, _is_upload(pinata.PNT_STRIPE_SUB_FILE_NAME))
    assert _bought(keyless).status_code == 500
    assert _bought(keyless).status_code == 200
    assert _plan(keyless) == ("stripe", "active", "pro")


def test_a_plan_that_nobody_renewed_ends(keyless):
    _bought(keyless)
    _changed(keyless, ends=int(time.time()) - 3 * 86_400)  # Stripe may still be repeating the renewal
    assert _plan(keyless) == ("stripe", "active", "pro")
    _changed(keyless, ends=int(time.time()) - 5 * 86_400, at=2_001)
    assert _plan(keyless) == (None, "past_due")


def test_a_month_ends_on_the_last_day_when_the_next_one_is_shorter():
    from datetime import datetime, timezone

    seconds = lambda *day: int(datetime(*day, 12, tzinfo=timezone.utc).timestamp())  # noqa: E731
    assert stripe_links._a_month_later(seconds(2027, 1, 31)) == seconds(2027, 2, 28)
    assert stripe_links._a_month_later(seconds(2026, 12, 29)) == seconds(2027, 1, 29)


@pytest.mark.parametrize("raw", [
    "", "[]", "{}", "not json", json.dumps({"team": LINKS["pro"]}), json.dumps({"pro": {**LINKS["pro"], "url": "http://pay.example.com/b/pro"}}),
    json.dumps({"pro": {**LINKS["pro"], "unit_amount": "2500"}}), json.dumps({"basic": LINKS["pro"], "pro": LINKS["pro"]}),
])
def test_unclear_payment_links_are_refused(raw):
    with pytest.raises(ValueError):
        stripe_links.parse_payment_links(raw)


def test_a_repeated_state_makes_older_events_stale(keyless):
    _bought(keyless, at=1_000)
    ends = int(time.time()) + 30 * 86_400
    _changed(keyless, at=2_000, ends=ends)
    _changed(keyless, at=5_000, ends=ends)  # nothing new, but newer
    _changed(keyless, status="past_due", at=4_000, ends=ends)
    assert _plan(keyless) == ("stripe", "active", "pro")
