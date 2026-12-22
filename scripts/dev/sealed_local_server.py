#!/usr/bin/env python3
"""Local pryv.sealed.v1 server for end-to-end client tests. Never runs in enclave mode.

Runs the TEE app (not in enclave mode) with the TEST attester and an ephemeral sealed key.
All storage (users, chats, prompt jobs, /v2 documents, account keys, storage epochs) goes to
the in-memory Pinata fake in tests/pinata_fake.py; Stripe calls fail locally and every wallet
sees an active pro subscription. --stub-providers answers prompts with a local echo stub;
without it, providers use the API keys in the environment. Verified-only mode
(PRYV_REQUIRE_VERIFIED_INFERENCE=true) keeps refusing plaintext inference here too.

On start it prints one JSON object with the URLs, the test root (base64 DER), the policy signer
keys, a signed test policy (also served at /.well-known/pryv-sealed-policy.json) and the wallet
authentication rules.

    .venv/bin/python scripts/dev/sealed_local_server.py --stub-providers [--host 0.0.0.0]
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import importlib.util
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TEST_EPOCH = "7e570000000000000000000000000000"
WALLET_AUTH = {
    "message": "Pryv TEE | action=<action> | nonce=<unique id> | ts=<UTC ISO-8601>",
    "bodyBound": "chat_write, chat_history_write, chat_mode_activate, chat_branch, chat_history_pin,"
                 " chat_history_unpin, account_keys_write, chat_delete_v2, chats_delete_v2 and every"
                 " storage_epoch_* action append ' | body=<sha256 hex of the exact request body bytes>'"
                 " and send exactly those bytes, with the auth in headers",
    "limits": "message at most 1 KiB; nonce a UUID or up to 64 of [A-Za-z0-9-]; per wallet at most"
              " 240 signed requests a minute and 1200 per 11 minutes (429 RATE_LIMITED with Retry-After"
              " and retryAfter seconds)",
    "example": "Pryv TEE | action=prompt | nonce=6f1c0c1e-5d3a-4b8e-9a52-2f7e1f0d4c11"
               " | ts=2026-12-21T10:00:00.000Z",
    "signature": "EIP-191 personal_sign of the exact message with the wallet's secp256k1 key: "
                 "0x + 65-byte r || s || v hex, v = 27 or 28",
    "headers": ["x-wallet-address (0x address of that key)", "x-pryv-tee-auth-message",
                "x-pryv-tee-auth-signature (or x-auth-sig)"],
    "rules": "ts within 5 minutes of the server clock; each nonce once; a new message per request",
    "userId": "the 0x address (the TEE salts it) or the userHash from GET /user-hash",
    "userHash": "GET /user-hash?walletAddress=&message=&signature= with action=user_hash",
    "actions": {
        "POST /pii/preview": "pii_preview",
        "POST /prompt, POST /prompt/cancel, GET /prompt/jobs/*, GET /prompt/requests/*": "prompt",
        "GET /v2/chat": "chat_read",
        "PUT /v2/chat": "chat_write",
        "GET /v2/chat-history": "chat_history_read",
        "PUT /v2/chat-history": "chat_history_write",
        "POST /v2/chat-mode/activate": "chat_mode_activate",
        "GET /v2/chat-export": "chat_export",
        "GET /v2/account-keys": "account_keys_read",
        "PUT /v2/account-keys": "account_keys_write",
        "POST /v2/storage-epoch transition=commit": "storage_epoch_commit",
        "POST /v2/storage-epoch transition=reopen": "storage_epoch_reopen",
        "POST /v2/storage-epoch transition=rollback": "storage_epoch_rollback",
        "POST /v2/storage-epoch transition=retire": "storage_epoch_retire",
        "DELETE /v2/chat {userId, chatId}": "chat_delete_v2",
        "DELETE /v2/chats {userId}": "chats_delete_v2",
    },
}


class _OfflineHTTP:
    """Answers every billing HTTP call locally with 503."""

    headers: dict = {}

    def _respond(self, method, url, **_kwargs):
        import httpx

        request = httpx.Request(method, str(url))
        return httpx.Response(503, request=request, json={"error": "offline"})

    def get(self, url, **kwargs):
        return self._respond("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._respond("POST", url, **kwargs)

    def put(self, url, **kwargs):
        return self._respond("PUT", url, **kwargs)

    def delete(self, url, **kwargs):
        return self._respond("DELETE", url, **kwargs)


def _fake_pinata():
    path = REPO_ROOT / "tests" / "pinata_fake.py"
    spec = importlib.util.spec_from_file_location("pinata_fake", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FakePinata()


def _paid_subscription(*_args, **_kwargs) -> dict:
    return {"has_subscription": True, "status": "active", "tier": "pro", "ui_state": "paid",
            "provider": "local"}


def install_local_services(app_module, pinata, ai_functions, *, stub_providers: bool,
                           patch=setattr) -> None:
    """Point storage at the in-memory Pinata fake and stub billing (and providers if asked)."""
    patch(pinata, "pinata_httpx", _fake_pinata())
    for name in ("stripe_httpx", "stripe_sandbox_httpx"):
        patch(pinata, name, _OfflineHTTP())
    patch(app_module, "check_user_has_active_subscription", _paid_subscription)
    if not stub_providers:
        return

    def last_text(content) -> str:
        if isinstance(content, list):
            content = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
        return " ".join(str(content).split())[:500]

    def stream_ai_response(clean_prompt, model_id, *_args, **_kwargs):
        ai_functions.assert_inference_allowed()  # the real provider-layer guard
        for word in f"Local stub reply ({model_id}): {last_text(clean_prompt)}".split(" "):
            yield [word]

    def get_ai_response(model_id, messages, *_args, **_kwargs):
        ai_functions.assert_inference_allowed()
        return "Local stub"

    patch(app_module, "stream_ai_response", stream_ai_response)
    patch(app_module, "get_ai_response", get_ai_response)
    patch(ai_functions, "get_ai_response", get_ai_response)  # titles and summaries


def _interrupt(_signum, _frame):
    raise KeyboardInterrupt  # the server stops as on Ctrl-C, so atexit cleanup runs


def _urls(host: str, port: int) -> list[str]:
    if host != "0.0.0.0":  # nosec B104 - only reported, the bind address is the caller's choice
        return [f"http://{host}:{port}"]
    addresses = []
    with contextlib.suppress(OSError):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))  # picks the LAN interface; UDP connect sends nothing
            addresses.append(probe.getsockname()[0])
        finally:
            probe.close()
    return [f"http://{address}:{port}" for address in addresses + ["127.0.0.1"]]


def _serve(args, run_dir: Path) -> None:
    state_dir = args.state_dir or run_dir
    for name, value in {
        "NITRO_ENCLAVE_MODE": "0",
        "PRYV_ENV": "development",
        "SKIP_TESSERACT_CHECK": "1",
        "SKIP_FFMPEG_CHECK": "1",
        "HF_HUB_OFFLINE": "1",
        "WALLET_HASH_SALT": "local-sealed-dev-salt",
        "PII_APPROVAL_HMAC_SECRET": "local-sealed-dev-secret",
        "API_KEY_INDEX_PEPPER": "local-sealed-dev-pepper",
        "PII_DRAFT_DB_PATH": str(run_dir / "pii-drafts.sqlite3"),
        "PLAN_MAX_USD_SPENT_PRO": "100",
    }.items():
        os.environ.setdefault(name, value)
    # Storage only ever reaches the in-memory fake, whatever this shell exports.
    os.environ.update({"PNT_JWT": "local-fake-pinata", "PNT_GATEWAY_HOST": "gateway.fake",
                       "PRYV_STORAGE_LOCK_DIR": str(run_dir / "locks")})

    import ai_functions
    import app as app_module
    import pinata
    import sealed_inference
    from flask import jsonify
    from scripts.dev.sealed_test_attester import TEST_PCRS, TestAttester
    from scripts.nitro import sign_sealed_policy as policy_tool
    from werkzeug.serving import run_simple

    install_local_services(app_module, pinata, ai_functions, stub_providers=args.stub_providers)

    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    attester_file = state_dir / "sealed-test-attester.json"
    if attester_file.exists():
        attester = TestAttester(json.loads(attester_file.read_text(encoding="utf-8")))
    else:
        attester = TestAttester()
        fd = os.open(attester_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(attester.state(), stream)
    signers = policy_tool.LocalSigners.load_or_create(state_dir)
    now_ms = int(time.time() * 1000)
    expires_at = now_ms + policy_tool.MAX_POLICY_DAYS * policy_tool.DAY_MS
    release = {"epoch": TEST_EPOCH, "notAfter": expires_at}
    release.update({f"pcr{index}": TEST_PCRS[index].hex() for index in (0, 1, 2, 8)})
    # Unix seconds keep sequences rising across restarts, so a client never sees one reused.
    policy = policy_tool.build_policy(
        [release], sequence=now_ms // 1000, issued_at_ms=now_ms, expires_at_ms=expires_at
    )
    envelope = policy_tool.sign_envelope(policy, signers)

    app = app_module.create_app()
    sealed_inference.enable_local(
        app, attester=attester, state_dir=run_dir / "sealed", epoch=TEST_EPOCH
    )

    @app.get("/.well-known/pryv-sealed-policy.json")
    def sealed_test_policy():
        return jsonify(envelope), 200, {"Cache-Control": "no-store"}

    urls = _urls(args.host, args.port)
    print(json.dumps({
        "warning": "TEST attestation root and TEST policy signers. Never use them in production.",
        "url": urls[0],
        "urls": urls,
        "testRoot": attester.state()["root"],
        "signers": signers.public(),
        "policy": envelope,
        "epoch": TEST_EPOCH,
        "requiresVerifiedInference": ai_functions.requires_verified_inference(),
        "stubProviders": args.stub_providers,
        "storage": "in-memory Pinata fake, lost on exit; every wallet has an active pro plan",
        "endpoints": {
            "capabilities": "GET /.well-known/pryv-capabilities",
            "sealedKey": "POST /.well-known/pryv-sealed-key",
            "sealed": "POST /v3/sealed",
            "policy": "GET /.well-known/pryv-sealed-policy.json",
        },
        "walletAuth": WALLET_AUTH,
    }, indent=2), flush=True)
    run_simple(args.host, args.port, app, threaded=True, use_reloader=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1; 0.0.0.0 for a phone on the LAN)")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--state-dir", type=Path,
                        help="keep the test root and policy signer keys across restarts")
    parser.add_argument("--stub-providers", action="store_true",
                        help="answer prompts with a local echo stub")
    args = parser.parse_args(argv)
    if (os.environ.get("NITRO_ENCLAVE_MODE", "0") != "0"
            or os.environ.get("PRYV_ENV", "").strip().lower() == "production"):
        print("refusing to start: local development only, never in enclave or production mode",
              file=sys.stderr)
        return 2

    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _interrupt)
    # Test keys, the sealed key, the replay and PII draft databases and the locks of this run.
    # Removed on exit, Ctrl-C, SIGTERM and SIGHUP; an explicit --state-dir is never removed.
    run_dir = Path(tempfile.mkdtemp(prefix="pryv-sealed-dev-"))
    atexit.register(shutil.rmtree, run_dir, True)
    try:
        _serve(args, run_dir)
    except KeyboardInterrupt:  # Ctrl-C, SIGTERM or SIGHUP, also before the server loop started
        pass
    # Clean up now and skip interpreter shutdown, which can crash (and so skip the atexit cleanup)
    # while the PII redaction warm-up thread is still in spaCy's native code.
    shutil.rmtree(run_dir, True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
