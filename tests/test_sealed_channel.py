"""pryv.sealed.v1 enclave side: vectors, the /v3/sealed middleware, attestation and enforcement."""

from __future__ import annotations

import base64
import contextvars
import ctypes
import gc
import hashlib
import io
import json
import logging
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from flask import Flask, request

import ai_functions
import app as app_module
import sealed_channel as sc
import sealed_inference
from scripts.dev.sealed_test_attester import TEST_PCRS, TEST_ROOT_NAME, TestAttester, cbor

REPO = Path(__file__).resolve().parents[1]
EPOCH = "0123456789abcdef0123456789abcdef"
WALLET = "0x1111111111111111111111111111111111111111"
HOUR_MS = 60 * 60 * 1000


# Spec-conformant client helpers (the TypeScript clients implement the same checks).


def cbor_decode(data: bytes):
    def item(offset):
        initial = data[offset]
        major, info = initial >> 5, initial & 31
        offset += 1
        if info < 24:
            arg = info
        elif info in (24, 25, 26, 27):
            size = 1 << (info - 24)
            arg = int.from_bytes(data[offset:offset + size], "big")
            assert len(data[offset:offset + size]) == size
            assert arg >= (24 if size == 1 else 1 << (4 * size)), "non-shortest integer"
            offset += size
        else:
            raise ValueError("indefinite or reserved CBOR")
        if major == 0:
            return arg, offset
        if major == 1:
            return -1 - arg, offset
        if major in (2, 3):
            chunk = data[offset:offset + arg]
            assert len(chunk) == arg
            return (bytes(chunk) if major == 2 else chunk.decode("utf-8")), offset + arg
        if major == 4:
            values = []
            for _ in range(arg):
                value, offset = item(offset)
                values.append(value)
            return values, offset
        if major == 5:
            mapping = {}
            for _ in range(arg):
                key, offset = item(offset)
                value, offset = item(offset)
                assert key not in mapping, "duplicate map key"
                mapping[key] = value
            return mapping, offset
        if major == 6:
            value, offset = item(offset)
            return ("tag", arg, value), offset
        raise ValueError("unsupported CBOR")

    value, end = item(0)
    assert end == len(data), "trailing bytes"
    return value


def verify_test_document(document: bytes) -> dict:
    tagged = cbor_decode(document)
    assert tagged[0] == "tag" and tagged[1] == 18
    protected, unprotected, payload_bytes, signature = tagged[2]
    assert cbor_decode(protected) == {1: -35} and unprotected == {} and len(signature) == 96
    payload = cbor_decode(payload_bytes)
    assert list(payload) == [
        "module_id", "digest", "timestamp", "pcrs", "certificate", "cabundle", "public_key", "user_data", "nonce",
    ]
    root, intermediate = (x509.load_der_x509_certificate(der) for der in payload["cabundle"])
    leaf = x509.load_der_x509_certificate(payload["certificate"])
    root.verify_directly_issued_by(root)
    intermediate.verify_directly_issued_by(root)
    leaf.verify_directly_issued_by(intermediate)
    assert root.subject.rfc4514_string() == "CN=" + TEST_ROOT_NAME and "TEST" in TEST_ROOT_NAME
    sig = encode_dss_signature(int.from_bytes(signature[:48], "big"), int.from_bytes(signature[48:], "big"))
    leaf.public_key().verify(sig, cbor(["Signature1", protected, b"", payload_bytes]), ec.ECDSA(hashes.SHA384()))
    return payload


def open_response(context: sc.HpkeContext, enc: bytes, stream: bytes) -> list[bytes]:
    if len(stream) < sc.RESPONSE_NONCE_LEN:
        raise ValueError("missing response nonce")
    prk = sc.hkdf_extract(enc + stream[:32], context.export(sc.RESPONSE_EXPORT_CONTEXT, 32))
    aead = ChaCha20Poly1305(sc.hkdf_expand(prk, b"key", 32))
    base_nonce = sc.hkdf_expand(prk, b"nonce", 12)
    frames, offset, final = [], 32, False
    while offset < len(stream):
        if final:
            raise ValueError("bytes after the final frame")
        if len(stream) - offset < 5:
            raise ValueError("truncated frame header")
        flag, length = stream[offset], int.from_bytes(stream[offset + 1:offset + 5], "big")
        if flag not in (0, 1) or not 16 <= length <= 65552:
            raise ValueError("invalid frame header")
        if flag == 1 and not frames:
            raise ValueError("final head")
        ciphertext = stream[offset + 5:offset + 5 + length]
        if len(ciphertext) != length:
            raise ValueError("truncated frame")
        nonce = bytes(a ^ b for a, b in zip(base_nonce, len(frames).to_bytes(12, "big")))
        pt = aead.decrypt(nonce, ciphertext, bytes([flag]))
        size = int.from_bytes(pt[:4], "big")
        if len(pt) % 1024 or not 4 <= len(pt) <= 65536 or size > len(pt) - 4 or any(pt[4 + size:]):
            raise ValueError("invalid frame padding")
        frames.append(pt[4:4 + size])
        offset += 5 + length
        final = flag == 1
    if not final:
        raise ValueError("end of stream before the final frame")
    return frames


def inner_request(method, path, *, body=b"", headers=(), query="", rid=None, ts=None) -> dict:
    headers = [list(pair) for pair in headers]
    if (method, path) == ("POST", "/prompt") and "x-request-id" not in {name for name, _ in headers}:
        headers.append(["x-request-id", "req-" + os.urandom(8).hex()])  # clients always send one
    return {
        "v": 1,
        "rid": rid or os.urandom(16).hex(),
        "ts": int(time.time() * 1000) if ts is None else ts,
        "method": method,
        "path": path,
        "query": query,
        "headers": headers,
        "body": base64.b64encode(body).decode("ascii"),
    }


def post_sealed(client, body: bytes, **kwargs):
    return client.post("/v3/sealed", data=body, content_type=sealed_inference.REQUEST_CONTENT_TYPE, **kwargs)


def sealed_call(client, kc: bytes, inner: dict | bytes):
    raw = inner if isinstance(inner, bytes) else json.dumps(inner).encode("utf-8")
    body, enc, context = sc.seal_request(kc, raw)
    response = post_sealed(client, body)
    assert response.status_code == 200, response.data
    assert response.mimetype == sealed_inference.RESPONSE_CONTENT_TYPE
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Accel-Buffering"] == "no"
    frames = open_response(context, enc, response.get_data())
    head = json.loads(frames[0])
    assert set(head) == {"v", "status", "headers"} and head["v"] == 1
    return head, b"".join(frames[1:]), frames


def json_call(client, kc, method, path, payload=None, *, headers=(), **kwargs):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    headers = ((("content-type", "application/json"),) if payload is not None else ()) + tuple(headers)
    return sealed_call(client, kc, inner_request(method, path, body=body, headers=headers, **kwargs))


def attest(client, nonce=None):
    nonce = os.urandom(32) if nonce is None else nonce
    response = client.post(
        "/.well-known/pryv-sealed-key", data=nonce, content_type="application/octet-stream"
    )
    assert response.status_code == 200, response.status_code
    body = response.get_json()
    return base64.b64decode(body["keyConfig"]), base64.b64decode(body["attestation"]), nonce, response


def current_key_config(flask_app) -> bytes:
    return flask_app.extensions[sealed_inference.EXTENSION].keys.current(int(time.time() * 1000)).key_config


# Fixtures following tests/test_pii_preview.py and tests/test_prompt_job_recovery_contract.py.


class _AllowAll:
    def check_rate_limit(self, **_kwargs):
        return True, {}


class _Immediate:
    def submit(self, fn, *args, **kwargs):
        result = fn(*args, **kwargs)
        return SimpleNamespace(result=lambda timeout=None: result)


def _fake_anonymize_prompt(prompt, entities=None):
    text = str(prompt).replace("ada@example.com", "<EMAIL_ADDRESS_1>")
    return {
        "clean_prompt": text,
        "pii_parameters": {"<EMAIL_ADDRESS_1>": "ada@example.com"} if text != str(prompt) else {},
    }


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name, value in {
        "PNT_GATEWAY_HOST": "http://pinata.local",
        "PNT_JWT": "pinata-jwt",
        "OPENAI_API_KEY": "openai-test",
        "XAI_API_KEY": "xai-test",
        "CLAUDE_API_KEY": "claude-test",
        "GOOGLE_API_KEY": "google-test",
        "PLAN_MAX_USD_SPENT_FREE": "1",
        "PLAN_MAX_USD_SPENT_BASIC": "10",
        "PLAN_MAX_USD_SPENT_PRO": "100",
        "WALLET_HASH_SALT": "wallet-salt",
        "PII_APPROVAL_HMAC_SECRET": "pii-secret",
        "PII_DRAFT_DB_PATH": str(tmp_path / "pii-drafts.sqlite3"),
        "API_KEY_INDEX_PEPPER": "pepper",
        "PII_IMAGE_REDACTION": "0",
        "NITRO_ENCLAVE_MODE": "0",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PRYV_REQUIRE_VERIFIED_INFERENCE", raising=False)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "anonymize_prompt", _fake_anonymize_prompt)
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _AllowAll())
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None))
    monkeypatch.setattr(app_module, "is_user_encrypted_chat_v2_enabled", lambda user_id: False)  # no storage here
    app_module._pii_draft_reset_store_for_testing()
    auth_calls = []

    def fake_auth(expected_user_id, expected_action=None, parsed_body=None):
        auth_calls.append({
            "wallet": request.headers.get("x-wallet-address"),
            "signature": request.headers.get("x-pryv-tee-auth-signature"),
            "sealed": request.environ.get(sealed_inference.SEALED_ENVIRON_KEY),
        })
        return expected_user_id, None

    monkeypatch.setattr(app_module, "_require_user_auth", fake_auth)
    return SimpleNamespace(tmp_path=tmp_path, auth_calls=auth_calls)


@pytest.fixture
def plain_app(env):
    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture
def sealed_app(plain_app, env):
    sealed_inference.enable_local(plain_app, attester=TestAttester(), state_dir=env.tmp_path / "sealed", epoch=EPOCH)
    return plain_app


@pytest.fixture
def client(sealed_app):
    return sealed_app.test_client()


def _preview_payload() -> dict:
    return {
        "userId": WALLET,
        "chatId": "chat_sealed_12345",
        "modelId": "gpt-6.2-sol",
        "message": {
            "id": "message_sealed_12345",
            "content": "Please email ada@example.com about the CSV.",
            "role": "user",
            "createdAt": 1760000000000,
        },
        "piiEntities": ["EMAIL_ADDRESS"],
    }


WALLET_HEADERS = (
    ("x-wallet-address", WALLET),
    ("x-pryv-tee-auth-message", "Pryv TEE | action=pii_preview | nonce=n-1 | ts=2026-12-20T00:00:00Z"),
    ("x-pryv-tee-auth-signature", "0x" + "ab" * 65),
)


@pytest.fixture
def prompt_env(monkeypatch):
    """Mocked storage and an OpenAI-compatible fake provider; jobs run on a real worker thread."""
    jobs, chat = {}, {"messages": []}
    calls = []

    class FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter([SimpleNamespace(type="response.output_text.delta", delta="sealed answer")])

        def until_done(self):
            return None

        def get_final_response(self):
            return SimpleNamespace(id="resp_sealed", status="completed", usage=None, output=[])

    class FakeResponses:
        def stream(self, **kwargs):
            calls.append(kwargs)
            return FakeStream()

    def save_prompt_job(job, *, job_id, user_id, chat_id, request_id=None, old_file_id=None):
        jobs[job_id] = json.loads(json.dumps(job))
        return "job-file"

    executor = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (
        {"tier": "basic", "period_begin_time": app_module.now(), "usd_spent_in_period": 0.0}, "user-file"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: (chat, "chat-file"))
    monkeypatch.setattr(app_module, "save_chat", lambda c, user_id, chat_id, old_chat_file_id=None: "chat-file")
    monkeypatch.setattr(app_module, "is_encrypted_chat_only",  # no storage epoch here: the user record decides
                        lambda user_id, user: bool(user.get("encrypted_chat_v2_enabled")))
    monkeypatch.setattr(app_module, "check_user_has_active_subscription",
                        lambda user_id: {"has_subscription": True, "ui_state": "paid"})
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda text, kind, model_id: 0.0)
    monkeypatch.setattr(app_module, "save_prompt_job", save_prompt_job)
    monkeypatch.setattr(app_module, "get_prompt_job", lambda job_id: (jobs.get(job_id), "job-file"))
    monkeypatch.setattr(app_module, "get_prompt_job_by_request_id", lambda request_id: next(
        ((job, "job-file") for job in jobs.values() if job.get("requestId") == request_id), (None, None)))
    monkeypatch.setattr(app_module, "_persist_assistant_turn_sync_best_effort", lambda **kwargs: (True, None))
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", lambda: None)
    monkeypatch.setattr(app_module, "PROMPT_FETCH_EXECUTOR", _Immediate())
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", executor)
    monkeypatch.setattr(app_module, "PROMPT_POST_EXECUTOR", _Immediate())
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(ai_functions, "create_secure_openai_client",
                        lambda **kwargs: SimpleNamespace(responses=FakeResponses()))
    yield SimpleNamespace(calls=calls, jobs=jobs)
    executor.shutdown(wait=True)


def _prompt_payload() -> dict:
    return {
        "userId": "user-sealed-1234567890",
        "chatId": "chat-sealed-1234567890",
        "modelId": "gpt-6.2-sol",
        "message": {"id": "msg-sealed-1234567890", "content": "hello sealed", "role": "user",
                    "createdAt": app_module.now()},
    }


# Official vectors.


def test_xwing_matches_official_draft_vectors():
    data = json.loads((REPO / "test_data/xwing_draft11_vectors.json").read_text())
    assert "draft-connolly-cfrg-xwing-kem-11" in data["source"]["draft"]
    for vector in data["vectors"]:
        key = sc.XWingKey(bytes.fromhex(vector["seed"]))
        assert key.public_key.hex() == vector["pk"]
        assert key.decapsulate(bytes.fromhex(vector["ct"])).hex() == vector["ss"]
    for size in (0, 31, 33):
        with pytest.raises(ValueError):
            sc.XWingKey(b"\x00" * size)
    with pytest.raises(sc.SealedError):
        key.decapsulate(bytes.fromhex(data["vectors"][0]["ct"])[:-1])


def test_hpke_key_schedule_seal_open_export_match_rfc9180_a21():
    data = json.loads((REPO / "test_data/hpke_rfc9180_a21_vectors.json").read_text())
    setup = {k: bytes.fromhex(v) if isinstance(v, str) else v for k, v in data["setup"].items()}
    kem_suite = b"KEM" + (0x0020).to_bytes(2, "big")

    def derive(ikm):  # RFC 9180 7.1.3 DeriveKeyPair for X25519
        prk = sc.labeled_extract(kem_suite, b"", b"dkp_prk", ikm)
        sk = sc.labeled_expand(kem_suite, prk, b"sk", b"", 32)
        return sk, X25519PrivateKey.from_private_bytes(sk)

    sk_e, key_e = derive(setup["ikmE"])
    sk_r, key_r = derive(setup["ikmR"])
    assert (sk_e, sk_r) == (setup["skEm"], setup["skRm"])
    assert key_e.public_key().public_bytes_raw() == setup["pkEm"] == setup["enc"]
    assert key_r.public_key().public_bytes_raw() == setup["pkRm"]

    def extract_and_expand(dh):
        prk = sc.labeled_extract(kem_suite, b"", b"eae_prk", dh)
        return sc.labeled_expand(kem_suite, prk, b"shared_secret", setup["enc"] + setup["pkRm"], 32)

    shared_e = extract_and_expand(key_e.exchange(X25519PublicKey.from_public_bytes(setup["pkRm"])))
    shared_r = extract_and_expand(key_r.exchange(X25519PublicKey.from_public_bytes(setup["enc"])))
    assert shared_e == shared_r == setup["shared_secret"]

    suite_id = sc.hpke_suite_id(0x0020)
    assert sc.key_schedule(suite_id, setup["shared_secret"], setup["info"]) == (
        setup["key"], setup["base_nonce"], setup["exporter_secret"])
    sender = sc.HpkeContext(suite_id, shared_e, setup["info"])
    receiver = sc.HpkeContext(suite_id, shared_r, setup["info"])
    vectors = {item["sequence_number"]: item for item in data["encryptions"]}
    for sequence in range(max(vectors) + 1):
        item = vectors.get(sequence)
        pt, aad = (bytes.fromhex(item["pt"]), bytes.fromhex(item["aad"])) if item else (b"filler", b"")
        ct = sender.seal(aad, pt)
        assert receiver.open(aad, ct) == pt
        if item:
            assert ct.hex() == item["ct"]
    with pytest.raises(sc.SealedError):
        receiver.open(b"", sender.seal(b"aad", b"x"))
    for item in data["exports"]:
        assert sender.export(bytes.fromhex(item["exporter_context"]), item["L"]).hex() == item["exported_value"]


SHARED_VECTORS = REPO / "test_data/sealed_v1_vectors.json"


@pytest.mark.skipif(not SHARED_VECTORS.exists(), reason=(
    "test_data/sealed_v1_vectors.json is absent; copy pryv-chat-ui tests/local/sealed-v1-vectors.json "
    "here unchanged to run the cross-implementation checks"))
def test_shared_typescript_vectors():
    data = json.loads(SHARED_VECTORS.read_text())
    assert data["version"] == 1 and data["xwing"] and data["sealed"]
    for vector in data["xwing"]:
        key = sc.XWingKey(bytes.fromhex(vector["seed"]))
        assert key.public_key.hex() == vector["pk"]
        assert key.decapsulate(bytes.fromhex(vector["ct"])).hex() == vector["ss"]
    for vector in data["sealed"]:
        key = sc.XWingKey(bytes.fromhex(vector["seed"]))
        kc = sc.encode_key_config(key.public_key, vector["notBeforeMs"], vector["notAfterMs"])
        assert kc.hex() == vector["keyConfig"]
        assert sc.key_id(kc).hex() == vector["keyId"]
        kid, hdr, enc, ciphertext = sc.parse_request(bytes.fromhex(vector["sealedRequest"]))
        assert kid.hex() == vector["keyId"]
        assert key.decapsulate(enc).hex() == vector["sharedSecret"]
        plaintext, context = sc.open_request(key, hdr, enc, ciphertext)
        # pt = u32 len || inner request || zeros, to the smallest multiple of 4096.
        inner = bytes.fromhex(vector["innerRequest"])
        size = -(-(4 + len(inner)) // sc.REQUEST_BLOCK) * sc.REQUEST_BLOCK
        assert plaintext == len(inner).to_bytes(4, "big") + inner + bytes(size - 4 - len(inner))
        assert bytes(sc.unpad(plaintext, sc.REQUEST_BLOCK)) == inner
        assert context.export(sc.RESPONSE_EXPORT_CONTEXT, 32).hex() == vector["exportedSecret"]
        # Each pt_i = u32 len || data || zeros, to the smallest multiple of 1024, at most 65536.
        data = []
        for pt in (bytes.fromhex(frame) for frame in vector["responseFrames"]):
            length = int.from_bytes(pt[:4], "big")
            assert len(pt) == -(-(4 + length) // sc.FRAME_BLOCK) * sc.FRAME_BLOCK <= 65536
            assert pt == pt[:4 + length] + bytes(len(pt) - 4 - length)
            assert sc.pad(pt[4:4 + length], sc.FRAME_BLOCK) == pt
            data.append(pt[4:4 + length])
        sealer = sc.ResponseSealer(context, enc, bytes.fromhex(vector["responseNonce"]))
        stream = sealer.prefix + b"".join(
            sealer.frame(frame, final=index == len(data) - 1) for index, frame in enumerate(data))
        assert stream.hex() == vector["sealedResponse"]
        assert open_response(context, enc, stream) == data


# Attestation endpoint.


def test_sealed_key_attestation_binds_nonce_key_config_and_epoch(client):
    kc, document, nonce, response = attest(client)
    assert response.headers["Cache-Control"] == "no-store" and response.mimetype == "application/json"
    assert set(response.get_json()) == {"v", "keyConfig", "attestation"} and response.get_json()["v"] == 1
    public_key, not_before, not_after = sc.parse_key_config(kc)
    assert len(kc) == 1242 and kc[4:10] == bytes.fromhex("647a00010003")
    assert not_after - not_before == sealed_inference.KEY_LIFETIME_MS <= 24 * HOUR_MS
    assert not_before <= int(time.time() * 1000) < not_after
    payload = verify_test_document(document)
    assert payload["nonce"] == nonce
    assert payload["public_key"] == hashlib.sha256(kc).digest()
    assert payload["user_data"] == b"pryv.sealed.v1:" + EPOCH.encode() and len(payload["user_data"]) == 47
    assert payload["digest"] == "SHA384" and payload["module_id"]
    assert abs(payload["timestamp"] - int(time.time() * 1000)) < 60_000
    assert {index: payload["pcrs"][index] for index in TEST_PCRS} == TEST_PCRS
    assert TEST_ROOT_NAME in x509.load_der_x509_certificate(payload["cabundle"][0]).subject.rfc4514_string()
    # The key stays the same between attestations until rotation.
    assert attest(client)[0] == kc


def test_sealed_key_endpoint_input_errors_and_failures(sealed_app):
    client = sealed_app.test_client()
    for data, content_type in ((b"x" * 31, "application/octet-stream"), (b"x" * 33, "application/octet-stream"),
                               (b"x" * 32, "application/json")):
        response = client.post("/.well-known/pryv-sealed-key", data=data, content_type=content_type)
        assert response.status_code == 400 and not response.data
    runtime = sealed_app.extensions[sealed_inference.EXTENSION]

    class Broken:
        def attest(self, **_kwargs):
            raise OSError("sensitive NSM diagnostic")

    sealed_app.extensions[sealed_inference.EXTENSION] = sealed_inference.SealedRuntime(
        runtime.keys, runtime.replay, Broken(), runtime.epoch)
    failure = client.post("/.well-known/pryv-sealed-key", data=b"n" * 32, content_type="application/octet-stream")
    assert failure.status_code == 503 and not failure.data and failure.headers["Cache-Control"] == "no-store"



def test_attestation_is_bounded_by_nsm_concurrency_not_a_global_rate_limit(env, monkeypatch, sealed_app):
    class Deny:  # the per-process public limiter is never consulted for attestation
        def check_rate_limit(self, **kwargs):
            raise AssertionError("global attestation rate limit")

    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: Deny())
    flask_app = app_module.create_app()
    sealed_inference.enable_local(flask_app, attester=TestAttester(), state_dir=env.tmp_path / "sealed", epoch=EPOCH)
    client = flask_app.test_client()
    for _ in range(sealed_inference.ATTESTATION_CONCURRENCY * 3):
        assert attest(client)[3].status_code == 200
    # Concurrent NSM calls wait for a slot; a request that waits too long gets an empty 503.
    runtime = flask_app.extensions[sealed_inference.EXTENSION]
    entered, release = threading.Event(), threading.Event()

    class Slow:
        def attest(self, **kwargs):
            entered.set()
            release.wait(10)
            return TestAttester().attest(**kwargs)

    flask_app.extensions[sealed_inference.EXTENSION] = sealed_inference.SealedRuntime(
        runtime.keys, runtime.replay, Slow(), runtime.epoch)
    monkeypatch.setattr(sealed_inference, "_ATTESTATION_SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(sealed_inference, "ATTESTATION_WAIT_S", 0.2)
    post = lambda: client.post("/.well-known/pryv-sealed-key", data=os.urandom(32),  # noqa: E731
                               content_type="application/octet-stream")
    with ThreadPoolExecutor(1) as pool:
        holder = pool.submit(post)
        assert entered.wait(5)
        busy = flask_app.test_client().post("/.well-known/pryv-sealed-key", data=os.urandom(32),
                                            content_type="application/octet-stream")
        assert busy.status_code == 503 and not busy.data and busy.headers["Cache-Control"] == "no-store"
        release.set()
        assert holder.result(10).status_code == 200
    assert post().status_code == 200  # the slot was released


def test_channel_is_off_unless_code_injects_an_attester(plain_app, env, monkeypatch):
    client = plain_app.test_client()
    assert client.get("/.well-known/pryv-capabilities").get_json()["clientVerifiedInference"] is False
    assert client.post("/.well-known/pryv-sealed-key", data=b"n" * 32,
                       content_type="application/octet-stream").status_code == 404
    response = post_sealed(client, b"\x00" * 2000)
    assert response.status_code == 404 and response.get_json() == {"code": "SEALED_UNAVAILABLE"}
    # Enclave mode without libnsm stays off, and the test attester refuses to exist there.
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("PRYV_RELEASE_SECURITY_EPOCH", EPOCH)
    monkeypatch.setattr(sealed_inference, "LIBNSM_PATH", str(env.tmp_path / "missing-libnsm.so"))
    probe = Flask("probe")
    sealed_inference.install(probe)
    assert sealed_inference.EXTENSION not in probe.extensions
    with pytest.raises(RuntimeError):
        TestAttester()
    with pytest.raises(RuntimeError):
        sealed_inference.enable_local(probe, attester=object(), state_dir=env.tmp_path, epoch=EPOCH)
    # With libnsm present, enclave mode still needs the state directory the bootstrap creates.
    libnsm = env.tmp_path / "libnsm.so"
    libnsm.write_bytes(b"\x7fELF")
    monkeypatch.setattr(sealed_inference, "LIBNSM_PATH", str(libnsm))
    monkeypatch.setattr(sealed_inference, "SEALED_STATE_BASE", str(env.tmp_path / "nitro"))
    monkeypatch.setenv("NITRO_SEALED_BOOT_ID", "")
    sealed_inference.install(probe)
    assert sealed_inference.EXTENSION not in probe.extensions
    state_dir = sealed_inference.create_enclave_state_dir(env.tmp_path / "nitro" / "runtime")
    sealed_inference.install(probe)
    runtime = probe.extensions[sealed_inference.EXTENSION]
    assert isinstance(runtime.attester, sealed_inference.NsmAttester) and runtime.epoch == EPOCH
    assert runtime.keys._dir == state_dir == env.tmp_path / "nitro" / f"sealed-{os.environ['NITRO_SEALED_BOOT_ID']}"


def test_capabilities_report_client_verified_inference_when_key_and_attester_exist(client):
    body = client.get("/.well-known/pryv-capabilities").get_json()
    assert body["clientVerifiedInference"] is True and body["requiresVerifiedInference"] is False


def test_nsm_attester_passes_spec_fields_to_libnsm(monkeypatch):
    import nitro_attestation

    calls = []
    monkeypatch.setattr(nitro_attestation, "_attest", lambda *args: calls.append(args) or b"doc")
    assert sealed_inference.NsmAttester().attest(nonce=b"n", public_key=b"k", user_data=b"u") == b"doc"
    assert calls == [(b"u", b"n", b"k")]


def _libnsm(seen: list, *, fd: int = 7, status: int = 0, document: bytes = b"document\0with a NUL", size: int | None = None):
    """A stand-in with the C interface that AWS publishes (aws-nitro-enclaves-nsm-api, nsm-lib). The calls
    go through ctypes like the real ones."""
    from ctypes import CFUNCTYPE, POINTER, c_int32, c_uint32, c_void_p, memmove, string_at

    def get_attestation_doc(fd, user_data, user_size, nonce, nonce_size, key, key_size, out, out_size):
        inputs = {"user_data": string_at(user_data, user_size), "nonce": string_at(nonce, nonce_size), "public_key": string_at(key, key_size)}
        seen.append((fd, inputs, out_size[0]))
        if not status:
            memmove(out, document, len(document))
            out_size[0] = len(document) if size is None else size
        return status

    return SimpleNamespace(
        nsm_lib_init=CFUNCTYPE(c_int32)(lambda: seen.append("init") or fd),
        nsm_lib_exit=CFUNCTYPE(None, c_int32)(lambda closed: seen.append(("exit", closed))),
        nsm_get_attestation_doc=CFUNCTYPE(c_int32, c_int32, c_void_p, c_uint32, c_void_p, c_uint32, c_void_p, c_uint32,
                                          c_void_p, POINTER(c_uint32))(get_attestation_doc),
    )


def test_the_libnsm_call_passes_every_input_in_its_place(monkeypatch):
    import nitro_attestation

    seen, inputs = [], {"nonce": b"\0" + os.urandom(30) + b"\0", "public_key": b"\0" * 32, "user_data": b"pryv.sealed.v1:" + b"a" * 32}

    def attest_with(**options):
        seen.clear()
        library = _libnsm(seen, **options)
        monkeypatch.setattr(nitro_attestation, "ctypes", SimpleNamespace(
            **{**vars(ctypes), "CDLL": lambda path: library if path == "/usr/local/lib/libnsm.so" else pytest.fail(path)}))
        return sealed_inference.NsmAttester().attest(**inputs)

    assert attest_with() == b"document\0with a NUL"
    assert seen == ["init", (7, inputs, 16384), ("exit", 7)]
    # No document without success: an error status, an empty or an impossible size, no device.
    for failure in ({"status": 1}, {"status": 8}, {"size": 0}, {"size": 16385}):
        with pytest.raises(RuntimeError):
            attest_with(**failure)
        assert seen[-1] == ("exit", 7)  # the device is closed all the same
    with pytest.raises(RuntimeError):
        attest_with(fd=-1)
    assert seen == ["init"]


# Round trips through the Flask test client.


def test_sealed_pii_preview_round_trip_forwards_allowlisted_headers(client, env):
    kc = attest(client)[0]
    head, body, _ = json_call(client, kc, "POST", "/pii/preview", _preview_payload(),
                              headers=WALLET_HEADERS + (("x-request-id", "req-sealed-preview"),))
    assert head["status"] == 200, body
    headers = dict(head["headers"])
    assert headers["content-type"].startswith("application/json")
    assert headers["x-request-id"] == "req-sealed-preview"
    preview = json.loads(body)
    assert "ada@example.com" not in json.dumps(preview.get("preview", preview))
    assert env.auth_calls[-1] == {"wallet": WALLET, "signature": "0x" + "ab" * 65, "sealed": True}


def test_sealed_request_runs_real_wallet_auth(client, monkeypatch, env):
    from eth_account import Account
    from eth_account.messages import encode_defunct

    from crypto_functions import salt_wallet_address

    monkeypatch.undo()  # restore the real _require_user_auth for this test only
    for name, value in (("WALLET_HASH_SALT", "wallet-salt"), ("NITRO_ENCLAVE_MODE", "0")):
        monkeypatch.setenv(name, value)
    account = Account.create()
    user_id = salt_wallet_address(account.address.lower())
    job = {"jobId": "job-" + "a" * 32, "requestId": "req-wallet-1", "userId": user_id, "chatId": "chat-1",
           "assistantMessageId": "assistant-1", "status": "completed"}
    monkeypatch.setattr(app_module, "get_prompt_job", lambda job_id: (job if job_id == job["jobId"] else None, "f"))
    monkeypatch.setattr(app_module, "get_prompt_job_by_request_id",
                        lambda request_id: (job if request_id == job["requestId"] else None, "f"))
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": []}, None))
    kc = attest(client)[0]

    def signed_headers():
        message = f"Pryv TEE | action=prompt | nonce={uuid.uuid4()} | ts={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}"
        signature = account.sign_message(encode_defunct(text=message)).signature.hex()
        return (("x-wallet-address", account.address.lower()), ("x-pryv-tee-auth-message", message),
                ("x-auth-sig", signature))

    head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-wallet-1", query=f"userId={user_id}",
                              headers=signed_headers())
    assert head["status"] == 200, body
    assert json.loads(body)["jobId"] == job["jobId"]
    head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-wallet-1", query=f"userId={user_id}")
    assert head["status"] == 401


def _v2(payload: dict) -> dict:
    """Encrypted chat v2, the only path verified-only sealed previews and prompts may take."""
    return {**payload, "encryptedChatV2": True, "noSave": True, "privacyMode": "confidential_compute"}


def _reviewed_v2_prompt(client, kc, payload: dict) -> dict:
    head, body, _ = json_call(client, kc, "POST", "/pii/preview", payload)
    assert head["status"] == 200, body
    preview = json.loads(body)
    return {**payload, "previewDigest": preview["draftDigest"], "previewReceipt": preview["previewReceipt"]}


def test_sealed_prompt_streams_through_a_job_thread_in_verified_only_mode(client, monkeypatch, prompt_env):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    saved_chats = []
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: saved_chats.append(args) or "chat-file")
    assert client.post("/prompt", json=_prompt_payload()).status_code == 403
    kc = attest(client)[0]
    # Sealed, but not encrypted chat v2 with noSave: refused before anything runs or is stored.
    for payload in (_prompt_payload(), {**_v2(_prompt_payload()), "noSave": False},
                    {k: v for k, v in _v2(_prompt_payload()).items() if k != "privacyMode"}):
        head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                                  headers=(("x-request-id", "req-" + os.urandom(4).hex()),))
        assert (head["status"], json.loads(body)["code"]) == (409, "ENCRYPTED_CHAT_V2_REQUIRED")
    # Keys that become the same key in the handler (pydash snake_case) are refused outright.
    for extra in ({"encrypted_chat_v2": False}, {"encrypted chat v2": False}, {"no save": False},
                  {"privacy mode": "legacy"}, {"message": {**_prompt_payload()["message"], "Content": "x"}}):
        head, body, _ = json_call(client, kc, "POST", "/prompt", {**_v2(_prompt_payload()), **extra},
                                  headers=(("x-request-id", "req-" + os.urandom(4).hex()),))
        assert (head["status"], json.loads(body)["code"]) == (400, "CONFLICTING_JSON_KEYS"), extra
    assert not prompt_env.calls and not prompt_env.jobs
    payload = _reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                              headers=(("x-request-id", "req-sealed-async"), ("prefer", "respond-async")))
    assert (head["status"], json.loads(body)["code"]) == (400, "RESULT_ENCRYPTION_REQUIRED_FOR_ASYNC")
    head, body, frames = json_call(client, kc, "POST", "/prompt", payload,
                                   headers=(("x-request-id", "req-sealed-prompt"), ("accept", "application/x-ndjson")))
    assert head["status"] == 200, body
    assert dict(head["headers"])["content-type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    assert lines[0]["requestId"] == "req-sealed-prompt"
    assert [word for line in lines if "w" in line for word in line["w"]] == ["sealed", "answer"]
    assert any(line.get("complete") is True for line in lines)
    assert len(prompt_env.calls) == 1 and prompt_env.calls[0]["store"] is False
    assert all(len(frame) <= sc.MAX_FRAME_DATA for frame in frames)
    # Nothing was stored in plaintext: no chat, and no prompt or answer in the job record.
    assert not saved_chats and prompt_env.jobs
    stored = json.dumps(prompt_env.jobs)
    assert "sealed answer" not in stored and "hello sealed" not in stored
    # The job is readable through the sealed channel, and only there, whatever the method.
    query = "userId=user-sealed-1234567890"
    head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-sealed-prompt", query=query)
    assert head["status"] == 200 and json.loads(body)["status"] == "completed"
    job_id = lines[0]["jobId"]
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}", query=query)
    assert head["status"] == 200 and json.loads(body)["jobId"] == job_id
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}/stream", query=query)
    assert head["status"] == 200 and dict(head["headers"])["content-type"] == "application/x-ndjson"
    replay = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    assert replay[0]["jobId"] == job_id and any(line.get("complete") is True for line in replay)
    for path in (f"/prompt/jobs/{job_id}", "/prompt/requests/req-sealed-prompt", "/prompt/requests/_odd:id",
                 f"/prompt/jobs/{job_id}/stream", f"/jobs/{job_id}", "/jobs", "/prompt/metadata"):
        for method in ("GET", "HEAD", "OPTIONS"):
            response = client.open(path, method=method, query_string={"userId": "user-sealed-1234567890",
                                                                       "requestId": "x"})
            assert response.status_code == 403, (method, path)
            if method == "GET":
                assert response.get_json()["code"] == "VERIFIED_INFERENCE_REQUIRED"


def test_verified_only_enforcement_both_ways(client, monkeypatch):
    kc = attest(client)[0]
    # Default mode: plaintext and sealed previews both work.
    assert client.post("/pii/preview", json=_preview_payload()).status_code == 200
    assert json_call(client, kc, "POST", "/pii/preview", _preview_payload())[0]["status"] == 200
    assert client.get("/chat", query_string={"userId": WALLET, "chatId": "c"}).status_code != 403
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    assert client.get("/.well-known/pryv-capabilities").get_json()["requiresVerifiedInference"] is True
    for path in ("/pii/preview", "/prompt", "/pii/approve", "/prompt/cancel", "/v1/chat/completions"):
        response = client.post(path, json=_preview_payload())
        assert response.status_code == 403 and response.get_json()["code"] == "VERIFIED_INFERENCE_REQUIRED"
    # Every legacy plaintext chat route, for every method, matched by endpoint.
    chat_rules = [rule for rule in client.application.url_map.iter_rules() if rule.rule.startswith("/chat")]
    assert {rule.rule for rule in chat_rules} >= {"/chat", "/chat-history", "/chat/branch", "/chats"}
    for rule in chat_rules:
        for method in rule.methods:
            response = client.open(rule.rule, method=method, query_string={"userId": WALLET, "chatId": "c"})
            assert response.status_code == 403, (method, rule.rule)
    # Clients cannot set the marker through HTTP headers or by injecting the environ key.
    for headers in ({"Pryv-Sealed": "1"}, {"X-Pryv-Sealed": "true"}, {"pryv.sealed": "1"}):
        assert client.post("/pii/preview", json=_preview_payload(), headers=headers).status_code == 403
    response = client.post("/pii/preview", json=_preview_payload(), environ_base={"pryv.sealed": True})
    assert response.status_code == 403
    # Sealed previews must be encrypted chat v2 with noSave in confidential compute.
    head, body, _ = json_call(client, kc, "POST", "/pii/preview", _preview_payload())
    assert (head["status"], json.loads(body)["code"]) == (409, "ENCRYPTED_CHAT_V2_REQUIRED")
    for loose in ({"noSave": "true"}, {"encryptedChatV2": 1}, {"privacyMode": "legacy"}):
        head, body, _ = json_call(client, kc, "POST", "/pii/preview", {**_v2(_preview_payload()), **loose})
        assert (head["status"], json.loads(body)["code"]) == (409, "ENCRYPTED_CHAT_V2_REQUIRED"), loose
    # The sealed path still works, including an explicit client-verified requirement.
    head, body, _ = json_call(client, kc, "POST", "/pii/preview",
                              {**_v2(_preview_payload()), "requireClientVerifiedInference": True})
    assert head["status"] == 200, body
    assert json.loads(body)["previewReceipt"]
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "false")
    response = client.post("/pii/preview", json={**_preview_payload(), "requireClientVerifiedInference": True})
    assert response.status_code == 409


def test_provider_guard_allows_egress_only_inside_a_sealed_context(monkeypatch):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    with pytest.raises(RuntimeError, match="Client-verified"):
        ai_functions.assert_inference_allowed()
    context = contextvars.copy_context()
    context.run(sealed_inference._SEALED.set, True)
    context.run(ai_functions.assert_inference_allowed)
    # A plain thread does not inherit it; a copied context does.
    results = []
    thread = threading.Thread(target=lambda: results.append(sealed_inference.sealed_request_active()))
    thread.start(), thread.join()
    context.run(lambda: ThreadPoolExecutor(1).submit(
        contextvars.copy_context().run, lambda: results.append(sealed_inference.sealed_request_active())).result())
    assert results == [False, True]
    assert sealed_inference.sealed_request_active() is False


# Pre-decryption errors are plaintext JSON with a code only.


def test_errors_before_decryption_are_plaintext_codes(client):
    kc = attest(client)[0]
    body, _, _ = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    assert client.get("/v3/sealed").get_json() == {"code": "SEALED_METHOD_NOT_ALLOWED"}
    response = client.post("/v3/sealed", data=body, content_type="application/octet-stream")
    assert response.status_code == 415 and response.get_json() == {"code": "SEALED_UNSUPPORTED_MEDIA_TYPE"}
    for broken, status, code in (
        (body[:1150], 400, "SEALED_MALFORMED"),
        (b"PSR2" + body[4:], 400, "SEALED_MALFORMED"),
        (body[:12] + b"\x00\x20" + body[14:], 400, "SEALED_MALFORMED"),
        (body[:4] + bytes(8) + body[12:], 412, "SEALED_UNKNOWN_KEY"),
        (body[:-1], 400, "SEALED_DECRYPT_FAILED"),
        (body + b"\x00", 400, "SEALED_DECRYPT_FAILED"),
    ):
        response = post_sealed(client, broken)
        assert (response.status_code, response.get_json()) == (status, {"code": code})
        assert response.headers["Cache-Control"] == "no-store"
    huge = sealed_inference.SEALED_MAX_BODY_BYTES + 1
    assert sealed_inference.SEALED_MAX_BODY_BYTES == 96 * 1024 * 1024
    response = client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE,
                           input_stream=io.BytesIO(b""), environ_overrides={"CONTENT_LENGTH": str(huge)})
    assert response.status_code == 413 and response.get_json() == {"code": "SEALED_TOO_LARGE"}
    response = client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE,
                           input_stream=io.BytesIO(body[:-10]),
                           environ_overrides={"CONTENT_LENGTH": str(len(body))})
    assert response.status_code == 400 and response.get_json() == {"code": "SEALED_MALFORMED"}
    # A proxy may stream the body with chunked transfer encoding; the same limit applies.
    chunked = {"Transfer-Encoding": "chunked"}
    terminated = {"wsgi.input_terminated": True}
    fresh, enc, context = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    response = client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE, headers=chunked,
                           input_stream=io.BytesIO(fresh), environ_overrides=terminated)
    assert response.status_code == 200 and open_response(context, enc, response.data)
    sealed_inference.SEALED_MAX_BODY_BYTES, limit = 100_000, sealed_inference.SEALED_MAX_BODY_BYTES
    try:
        for size, status in ((100_001, 413), (100_000, 400)):
            response = client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE,
                                   headers=chunked, input_stream=io.BytesIO(b"\x00" * size),
                                   environ_overrides=terminated)
            assert response.status_code == status
    finally:
        sealed_inference.SEALED_MAX_BODY_BYTES = limit


@pytest.mark.parametrize("supervisor", ["running", "stopped", "state lost"])
def test_an_idle_worker_forgets_a_retired_key(tmp_path, monkeypatch, supervisor):
    clock = [4_000_000_000_000]
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: clock[0])
    monkeypatch.setattr(sealed_inference, "WORKER_KEY_CHECK_S", 0.02, raising=False)
    state_dir = tmp_path / "sealed"
    runtime = sealed_inference._runtime(state_dir, None, "0" * 32)
    first = runtime.keys.current(clock[0]).key_id

    def held() -> list:
        return [key.key_id for key in (runtime.keys._cache or (None,))[1:] if key]

    assert held() == [first]
    if supervisor == "state lost":
        (state_dir / "sealed-key.json").unlink()
        (state_dir / "sealed-key.lock").unlink()
        state_dir.chmod(0o500)
    clock[0] += sealed_inference.KEY_LIFETIME_MS + sealed_inference.KEY_GRACE_MS  # and no request comes
    if supervisor == "running":
        sealed_inference.SealedKeyStore(state_dir).current(clock[0])
        clock[0] += sealed_inference.KEY_GRACE_MS
    deadline = time.monotonic() + 5
    while first in held() and time.monotonic() < deadline:
        time.sleep(0.02)
        if supervisor == "stopped":  # the worker rotates on its own, then the old key's grace runs out
            clock[0] += sealed_inference.KEY_GRACE_MS // 10
    state_dir.chmod(0o700)
    assert first not in held()
    del runtime  # the thread ends with its app
    gc.collect()


def test_every_header_bit_flip_is_rejected_before_decryption(client):
    kc = attest(client)[0]
    body, _, _ = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    for bit in range(sc.HDR_LEN * 8):
        tampered = bytearray(body)
        tampered[bit // 8] ^= 1 << (bit % 8)
        response = post_sealed(client, bytes(tampered))
        expected = "SEALED_UNKNOWN_KEY" if 4 <= bit // 8 < 12 else "SEALED_MALFORMED"
        assert response.get_json() == {"code": expected}, bit


def test_every_enc_and_ciphertext_bit_flip_fails_to_open():
    key = sc.XWingKey(os.urandom(32))
    kc = sc.encode_key_config(key.public_key, 0, 1)
    body, _, _ = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt", body=b"{}")).encode())
    _, hdr, enc, ciphertext = sc.parse_request(body)
    assert sc.open_request(key, hdr, enc, ciphertext)[0]
    for bit in range(len(enc) * 8):
        tampered = bytearray(enc)
        tampered[bit // 8] ^= 1 << (bit % 8)
        with pytest.raises(sc.SealedError):
            sc.open_request(key, hdr, bytes(tampered), ciphertext)
    for bit in range(len(ciphertext) * 8):
        tampered = bytearray(ciphertext)
        tampered[bit // 8] ^= 1 << (bit % 8)
        with pytest.raises(sc.SealedError):
            sc.open_request(key, hdr, enc, bytes(tampered))


def test_enc_and_ciphertext_tampering_is_rejected_by_the_endpoint(client):
    kc = attest(client)[0]
    body, _, _ = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    for index in (sc.HDR_LEN, sc.HDR_LEN + 1087, sc.HDR_LEN + 1119, sc.HDR_LEN + 1120, len(body) - 1):
        tampered = bytearray(body)
        tampered[index] ^= 0x80
        assert post_sealed(client, bytes(tampered)).get_json() == {"code": "SEALED_DECRYPT_FAILED"}


def test_every_response_bit_flip_and_framing_violation_is_detected(client):
    kc = attest(client)[0]
    raw = json.dumps(inner_request("GET", "/v2/chat")).encode()
    body, enc, context = sc.seal_request(kc, raw)
    stream = post_sealed(client, body).get_data()
    frames = open_response(context, enc, stream)
    assert json.loads(frames[0])["status"] == 403
    for bit in range(len(stream) * 8):
        tampered = bytearray(stream)
        tampered[bit // 8] ^= 1 << (bit % 8)
        with pytest.raises(Exception):
            open_response(context, enc, bytes(tampered))
    final_start = len(stream) - (5 + 16)
    for broken in (stream[:-1], stream[:final_start], stream[:32], stream + b"\x00", stream + stream[32:53]):
        with pytest.raises(ValueError):
            open_response(context, enc, broken)
    oversized = stream[:32] + b"\x00" + (65553).to_bytes(4, "big") + b"\x00" * 65553
    with pytest.raises(ValueError):
        open_response(context, enc, oversized)
    sealer = sc.ResponseSealer(context, enc)
    with pytest.raises(ValueError):
        sealer.frame(b"x" * (sc.MAX_FRAME_DATA + 1))
    assert len(sc.ResponseSealer(context, enc).frame(b"x" * sc.MAX_FRAME_DATA)) == 5 + 65536 + 16
    with pytest.raises(ValueError):
        sealer.frame(b"{}", final=True)  # the encoder never produces a final head
    sealer.frame(b"{}")
    sealer.frame(b"", final=True)
    with pytest.raises(sc.SealedError):
        sealer.frame(b"")


def _crafted_stream(context, enc, frames, *, padded=False) -> bytes:
    """Correctly encrypted frames with arbitrary flags (and, with padded=True, arbitrary pt_i bytes),
    to probe the receiver's framing rules."""
    response_nonce = os.urandom(32)
    prk = sc.hkdf_extract(enc + response_nonce, context.export(sc.RESPONSE_EXPORT_CONTEXT, 32))
    aead = ChaCha20Poly1305(sc.hkdf_expand(prk, b"key", 32))
    base_nonce = sc.hkdf_expand(prk, b"nonce", 12)
    stream = response_nonce
    for index, (flag, plaintext) in enumerate(frames):
        nonce = bytes(a ^ b for a, b in zip(base_nonce, index.to_bytes(12, "big")))
        pt = plaintext if padded else sc.pad(plaintext, sc.FRAME_BLOCK)
        ciphertext = aead.encrypt(nonce, pt, bytes([flag]))
        stream += bytes([flag]) + len(ciphertext).to_bytes(4, "big") + ciphertext
    return stream


def test_head_is_never_final_and_unknown_flags_are_rejected(client):
    kc = attest(client)[0]
    body, enc, context = sc.seal_request(kc, json.dumps(inner_request("GET", "/v2/chat")).encode())
    stream = post_sealed(client, body).get_data()
    flags = []
    offset = 32
    while offset < len(stream):
        flags.append(stream[offset])
        offset += 5 + int.from_bytes(stream[offset + 1:offset + 5], "big")
    assert flags[0] == 0 and flags[-1] == 1 and len(flags) >= 2 and set(flags[:-1]) == {0}
    head = b'{"v":1,"status":200,"headers":[]}'
    assert open_response(context, enc, _crafted_stream(context, enc, [(0, head), (1, b"")]))[1] == b""
    for frames in ([(1, head)], [(1, head), (1, b"")], [(2, head), (1, b"")], [(0, head), (0x80, b"x"), (1, b"")],
                   [(0, head), (0, b"x"), (3, b"")]):
        with pytest.raises(ValueError):
            open_response(context, enc, _crafted_stream(context, enc, frames))
    # Padding: a multiple of 1024 bytes, at most 65536, a length prefix within it and zero bytes after.
    padded_head = sc.pad(head, sc.FRAME_BLOCK)
    good = sc.pad(b"body", sc.FRAME_BLOCK)
    assert open_response(context, enc, _crafted_stream(context, enc, [(0, padded_head), (1, good)], padded=True))[1] \
        == b"body"
    for bad in (good[:-1], good + b"\x00", (1021).to_bytes(4, "big") + good[4:], good[:-1] + b"\x01",
                bytes(65537), bytes(65536 + 1024), b""):
        with pytest.raises(ValueError):
            open_response(context, enc, _crafted_stream(context, enc, [(0, padded_head), (1, bad)], padded=True))


def test_allowlists_match_the_spec_word_for_word():
    spec_id = "[A-Za-z0-9][A-Za-z0-9._~-]{0,127}"
    spec_routes = [("POST", "/pii/preview"), ("POST", "/prompt"), ("POST", "/prompt/cancel"),
                   ("GET", "/prompt/jobs/{id}"), ("GET", "/prompt/jobs/{id}/stream"), ("GET", "/prompt/requests/{id}")]
    assert [(method, pattern.pattern) for method, pattern in sealed_inference.SEALED_ROUTES] == [
        (method, path.replace("{id}", spec_id)) for method, path in spec_routes]
    assert sealed_inference.SEALED_HEADERS == {
        "content-type", "accept", "x-request-id", "prefer", "x-wallet-address", "x-pryv-tee-auth-message",
        "x-pryv-tee-auth-signature", "x-auth-sig"}


# Inner request validation (errors after decryption are sealed).


@pytest.mark.parametrize("change, status, code", [
    ({"path": "/v2/chat", "method": "GET"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/v3/sealed"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/prompt", "method": "GET"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/prompt/jobs/../user", "method": "GET"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/prompt/jobs/.hidden", "method": "GET"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/pii/preview/"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"path": "/pii/approve"}, 403, "SEALED_ROUTE_NOT_ALLOWED"),
    ({"headers": [["authorization", "Bearer key"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["x-forwarded-for", "1.2.3.4"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["x-auth-message", "m"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["Content-Type", "application/json"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["accept", "a"], ["accept", "b"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["accept", "a\r\nx-injected: 1"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["accept"]]}, 400, "SEALED_INVALID_REQUEST"),
    ({"headers": [["x-request-id", "_odd:id"]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"headers": [["x-request-id", "a" * 129]]}, 400, "SEALED_HEADER_NOT_ALLOWED"),
    ({"ts": -301_000}, 400, "SEALED_STALE_REQUEST"),
    ({"ts": 301_000}, 400, "SEALED_STALE_REQUEST"),
    ({"ts": 1.5}, 400, "SEALED_INVALID_REQUEST"),
    ({"v": 2}, 400, "SEALED_INVALID_REQUEST"),
    ({"v": True}, 400, "SEALED_INVALID_REQUEST"),
    ({"rid": "AB" * 16}, 400, "SEALED_INVALID_REQUEST"),
    ({"rid": "ab" * 15}, 400, "SEALED_INVALID_REQUEST"),
    ({"query": "?userId=x"}, 400, "SEALED_INVALID_REQUEST"),
    ({"query": "a=b#c"}, 400, "SEALED_INVALID_REQUEST"),
    ({"query": "a=b c"}, 400, "SEALED_INVALID_REQUEST"),
    ({"body": "not base64!"}, 400, "SEALED_INVALID_REQUEST"),
    ({"body": "YQ"}, 400, "SEALED_INVALID_REQUEST"),
    ({"method": "GET", "path": "/prompt/requests/r1", "body": "YQ=="}, 400, "SEALED_INVALID_REQUEST"),
    ({"extra": 1}, 400, "SEALED_INVALID_REQUEST"),
])
def test_inner_request_validation_errors_are_sealed(client, change, status, code):
    kc = attest(client)[0]
    inner = inner_request("POST", "/prompt", body=b"{}", headers=(("content-type", "application/json"),))
    if "ts" in change:
        change = {**change, "ts": inner["ts"] + change["ts"] if isinstance(change["ts"], int) else change["ts"]}
    head, body, _ = sealed_call(client, kc, {**inner, **change})
    assert (head["status"], json.loads(body)) == (status, {"code": code})
    assert head["headers"] == [["content-type", "application/json"]]


def test_malformed_and_duplicate_key_inner_json_is_sealed(client):
    kc = attest(client)[0]
    for raw in (b"not json", b"[]", b"\xff\xfe", b'{"v":1,"v":1}', b"[" * 100_000 + b"]" * 100_000):
        head, body, _ = sealed_call(client, kc, raw)
        assert (head["status"], json.loads(body)) == (400, {"code": "SEALED_INVALID_REQUEST"})


def test_replay_and_clock_window(client):
    kc = attest(client)[0]
    inner = inner_request("GET", "/prompt/requests/req-x", query="userId=user-1234567890",
                          ts=int(time.time() * 1000) - 299_000)
    first = sealed_call(client, kc, inner)[0]
    assert first["status"] != 409
    body, _, _ = sc.seal_request(kc, json.dumps(inner).encode())
    head, payload, _ = sealed_call(client, kc, inner)  # fresh encryption, same rid
    assert (head["status"], json.loads(payload)) == (409, {"code": "SEALED_REPLAY"})


def test_a_copied_prompt_runs_once_and_its_answers_share_no_key(sealed_app, client, prompt_env):
    """What a proxy can do with a recorded request: send it again, also many times at once."""
    kc = attest(client)[0]
    prompt = json.dumps(_reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))).encode()
    inner = inner_request("POST", "/prompt", body=prompt, headers=(("content-type", "application/json"), ("x-request-id", "req-copied-1")))
    body, enc, context = sc.seal_request(kc, json.dumps(inner).encode())
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(post_sealed(sealed_app.test_client(), body).get_data())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    opened = [open_response(context, enc, answer) for answer in answers]
    statuses = [json.loads(frames[0])["status"] for frames in opened]
    assert sorted(statuses) == [200] + [409] * 7
    assert all(json.loads(b"".join(frames[1:])) == {"code": "SEALED_REPLAY"} for frames, status in zip(opened, statuses) if status == 409)
    assert len(prompt_env.calls) == 1 and len(prompt_env.jobs) == 1
    # All answers to one ciphertext derive from the same secret. Only their first 32 random bytes keep them
    # from being encrypted with the same key and nonces, which would give the text away.
    assert len({answer[:32] for answer in answers}) == 8


def test_a_low_order_x25519_point_is_refused():
    key = sc.XWingKey(os.urandom(sc.XWING_SEED_LEN))
    _secret, enc = sc.xwing_encapsulate(key.public_key)
    for point in (bytes(32), b"\x01" + bytes(31), bytes.fromhex("ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f")):
        with pytest.raises(sc.SealedError):
            key.decapsulate(enc[:-32] + point)


def test_every_byte_of_a_seed_is_random(tmp_path):
    seeds = []
    for number in range(8):
        sealed_inference.SealedKeyStore(tmp_path / str(number)).current(4_000_000_000_000)
        seeds.append(bytes.fromhex(json.loads((tmp_path / str(number) / "sealed-key.json").read_text())["current"]["seed"]))
    assert all(len(set(column)) > 1 for column in zip(*seeds))


def test_replay_cache_is_shared_between_processes_survives_restarts_and_expires_late(tmp_path):
    import subprocess
    import sys

    assert sealed_inference.REPLAY_TTL_MS == 660_000 > 2 * sealed_inference.MAX_CLOCK_SKEW_MS
    path = tmp_path / "sealed" / "replay.sqlite3"
    t0 = 4_000_000_000_000
    # Another worker process records the id; this process must then refuse it.
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import sealed_inference; "
              "print(sealed_inference.SealedReplayCache(sys.argv[2]).accept('a' * 32, int(sys.argv[3])))")
    other = subprocess.run([sys.executable, "-c", script, str(REPO), str(path), str(t0)],
                           capture_output=True, text=True, timeout=60)
    assert other.stdout.strip() == "True", other.stderr
    assert sealed_inference.SealedReplayCache(path).accept("a" * 32, t0 + 1) is False
    # A restarted worker (fresh instance) still refuses it until the full 660 s have passed.
    restarted = sealed_inference.SealedReplayCache(path)
    assert restarted.accept("a" * 32, t0 + 659_999) is False
    assert restarted.accept("a" * 32, t0 + 660_000) is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_clock_that_goes_back_cannot_run_a_request_twice(client, monkeypatch, tmp_path):
    clock = [int(time.time() * 1000)]
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: clock[0])
    start = clock[0]
    kc = attest(client)[0]

    def ask(seconds, inner):
        clock[0] = start + 1000 * seconds
        head, body, _ = sealed_call(client, kc, inner)
        code = json.loads(body).get("code", "")
        return (head["status"], code) if code.startswith("SEALED_") else "reached the app"

    first = inner_request("GET", "/prompt/requests/req-clock", query="userId=user-1234567890", ts=start + 300_000)
    assert ask(0, first) == "reached the app"
    other = {**first, "rid": os.urandom(16).hex(), "ts": start + 660_000}
    assert ask(660, other) == "reached the app"  # the row of the first request has expired
    assert ask(600, first) == (503, "SEALED_UNAVAILABLE")  # its copy is still fresh by this reading
    # A worker that read the clock a little earlier is no such case.
    assert ask(630, {**other, "rid": os.urandom(16).hex()}) == "reached the app"

    cache = sealed_inference.SealedReplayCache(tmp_path / "ledger" / "replay.sqlite3")
    assert cache.tombstone("user", "request", start) and cache.tombstone("user", "other", start + 660_000)
    with pytest.raises(RuntimeError, match="clock"):
        cache.reserve("user", "request", start + 600_000)


def test_replay_is_refused_at_the_timestamp_window_boundary(client, monkeypatch):
    clock = [int(time.time() * 1000)]
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: clock[0])
    ts = clock[0]
    kc = attest(client)[0]
    inner = inner_request("GET", "/prompt/requests/req-boundary", query="userId=user-1234567890", ts=ts)
    clock[0] = ts - sealed_inference.MAX_CLOCK_SKEW_MS  # first copy at the earliest accepted instant
    assert sealed_call(client, kc, inner)[0]["status"] not in (400, 409)
    clock[0] = ts + sealed_inference.MAX_CLOCK_SKEW_MS  # replay at the latest accepted instant
    head, body, _ = sealed_call(client, kc, inner)
    assert (head["status"], json.loads(body)) == (409, {"code": "SEALED_REPLAY"})
    fresh = {**inner, "rid": os.urandom(16).hex()}
    assert sealed_call(client, kc, fresh)[0]["status"] not in (400, 409)
    clock[0] += 1
    head, body, _ = sealed_call(client, kc, {**inner, "rid": os.urandom(16).hex()})
    assert (head["status"], json.loads(body)) == (400, {"code": "SEALED_STALE_REQUEST"})


def test_full_replay_cache_refuses_new_ids_and_never_evicts(client, env, monkeypatch):
    import sqlite3

    monkeypatch.setattr(sealed_inference, "REPLAY_MAX_PAGES", 6)
    cache = sealed_inference.SealedReplayCache(env.tmp_path / "sealed" / "replay.sqlite3")
    now = int(time.time() * 1000)
    recorded = []
    with pytest.raises(sqlite3.OperationalError, match="full"):
        for _ in range(100_000):
            rid = os.urandom(16).hex()
            assert cache.accept(rid, now) is True
            recorded.append(rid)
    assert len(recorded) > 10
    assert not any(cache.accept(rid, now + 1) for rid in recorded)  # still refused as replays
    kc = attest(client)[0]
    head, body, _ = sealed_call(client, kc, inner_request("GET", "/prompt/requests/req-full", query="userId=u1"))
    assert (head["status"], json.loads(body)) == (503, {"code": "SEALED_UNAVAILABLE"})
    # Expired rows free room; unexpired ones were never removed to make it.
    assert cache.accept(os.urandom(16).hex(), now + sealed_inference.REPLAY_TTL_MS) is True


def test_replay_cache_is_compact_admits_at_a_bounded_rate_and_rejects_foreign_schemas(client, env, monkeypatch):
    import sqlite3

    path = env.tmp_path / "replay-unit" / "replay.sqlite3"
    cache = sealed_inference.SealedReplayCache(path)
    t0 = 4_000_000_000_000
    assert cache.accept("ab" * 16, t0) is True
    connection = sqlite3.connect(path)
    assert sorted(connection.execute("SELECT type, name, sql FROM sqlite_master").fetchall()) == \
        sealed_inference._REPLAY_SCHEMA
    assert connection.execute("SELECT rid FROM seen").fetchall() == [(bytes.fromhex("ab" * 16),)]
    connection.close()
    # Capacity: the admission rate for the full 660 s fits well inside the page cap.
    sizing = sqlite3.connect(env.tmp_path / "sizing.sqlite3")
    sizing.execute("CREATE TABLE seen (rid BLOB PRIMARY KEY, expires_ms INTEGER NOT NULL) WITHOUT ROWID")
    sizing.execute("CREATE INDEX seen_expiry ON seen (expires_ms)")
    sizing.executemany("INSERT INTO seen VALUES (?, ?)", ((os.urandom(16), t0 + i) for i in range(50_000)))
    sizing.commit()
    bytes_per_id = sizing.execute("PRAGMA page_count").fetchone()[0] * 4096 / 50_000
    sizing.close()
    capacity = sealed_inference.REPLAY_MAX_INSERTS_PER_SECOND * sealed_inference.REPLAY_TTL_MS / 1000
    # Every admitted request adds a replay row and at most one request-id row of the same size.
    assert bytes_per_id < 80 and 2 * capacity * bytes_per_id * 1.25 < sealed_inference.REPLAY_MAX_PAGES * 4096
    # Admission: at most N new ids per second across workers; a replay is still reported as one.
    monkeypatch.setattr(sealed_inference, "REPLAY_MAX_INSERTS_PER_SECOND", 5)
    ids = [os.urandom(16).hex() for _ in range(5)]
    assert all(cache.accept(rid, t0 + 1000) for rid in ids)
    with pytest.raises(sealed_inference.ReplayBusy):
        cache.accept(os.urandom(16).hex(), t0 + 1500)
    assert cache.accept(ids[0], t0 + 1500) is False
    assert cache.accept(os.urandom(16).hex(), t0 + 2001) is True
    # Through the endpoint an admission refusal is a sealed 503.
    monkeypatch.setattr(sealed_inference, "REPLAY_MAX_INSERTS_PER_SECOND", 1)
    kc = attest(client)[0]
    statuses = [sealed_call(client, kc, inner_request("GET", "/prompt/requests/req-rate", query="userId=u1"))
                for _ in range(2)]
    if statuses[1][0]["status"] != 503:  # the two calls straddled a second boundary
        statuses.append(sealed_call(client, kc, inner_request("GET", "/prompt/requests/req-r", query="userId=u1")))
    assert (statuses[-1][0]["status"], json.loads(statuses[-1][1])) == (503, {"code": "SEALED_BUSY"})
    # A database with anything but this schema (a trigger, the old TEXT table) is refused.
    for script in (
        "CREATE TABLE seen (rid BLOB PRIMARY KEY, expires_ms INTEGER NOT NULL) WITHOUT ROWID;"
        "CREATE INDEX seen_expiry ON seen (expires_ms);"
        "CREATE TRIGGER forget AFTER INSERT ON seen BEGIN DELETE FROM seen WHERE rid = NEW.rid; END;",
        "CREATE TABLE seen (rid TEXT PRIMARY KEY, expires_ms INTEGER NOT NULL);",
        "CREATE TABLE other (x);",
    ):
        planted = env.tmp_path / os.urandom(4).hex() / "replay.sqlite3"
        planted.parent.mkdir()
        connection = sqlite3.connect(planted)
        connection.executescript(script)
        connection.close()
        with pytest.raises(RuntimeError, match="schema"):
            sealed_inference.SealedReplayCache(planted).accept("cd" * 16, t0)


# Request ids: a sealed 404 for a request status means the prompt never ran and never will.


def test_sealed_prompt_needs_a_request_id(client):
    kc = attest(client)[0]
    inner = inner_request("POST", "/prompt", body=b"{}", headers=(("content-type", "application/json"),))
    inner["headers"] = [pair for pair in inner["headers"] if pair[0] != "x-request-id"]
    head, body, _ = sealed_call(client, kc, inner)
    assert (head["status"], json.loads(body)) == (400, {"code": "SEALED_INVALID_REQUEST"})


def test_a_status_read_during_dispatch_reports_received_not_404(sealed_app, monkeypatch, prompt_env):
    entered, release = threading.Event(), threading.Event()
    real_get_user = app_module.get_user

    def slow_get_user(user_id):  # the window before /prompt registers its job
        entered.set()
        assert release.wait(10)
        return real_get_user(user_id)

    monkeypatch.setattr(app_module, "get_user", slow_get_user)
    kc = attest(sealed_app.test_client())[0]
    query = "userId=user-sealed-1234567890"
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(json_call, sealed_app.test_client(), kc, "POST", "/prompt", _prompt_payload(),
                              headers=(("x-request-id", "req-inflight"), ("accept", "application/x-ndjson")))
        assert entered.wait(10)
        head, body, _ = json_call(sealed_app.test_client(), kc, "GET", "/prompt/requests/req-inflight", query=query)
        assert (head["status"], json.loads(body)) == (200, {"requestId": "req-inflight", "jobId": None,
                                                            "status": "received"})
        release.set()
        assert running.result(10)[0]["status"] == 200
    head, body, _ = json_call(sealed_app.test_client(), kc, "GET", "/prompt/requests/req-inflight", query=query)
    assert head["status"] == 200 and json.loads(body)["status"] == "completed"


def test_a_prompt_held_past_a_404_status_read_is_refused(client, prompt_env, monkeypatch):
    kc = attest(client)[0]
    query = "userId=user-sealed-1234567890"
    held = inner_request("POST", "/prompt", body=json.dumps(_prompt_payload()).encode(),
                         headers=(("content-type", "application/json"), ("x-request-id", "req-held")))
    body, enc, context = sc.seal_request(kc, json.dumps(held).encode())  # a proxy keeps this back
    for _ in range(2):
        head, payload, _ = json_call(client, kc, "GET", "/prompt/requests/req-held", query=query)
        assert (head["status"], json.loads(payload)["error"]) == (404, "Not found")
    frames = open_response(context, enc, post_sealed(client, body).data)  # then delivers it
    assert (json.loads(frames[0])["status"], json.loads(frames[1])["code"]) == (409, "REQUEST_ABANDONED")
    assert not prompt_env.calls and not prompt_env.jobs
    # A plaintext 404 (default builds) leaves no tombstone; a failing ledger never yields a 404.
    assert client.get("/prompt/requests/req-plain", query_string={"userId": "user-sealed-1234567890"}).status_code \
        == 404
    head, _, _ = json_call(client, kc, "POST", "/prompt", _prompt_payload(), headers=(("x-request-id", "req-plain"),))
    assert head["status"] == 200
    calls = len(prompt_env.calls)
    # Another user's 404 for the same id is theirs alone.
    head, _, _ = json_call(client, kc, "GET", "/prompt/requests/req-other", query="userId=user-other-1234567890")
    assert head["status"] == 404
    head, _, _ = json_call(client, kc, "POST", "/prompt", _prompt_payload(), headers=(("x-request-id", "req-other"),))
    assert head["status"] == 200 and len(prompt_env.calls) == calls + 1
    calls += 1
    # A sealed prompt runs only once its job is durably registered; if that fails it never runs,
    # and its status reads 404 at once.
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: None)
    head, _, _ = json_call(client, kc, "POST", "/prompt", _prompt_payload(), headers=(("x-request-id", "req-unsaved"),))
    assert head["status"] == 500 and len(prompt_env.calls) == calls
    head, _, _ = json_call(client, kc, "GET", "/prompt/requests/req-unsaved", query=query)
    assert head["status"] == 404
    # A job lookup that fails is a 503, never a 404.
    monkeypatch.setattr(app_module, "get_prompt_job_by_request_id",
                        lambda request_id: (_ for _ in ()).throw(RuntimeError("prompt job lookup failed")))
    head, payload, _ = json_call(client, kc, "GET", "/prompt/requests/req-plain", query=query)
    assert (head["status"], json.loads(payload)["code"]) == (503, "STATUS_UNAVAILABLE")
    runtime = client.application.extensions[sealed_inference.EXTENSION]
    monkeypatch.setattr(runtime.replay, "tombstone", lambda *args: (_ for _ in ()).throw(OSError("ledger")))
    monkeypatch.setattr(runtime.replay, "reserve", lambda *args: (_ for _ in ()).throw(OSError("ledger")))
    head, payload, _ = json_call(client, kc, "GET", "/prompt/requests/req-unknown", query=query)
    assert (head["status"], json.loads(payload)["code"]) == (503, "STATUS_UNAVAILABLE")
    head, payload, _ = json_call(client, kc, "POST", "/prompt", _prompt_payload(), headers=(("x-request-id", "req-x"),))
    assert (head["status"], json.loads(payload)["code"]) == (503, "SEALED_UNAVAILABLE")
    assert len(prompt_env.calls) == calls


def test_request_marks_are_shared_between_workers_and_kept_660_seconds(tmp_path):
    import subprocess
    import sys

    path = tmp_path / "sealed" / "replay.sqlite3"
    t0 = 4_000_000_000_000
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import sealed_inference; "
              "cache = sealed_inference.SealedReplayCache(sys.argv[2]); "
              "print(cache.reserve('u', 'req-a', int(sys.argv[3])), cache.tombstone('u', 'req-b', int(sys.argv[3])))")
    other = subprocess.run([sys.executable, "-c", script, str(REPO), str(path), str(t0)],
                           capture_output=True, text=True, timeout=60)
    assert other.stdout.split() == ["True", "True"], other.stderr
    cache = sealed_inference.SealedReplayCache(path)
    assert cache.tombstone("u", "req-a", t0 + 1) is False  # received in another worker: pending
    assert cache.reserve("u", "req-b", t0 + 1) is False  # reported missing in another worker: refused
    assert cache.reserve("u", "req-a", t0 + 2) is True and cache.tombstone("u", "req-b", t0 + 2) is True  # idempotent
    # Marks belong to one user: another user's 404 for the same id changes nothing for u.
    assert cache.tombstone("other", "req-a", t0 + 2) is True and cache.reserve("other", "req-b", t0 + 2) is True
    # Both marks last 660 s from their latest write, then expire.
    t1 = t0 + 2
    assert cache.tombstone("u", "req-a", t1 + 659_999) is False and cache.reserve("u", "req-b", t1 + 659_999) is False
    assert cache.tombstone("u", "req-a", t1 + 660_000) is True and cache.reserve("u", "req-b", t1 + 660_000) is True
    assert cache.reserve("u", "req-a", t1 + 660_000 + 659_999) is False
    assert cache.reserve("u", "req-a", t1 + 2 * 660_000) is True


# Key lifecycle.


def test_rotation_grace_and_retirement(tmp_path):
    store = sealed_inference.SealedKeyStore(tmp_path / "sealed")
    other_worker = sealed_inference.SealedKeyStore(tmp_path / "sealed")
    t0 = 4_000_000_000_000  # after the real clock, which the store also reads under its lock
    first = store.current(t0)
    assert (first.not_before_ms, first.not_after_ms) == (t0, t0 + 24 * HOUR_MS)
    assert other_worker.current(t0 + 1).key_id == first.key_id
    rotate_at = first.not_after_ms - sealed_inference.ROTATE_BEFORE_EXPIRY_MS
    assert store.current(rotate_at - 1).key_id == first.key_id
    second = other_worker.current(rotate_at)
    assert second.key_id != first.key_id and second.not_before_ms == rotate_at
    assert store.current(rotate_at + 1).key_id == second.key_id
    grace_end = rotate_at + sealed_inference.KEY_GRACE_MS
    assert store.lookup(first.key_id, grace_end - 1) is not None
    assert store.lookup(first.key_id, grace_end) is None
    assert store.lookup(second.key_id, grace_end) is not None
    state = json.loads((tmp_path / "sealed" / "sealed-key.json").read_text())
    assert state["previous"] is None  # retired key destroyed
    assert other_worker.lookup(first.key_id, grace_end - 1) is None
    # Late rotation (idle enclave) never extends the old key beyond notAfter + grace.
    late = second.not_after_ms + sealed_inference.KEY_GRACE_MS
    assert store.current(late).key_id != second.key_id
    assert store.lookup(second.key_id, late) is None


def test_key_file_permissions_corruption_and_concurrent_rotation(tmp_path):
    directory = tmp_path / "sealed"
    stores = [sealed_inference.SealedKeyStore(directory) for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda store: store.current(4_000_000_000_000).key_id, stores))
    assert len(ids) == 1
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "sealed-key.json").stat().st_mode) == 0o600
    (directory / "sealed-key.json").write_text("{corrupt")
    assert stores[0].current(4_000_000_000_001).key_id not in ids


def test_enclave_supervisor_tick_maintains_the_shared_key(tmp_path, monkeypatch):
    from scripts.nitro import enclave_bootstrap

    monkeypatch.setattr(sealed_inference, "_ENCLAVE_KEYS", None)
    monkeypatch.setattr(sealed_inference, "SEALED_STATE_BASE", str(tmp_path / "nitro"))
    monkeypatch.setenv("NITRO_SEALED_BOOT_ID", "")
    monkeypatch.setenv("PRYV_RELEASE_SECURITY_EPOCH", EPOCH)
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    enclave_bootstrap.create_sealed_state_dir(str(tmp_path / "nitro" / "runtime"))
    state_dir = sealed_inference.enclave_state_dir()
    enclave_bootstrap.maintain_sealed_key()
    assert state_dir is not None and not any(state_dir.iterdir())
    libnsm = tmp_path / "libnsm.so"
    libnsm.write_bytes(b"\x7fELF")
    monkeypatch.setattr(sealed_inference, "LIBNSM_PATH", str(libnsm))
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    clock = [1_800_000_000_000]
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: clock[0])
    enclave_bootstrap.maintain_sealed_key()
    worker = sealed_inference.SealedKeyStore(state_dir)
    first = worker.current(clock[0])
    clock[0] = first.not_after_ms - sealed_inference.ROTATE_BEFORE_EXPIRY_MS
    enclave_bootstrap.maintain_sealed_key()
    clock[0] += sealed_inference.KEY_GRACE_MS
    enclave_bootstrap.maintain_sealed_key()  # an idle enclave still retires the previous key
    state = json.loads((state_dir / "sealed-key.json").read_text())
    assert state["previous"] is None and state["current"]["notBefore"] == first.not_after_ms - 600_000


def test_sealed_state_is_created_fresh_per_boot_outside_the_secret_bundle(tmp_path, monkeypatch):
    base = tmp_path / "nitro"
    monkeypatch.setattr(sealed_inference, "SEALED_STATE_BASE", str(base))
    monkeypatch.setenv("NITRO_SEALED_BOOT_ID", "")
    path = sealed_inference.create_enclave_state_dir(base / "runtime")
    boot_id = os.environ["NITRO_SEALED_BOOT_ID"]
    assert path == base / f"sealed-{boot_id}" and len(boot_id) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o700 and sealed_inference.enclave_state_dir() == path
    # Another boot id, a malformed one, or a directory not as created is not this boot's state.
    for value in ("", "0" * 32, boot_id.upper(), "../" + boot_id[3:]):
        monkeypatch.setenv("NITRO_SEALED_BOOT_ID", value)
        assert sealed_inference.enclave_state_dir() is None
    monkeypatch.setenv("NITRO_SEALED_BOOT_ID", boot_id)
    os.chmod(path, 0o750)
    assert sealed_inference.enclave_state_dir() is None
    os.chmod(path, 0o700)
    # Startup fails if the directory already exists or would sit inside the secret root.
    with monkeypatch.context() as patch:
        patch.setattr(os, "urandom", lambda size: b"\x11" * size)
        (base / ("sealed-" + "11" * 16)).mkdir()
        with pytest.raises(FileExistsError):
            sealed_inference.create_enclave_state_dir(base / "runtime")
    for secret_root in (base, tmp_path):
        with pytest.raises(RuntimeError, match="outside the secret bundle root"):
            sealed_inference.create_enclave_state_dir(secret_root)
    assert os.environ["NITRO_SEALED_BOOT_ID"] == boot_id


def test_secret_bundle_writes_only_known_files_at_fixed_paths(tmp_path):
    from scripts.nitro.secret_bundle import REQUIRED_ENV_VARS, SecretBundleError, materialize_secret_bundle

    def bundle(files):
        return {"env": {name: "x" for name in REQUIRED_ENV_VARS}, "files": files}

    planted = {"path": "sealed/sealed-key.json", "content": "{}", "mode": "0600"}
    for files in ({"x": planted}, {"tls_private_key": planted},
                  {"tls_certificate_chain": {"path": "tls/../sealed/replay.sqlite3", "content": "x"}},
                  {"apple_iap_private_key": {"path": "apple/other.p8", "content": "k"}}):
        with pytest.raises(SecretBundleError):
            materialize_secret_bundle(bundle(files), default_root=tmp_path / "root")
    assert not (tmp_path / "root" / "sealed").exists()
    env = materialize_secret_bundle(bundle({
        "tls_certificate_chain": {"path": "tls/fullchain.pem", "content": "cert"},
        "tls_private_key": {"path": "tls/private-key.pem", "content": "key"},
        "apple_iap_private_key": {"path": "apple/apple_iap_key.p8", "content": "apple"},
    }), default_root=tmp_path / "root")
    assert env["APPLE_IAP_PRIVATE_KEY_PATH"] == str((tmp_path / "root" / "apple/apple_iap_key.p8").resolve())


def test_key_state_needs_the_exact_lifetime_and_a_bounded_grace(tmp_path, monkeypatch):
    t0 = 4_000_000_000_000
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: t0)
    directory = tmp_path / "sealed"
    store = sealed_inference.SealedKeyStore(directory)
    key = store.current(t0)
    state = json.loads((directory / "sealed-key.json").read_text())
    planted_seed = "ab" * 32

    def plant(current, previous=None):
        (directory / "sealed-key.json").write_text(json.dumps({"v": 1, "current": current, "previous": previous}))
        return sealed_inference.SealedKeyStore(directory)

    good = state["current"]
    for current in ({**good, "seed": planted_seed, "notAfter": good["notBefore"] + 7 * 24 * HOUR_MS},
                    {**good, "seed": planted_seed, "notAfter": good["notAfter"] - 1},
                    {**good, "seed": planted_seed, "notBefore": t0 + 30 * 24 * HOUR_MS,
                     "notAfter": t0 + 31 * 24 * HOUR_MS}):
        replaced = plant(current).current(t0)
        assert replaced.xwing.public_key != sc.XWingKey(bytes.fromhex(planted_seed)).public_key
    # A previous key is kept for at most 15 minutes after the rotation, never longer.
    rotated_at = t0 - 10 * 60_000
    rotated = {**good, "seed": "cd" * 32, "notBefore": rotated_at, "notAfter": rotated_at + 24 * HOUR_MS}
    old = {**good, "seed": planted_seed, "notBefore": rotated_at + 600_000 - 24 * HOUR_MS,
           "notAfter": rotated_at + 600_000}
    long_grace = plant(rotated, {**old, "graceUntil": rotated_at + sealed_inference.KEY_GRACE_MS + 1})
    fresh = long_grace.current(t0)
    assert fresh.xwing.public_key not in (
        sc.XWingKey(bytes.fromhex("cd" * 32)).public_key, sc.XWingKey(bytes.fromhex(planted_seed)).public_key)
    bounded = plant(rotated, {**old, "graceUntil": rotated_at + sealed_inference.KEY_GRACE_MS})
    assert bounded.current(t0).xwing.public_key == sc.XWingKey(bytes.fromhex("cd" * 32)).public_key
    previous_id = sc.key_id(sc.encode_key_config(sc.XWingKey(bytes.fromhex(planted_seed)).public_key,
                                                 old["notBefore"], old["notAfter"]))
    assert bounded.lookup(previous_id, t0) is not None and key.key_id != fresh.key_id


def test_a_stale_clock_reading_never_rotates_again_or_drops_the_grace_key(tmp_path, monkeypatch):
    real = [0]  # the clock the store reads under its lock
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: real[0])
    supervisor = sealed_inference.SealedKeyStore(tmp_path / "sealed")
    worker = sealed_inference.SealedKeyStore(tmp_path / "sealed")
    t0 = 4_000_000_000_000
    k1 = worker.current(t0)
    rotate_at = k1.not_after_ms - sealed_inference.ROTATE_BEFORE_EXPIRY_MS
    k2 = supervisor.current(rotate_at)
    # Requests that read the clock just before the rotation reach the lock just after it.
    for store in (supervisor, worker):
        for stale in (rotate_at - 1, rotate_at - 3, rotate_at - sealed_inference.CLOCK_JUMP_BACK_MS):
            assert store.lookup(k1.key_id, stale) is not None and store.current(stale).key_id == k2.key_id
    state = json.loads((tmp_path / "sealed" / "sealed-key.json").read_text())
    assert state["current"]["notBefore"] == rotate_at and state["previous"]["notBefore"] == k1.not_before_ms
    # Many threads whose clock crosses the rotation point rotate exactly once.
    racing = sealed_inference.SealedKeyStore(tmp_path / "race")
    first = racing.current(t0)
    cross = first.not_after_ms - sealed_inference.ROTATE_BEFORE_EXPIRY_MS
    writes = []
    real_write = racing._write
    racing._write = lambda new_state: writes.append(new_state["current"]["notBefore"]) or real_write(new_state)
    clock, lock, rejected = [cross - 40], threading.Lock(), []

    def request_thread():
        for _ in range(10):
            with lock:
                clock[0] += 1
                now = clock[0]
            if racing.lookup(first.key_id, now) is None:
                rejected.append(now)

    threads = [threading.Thread(target=request_thread) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert rejected == [] and len(writes) == 1
    # Under the lock the rotation time is the later of the caller's reading and the real clock.
    lagging = sealed_inference.SealedKeyStore(tmp_path / "lagging")
    old = lagging.current(t0)
    real[0] = old.not_after_ms - sealed_inference.ROTATE_BEFORE_EXPIRY_MS + 5_000
    assert lagging.current(real[0] - 2_000).not_before_ms == real[0]


def test_a_clock_that_jumped_back_rotates_but_a_small_lag_does_not(tmp_path):
    store = sealed_inference.SealedKeyStore(tmp_path / "sealed")
    t0 = 4_000_000_000_000
    key = store.current(t0)
    assert store.current(t0 - sealed_inference.CLOCK_JUMP_BACK_MS).key_id == key.key_id
    back = t0 - sealed_inference.CLOCK_JUMP_BACK_MS - 1
    jumped = store.current(back)
    assert jumped.key_id != key.key_id and jumped.not_before_ms == back
    assert store.lookup(key.key_id, back + sealed_inference.KEY_GRACE_MS - 1) is not None
    assert store.lookup(key.key_id, back + sealed_inference.KEY_GRACE_MS) is None


def test_grace_through_the_endpoint_and_unknown_key(client, monkeypatch):
    clock = [int(time.time() * 1000)]
    monkeypatch.setattr(sealed_inference, "_now_ms", lambda: clock[0])
    old_kc = attest(client)[0]
    _, _, not_after = sc.parse_key_config(old_kc)
    clock[0] = not_after - sealed_inference.ROTATE_BEFORE_EXPIRY_MS
    new_kc = attest(client)[0]
    assert new_kc != old_kc

    def call(kc):
        inner = inner_request("GET", "/prompt/requests/req-g", query="userId=user-1234567890", ts=clock[0])
        body, enc, context = sc.seal_request(kc, json.dumps(inner).encode())
        return post_sealed(client, body), enc, context

    clock[0] += sealed_inference.KEY_GRACE_MS - 1
    response, enc, context = call(old_kc)
    assert response.status_code == 200 and json.loads(open_response(context, enc, response.data)[0])["status"] != 412
    clock[0] += 1
    response, _, _ = call(old_kc)
    assert (response.status_code, response.get_json()) == (412, {"code": "SEALED_UNKNOWN_KEY"})
    assert call(new_kc)[0].status_code == 200


def test_seed_never_appears_in_logs_or_responses(client, caplog, capsys, env):
    caplog.set_level(logging.DEBUG)
    kc, document, _, response = attest(client)
    head, body, _ = json_call(client, kc, "POST", "/pii/preview", _preview_payload())
    state = json.loads((env.tmp_path / "sealed" / "sealed-key.json").read_text())
    seed = bytes.fromhex(state["current"]["seed"])
    captured = capsys.readouterr()
    haystacks = [caplog.text, captured.out, captured.err, response.data.decode(), body.decode(errors="replace")]
    for needle in (seed.hex(), base64.b64encode(seed).decode(), seed.hex().upper()):
        assert not any(needle in text for text in haystacks)
    assert seed not in document and seed not in kc
    runtime = client.application.extensions[sealed_inference.EXTENSION]
    key = runtime.keys.current(int(time.time() * 1000))
    assert seed.hex() not in repr(key) and not hasattr(key.xwing, "seed")


# Middleware framing and environ.


def _echo_app(env_tmp, environ_seen, *, body=b""):
    tiny = Flask("echo")

    @tiny.post("/prompt")
    def echo():
        environ_seen.update({k: v for k, v in request.environ.items() if isinstance(v, (str, bool))})
        return body or json.dumps({"got": request.get_data(as_text=True)}), 200, {"Content-Type": "text/plain"}

    sealed_inference.install(tiny)
    sealed_inference.enable_local(tiny, attester=TestAttester(), state_dir=env_tmp / "echo", epoch=EPOCH)
    return tiny


def test_large_responses_are_split_and_inner_environ_is_canonical(env, monkeypatch):
    monkeypatch.setenv("DOMAIN_NAME", "TEE.pryv.example")
    seen = {}
    large = os.urandom(200_000)
    tiny = _echo_app(env.tmp_path, seen, body=large)
    client = tiny.test_client()
    kc = current_key_config(client.application)
    inner = inner_request("POST", "/prompt", body=b"hello", headers=(("content-type", "text/plain"),))
    raw = json.dumps(inner).encode()
    body, enc, context = sc.seal_request(kc, raw)
    response = client.post(
        "http://api-sandbox.attacker.example:8443/v3/sealed", data=body,
        content_type=sealed_inference.REQUEST_CONTENT_TYPE,
        headers={"X-Forwarded-For": "203.0.113.9", "Authorization": "Bearer outer", "Host": "evil.example"},
        environ_base={"REMOTE_ADDR": "198.51.100.7", "SCRIPT_NAME": "/outer-prefix"},
    )
    frames = open_response(context, enc, response.data)
    assert b"".join(frames[1:]) == large
    assert [len(frame) for frame in frames[1:]] == [65532, 65532, 65532, 200_000 - 3 * 65532]
    assert seen["pryv.sealed"] is True and seen["REQUEST_METHOD"] == "POST" and seen["PATH_INFO"] == "/prompt"
    assert seen["REMOTE_ADDR"] == "198.51.100.7" and seen["CONTENT_TYPE"] == "text/plain"
    assert seen["CONTENT_LENGTH"] == "5"
    # Host, scheme and script name are canonical, never the outer request's.
    assert (seen["HTTP_HOST"], seen["SERVER_NAME"], seen["SERVER_PORT"]) == ("tee.pryv.example",) * 2 + ("443",)
    assert seen["wsgi.url_scheme"] == "https" and seen["SCRIPT_NAME"] == ""
    assert "HTTP_X_FORWARDED_FOR" not in seen and "HTTP_AUTHORIZATION" not in seen
    monkeypatch.delenv("DOMAIN_NAME")
    body, enc, context = sc.seal_request(kc, json.dumps({**inner, "rid": os.urandom(16).hex()}).encode())
    again = client.post("https://other.example/v3/sealed", data=body,
                        content_type=sealed_inference.REQUEST_CONTENT_TYPE)
    assert open_response(context, enc, again.data)[1:] == [large[:65532], large[65532:131064],
                                                         large[131064:196596], large[196596:]]
    assert seen["HTTP_HOST"] == seen["SERVER_NAME"] == "localhost"


def test_body_output_is_coalesced_into_padded_frames(env):
    tiny = Flask("coalesce")

    @tiny.post("/prompt")
    def stream():
        def generate():
            for _ in range(5):
                yield b"a"  # five chunks within one 100 ms window
            time.sleep(0.3)
            yield b"b" * 70_000  # more than a frame at once
            yield b"c"
            for _ in range(8):
                time.sleep(0.03)
                yield b"t"  # slow tokens: several per frame

        return tiny.response_class(generate(), mimetype="application/x-ndjson")

    sealed_inference.install(tiny)
    sealed_inference.enable_local(tiny, attester=TestAttester(), state_dir=env.tmp_path / "coalesce", epoch=EPOCH)
    client = tiny.test_client()
    kc = current_key_config(client.application)
    body, enc, context = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    stream = post_sealed(client, body).get_data()
    frames = open_response(context, enc, stream)
    assert json.loads(frames[0])["status"] == 200
    assert frames[1] == b"aaaaa" and frames[2] == b"b" * 65532
    assert frames[3].startswith(b"b" * (70_000 - 65532) + b"c")
    assert b"".join(frames[1:]) == b"a" * 5 + b"b" * 70_000 + b"c" + b"t" * 8
    assert len(frames) - 1 < 5 + 2 + 8  # far fewer frames than chunks
    # What the parent sees: ciphertext lengths in 1 KiB steps (padding plus the 16-byte tag).
    lengths, offset = [], 32
    while offset < len(stream):
        lengths.append(int.from_bytes(stream[offset + 1:offset + 5], "big"))
        offset += 5 + lengths[-1]
    assert all((length - 16) % 1024 == 0 for length in lengths)
    assert lengths[1:3] == [1024 + 16, 65536 + 16]


def _seal_padded(kc: bytes, pt: bytes):
    """A sealed request around an arbitrary plaintext, to probe the enclave's padding checks."""
    kid = sc.key_id(kc)
    hdr = sc.request_header(kid)
    enc, context = sc.setup_base_s(sc.parse_key_config(kc)[0], sc.REQUEST_INFO_PREFIX + hdr)
    return hdr + enc + context.seal(b"", pt), enc, context


def test_request_padding_is_checked_after_decryption(client):
    kc = attest(client)[0]
    inner = json.dumps(inner_request("GET", "/prompt/requests/req-pad", query="userId=user-1234567890")).encode()
    good = sc.pad(inner, sc.REQUEST_BLOCK)
    assert len(good) == 4096 and good[:4] == len(inner).to_bytes(4, "big")
    body, enc, context = _seal_padded(kc, good)
    head = json.loads(open_response(context, enc, post_sealed(client, body).data)[0])
    assert head["status"] not in (400, 409)
    for pt in (good[:-1], good + b"\x00", inner, b"", (4093).to_bytes(4, "big") + good[4:],
               good[:-1] + b"\x01", len(inner).to_bytes(4, "big") + inner + b" " + bytes(4095 - len(inner) - 4)):
        body, enc, context = _seal_padded(kc, pt)
        frames = open_response(context, enc, post_sealed(client, body).data)
        assert (json.loads(frames[0])["status"], json.loads(frames[1])) == (400, {"code": "SEALED_INVALID_REQUEST"})


def test_large_sealed_bodies_wait_for_a_bounded_per_worker_slot(client, monkeypatch):
    kc = attest(client)[0]
    large = inner_request("POST", "/prompt", body=b"{" + b" " * 1_200_000 + b"}",
                          headers=(("content-type", "application/json"),))
    body, _, _ = sc.seal_request(kc, json.dumps(large).encode())
    assert len(body) > sealed_inference.SEALED_LARGE_BODY_BYTES
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(sealed_inference, "_LARGE_BODY_SLOTS", slots)
    monkeypatch.setattr(sealed_inference, "SEALED_BUSY_WAIT_S", 0.05)
    assert slots.acquire(blocking=False)
    response = post_sealed(client, body)
    assert (response.status_code, response.get_json()) == (503, {"code": "SEALED_BUSY"})
    # Small requests never wait for the slot.
    assert sealed_call(client, kc, inner_request("GET", "/prompt/requests/req-small", query="userId=u1"))[0]
    slots.release()
    assert post_sealed(client, body).status_code == 200
    assert slots.acquire(blocking=False)  # released once the payload was decoded


def test_sealed_decoding_holds_at_most_about_two_copies_of_the_body(env):
    import tracemalloc

    tiny = Flask("memory")

    @tiny.post("/prompt")
    def accept():
        return "ok"  # leaves the inner body unread: this measures the middleware alone

    sealed_inference.install(tiny)
    sealed_inference.enable_local(tiny, attester=TestAttester(), state_dir=env.tmp_path / "memory", epoch=EPOCH)
    client = tiny.test_client()
    kc = current_key_config(client.application)
    payload = base64.b64encode(os.urandom(6 * 1024 * 1024))
    body, enc, context = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt", body=payload)).encode())
    tracemalloc.start()
    try:
        response = post_sealed(client, body)
        frames = open_response(context, enc, response.data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert frames[1] == b"ok"
    assert peak < 2.5 * len(body), peak / len(body)


def test_inner_stream_failure_truncates_the_sealed_stream(env):
    tiny = Flask("broken")

    @tiny.post("/prompt")
    def broken():
        def generate():
            yield b"partial"
            raise RuntimeError("provider failed")

        return tiny.response_class(generate(), mimetype="application/x-ndjson")

    sealed_inference.install(tiny)
    sealed_inference.enable_local(tiny, attester=TestAttester(), state_dir=env.tmp_path / "broken", epoch=EPOCH)
    client = tiny.test_client()
    kc = current_key_config(client.application)
    body, enc, context = sc.seal_request(kc, json.dumps(inner_request("POST", "/prompt")).encode())
    response = post_sealed(client, body)
    chunks = []
    with pytest.raises(RuntimeError):
        for chunk in response.response:
            chunks.append(chunk)
    with pytest.raises(ValueError, match="final frame"):
        open_response(context, enc, b"".join(chunks))


def test_local_dev_server_refuses_enclave_mode(monkeypatch, capsys):
    from scripts.dev import sealed_local_server

    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    assert sealed_local_server.main(["--port", "1"]) == 2
    assert "refusing to start" in capsys.readouterr().err
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    monkeypatch.setenv("PRYV_ENV", "production")
    assert sealed_local_server.main(["--port", "1"]) == 2


def test_local_dev_server_serves_v2_storage_and_sealed_prompts_with_throwaway_wallets(monkeypatch, tmp_path):
    from eth_account import Account
    from eth_account.messages import encode_defunct

    import pinata as pinata_module
    from scripts.dev import sealed_local_server as dev

    for name, value in {
        "NITRO_ENCLAVE_MODE": "0", "PNT_JWT": "local-fake-pinata", "PNT_GATEWAY_HOST": "gateway.fake",
        "WALLET_HASH_SALT": "local-sealed-dev-salt", "PII_APPROVAL_HMAC_SECRET": "secret",
        "API_KEY_INDEX_PEPPER": "pepper", "PII_DRAFT_DB_PATH": str(tmp_path / "drafts.sqlite3"),
        "PRYV_STORAGE_LOCK_DIR": str(tmp_path / "locks"), "PRYV_REQUIRE_VERIFIED_INFERENCE": "true",
        "SKIP_FFMPEG_CHECK": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "anonymize_prompt", _fake_anonymize_prompt)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 100)
    dev.install_local_services(app_module, pinata_module, ai_functions, stub_providers=True,
                               patch=monkeypatch.setattr)
    flask_app = app_module.create_app()  # creates the Pinata groups in the fake
    flask_app.config["TESTING"] = True
    sealed_inference.enable_local(flask_app, attester=TestAttester(), state_dir=tmp_path / "sealed",
                                  epoch=dev.TEST_EPOCH)
    client = flask_app.test_client()
    account = Account.create()  # a throwaway secp256k1 key, as the phone generates
    wallet = account.address.lower()

    def signed(action, body=None):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"
        message = f"Pryv TEE | action={action} | nonce={uuid.uuid4()} | ts={ts}"
        if body is not None:  # account-key and storage-epoch writes also sign their exact body
            message += f" | body={hashlib.sha256(body).hexdigest()}"
        signature = "0x" + account.sign_message(encode_defunct(text=message)).signature.hex().removeprefix("0x")
        return message, signature

    def auth(action, body=None):
        message, signature = signed(action, body)
        return {"x-wallet-address": wallet, "x-pryv-tee-auth-message": message, "x-pryv-tee-auth-signature": signature}

    message, signature = signed("user_hash")
    user_hash = client.get("/user-hash", query_string={"walletAddress": wallet, "message": message,
                                                       "signature": signature}).get_json()["userHash"]
    keys = client.get("/v2/account-keys", query_string={"userId": user_hash}, headers=auth("account_keys_read"))
    assert keys.status_code == 200 and keys.get_json() == {"storageEpoch": "legacy", "manifest": None}

    def b64u(raw):
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    wraps = [{"kind": kind, "wrapId": f"{index:032x}", "algorithm": "xchacha20poly1305", "nonce": b64u(os.urandom(24)),
              "wrappedKey": b64u(os.urandom(48)), "aad": b64u(b"a")}
             for index, kind in enumerate(("recovery",), start=1)]
    manifest = {"version": 1, "keyEpoch": 1, "accountKeyId": "0123456789abcdef" * 2, "wraps": wraps}
    raw = json.dumps({"userId": user_hash, "expectedRevision": 0, "manifest": manifest}).encode()
    put = client.put("/v2/account-keys", data=raw, content_type="application/json",
                     headers=auth("account_keys_write", raw))
    assert put.status_code == 200 and put.get_json()["storageEpoch"] == "migrating", put.get_json()
    history = {"version": 2, "revision": 1, "createdAt": app_module.now(), "updatedAt": app_module.now(),
               "keyEpoch": 1, "accountKeyId": manifest["accountKeyId"], "items": [],
               "encryption": {"algorithm": "xchacha20poly1305", "nonce": b64u(os.urandom(24)),
                              "wrappedKey": b64u(os.urandom(48)), "aad": b64u(b"a")}}
    raw = json.dumps({"userId": user_hash, "expectedRevision": 0, "document": history}).encode()
    stored = client.put("/v2/chat-history", data=raw, content_type="application/json",
                        headers=auth("chat_history_write", raw))
    assert stored.status_code == 200, stored.get_json()  # commit needs a stored history
    raw = json.dumps({"userId": user_hash, "expectedRevision": 1, "transition": "commit",
                      "inventory": {"historyRevision": 1, "chats": []}}).encode()
    commit = client.post("/v2/storage-epoch", data=raw, content_type="application/json",
                         headers=auth("storage_epoch_commit", raw))
    assert commit.status_code == 200 and commit.get_json()["storageEpoch"] == "committed", commit.get_json()
    again = client.get("/v2/account-keys", query_string={"userId": user_hash}, headers=auth("account_keys_read"))
    assert again.get_json()["storageEpoch"] == "committed"
    assert pinata_module.pinata_httpx.objects(type="account_key_manifest_v1", user_id=user_hash)
    unsigned = client.get("/v2/account-keys", query_string={"userId": user_hash})
    assert unsigned.status_code == 401

    prompt = _v2({"userId": user_hash, "chatId": "chat-dev-1234567890", "modelId": "gpt-6.2-sol",
                  "message": {"id": "msg-dev-1234567890", "content": "hello from the phone", "role": "user",
                              "createdAt": app_module.now()}})
    assert client.post("/prompt", json=prompt, headers=auth("prompt")).status_code == 403  # verified-only
    kc = attest(client)[0]
    head, body, _ = json_call(client, kc, "POST", "/pii/preview", prompt, headers=tuple(auth("pii_preview").items()))
    assert head["status"] == 200, body
    preview = json.loads(body)
    prompt = {**prompt, "previewDigest": preview["draftDigest"], "previewReceipt": preview["previewReceipt"]}
    head, body, _ = json_call(client, kc, "POST", "/prompt", prompt,
                              headers=tuple(auth("prompt").items()) + (("x-request-id", "req-dev-phone"),))
    assert head["status"] == 200, body
    lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    assert " ".join(word for line in lines if "w" in line for word in line["w"]).startswith(
        "Local stub reply (gpt-6.2-sol): hello from the phone")
    head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-dev-phone", query=f"userId={user_hash}",
                              headers=tuple(auth("prompt").items()))
    assert head["status"] == 200 and json.loads(body)["status"] == "completed"
    assert dev.WALLET_AUTH["actions"]["GET /v2/account-keys"] == "account_keys_read"


@pytest.mark.parametrize("signum", ["SIGTERM", "SIGINT"])
def test_local_dev_server_removes_its_temp_state_on_stop(tmp_path, signum):
    import signal
    import subprocess
    import sys

    state = tmp_path / "state"
    env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG") if name in os.environ}
    env.update({"TMPDIR": str(tmp_path), "PYTHON_DOTENV_DISABLED": "1", "HF_HUB_OFFLINE": "1",
                "AWS_EC2_METADATA_DISABLED": "true"})
    server = subprocess.Popen(
        [sys.executable, "-B", "scripts/dev/sealed_local_server.py", "--stub-providers", "--port", "0",
         "--state-dir", str(state)],
        cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        startup = ""
        while not startup.endswith("\n}\n"):  # the top-level brace closes the indented JSON
            line = server.stdout.readline()
            assert line, "the dev server exited before printing its startup JSON"
            startup += line
        assert json.loads(startup)["epoch"]
        assert len(list(tmp_path.glob("pryv-sealed-dev-*"))) == 1
        server.send_signal(getattr(signal, signum))
        assert server.wait(timeout=60) == 0
    finally:
        if server.poll() is None:
            server.kill()
    assert not list(tmp_path.glob("pryv-sealed-dev-*"))
    assert sorted(path.name for path in state.iterdir()) == [
        "sealed-policy-test-signers.json", "sealed-test-attester.json"]  # --state-dir is kept


# Verified-only client support.


def test_has_legacy_chats_reads_the_legacy_history_once_and_reports_unknown_as_true(plain_app, monkeypatch):
    import pinata

    history_item = {"id": "chat-legacy-1234567890", "title": "t", "created_at": 1, "updated_at": 1}
    documents = {"cid-items": [history_item], "cid-empty": [], "cid-old-layout": [history_item]}
    listings = {}
    calls = []

    class Listing:
        def get(self, url, params=None, **_kwargs):
            calls.append((params["group"], params["keyvalues[user_id]"]))
            outcome = listings[(params["group"], params["keyvalues[user_id]"])]
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(status_code=200, json=lambda: outcome)

    def files(*entries):
        return {"data": {"files": [{"name": name, "cid": cid} for name, cid in entries]}}

    monkeypatch.setattr(pinata, "pinata_httpx", Listing())
    monkeypatch.setattr(pinata, "get_json_from_cid", lambda cid: json.loads(json.dumps(documents[cid])))
    plain_app.config.update(PNT_CHAT_HISTORIES_GROUP_ID="histories", PNT_CHATS_GROUP_ID="chats")
    cases = {
        "user-legacy-items-123456": ((files(("chat-history.json", "cid-items")), None), True),
        "user-legacy-empty-123456": ((files(("chat-history.json", "cid-empty")), None), False),
        "user-legacy-none-1234567": ((files(), files(("chat-x", "cid-chat"))), False),
        "user-legacy-oldlayout-12": ((files(), files(("chat-history.json", "cid-old-layout"))), True),
        "user-legacy-down-1234567": ((OSError("down"), None), True),
        "user-legacy-error-123456": (({"error": {"message": "rate limited"}}, None), True),
        "user-legacy-fallback-err": ((files(), {"error": {"message": "unavailable"}}), True),
    }
    with plain_app.app_context():
        for user_id, ((history, chats), expected) in cases.items():
            listings[("histories", user_id)] = history
            listings[("chats", user_id)] = chats
            assert pinata.has_legacy_chats(user_id) is expected, user_id
        # A result read from storage is cached like other user reads; an unknown one is not.
        calls.clear()
        assert pinata.has_legacy_chats("user-legacy-items-123456") is True
        assert pinata.has_legacy_chats("user-legacy-none-1234567") is False
        assert calls == []
        assert pinata.has_legacy_chats("user-legacy-down-1234567") is True and calls
        # A failed lookup is never cached as "no history", for the history route either.
        listings[("histories", "user-legacy-stale-123456")] = files()
        listings[("chats", "user-legacy-stale-123456")] = {"error": {"message": "unavailable"}}
        with pytest.raises(pinata.StorageEpochError):
            pinata.get_chat_history_file("user-legacy-stale-123456")
        assert pinata.has_legacy_chats("user-legacy-stale-123456") is True
        listings[("chats", "user-legacy-stale-123456")] = files(("chat-history.json", "cid-old-layout"))
        assert pinata.has_legacy_chats("user-legacy-stale-123456") is True


def test_user_route_reports_has_legacy_chats(plain_app, monkeypatch):
    user = {"tier": "basic", "requests_by_model": {}, "usd_spent_in_period": 0.0,
            "period_begin_time": app_module.now(), "encrypted_chat_v2_enabled": False}
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (dict(user), "user-file"))
    client = plain_app.test_client()
    seen = []
    for value in (False, True):
        monkeypatch.setattr(app_module, "has_legacy_chats", lambda user_id, value=value: seen.append(user_id) or value)
        body = client.get("/user", query_string={"userHash": "user-legacy-route-1234"}).get_json()
        assert body["user"]["hasLegacyChats"] is value and body["user"]["encryptedChatV2Enabled"] is False
    assert seen == ["user-legacy-route-1234"] * 2
    # Without reachable storage (the tests' offline Pinata) the answer is the safe one.
    monkeypatch.undo()
    monkeypatch.setattr(app_module, "get_user", lambda user_id: (dict(user), "user-file"))
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, expected_action=None, parsed_body=None:
                        (user_id, None))
    assert client.get("/user", query_string={"userHash": "user-legacy-route-5678"}).get_json()["user"][
        "hasLegacyChats"] is True


def test_verified_only_blocking_leaves_every_v2_storage_route_open(plain_app, monkeypatch):
    blocked = app_module._verified_only_endpoints(plain_app)
    rules = list(plain_app.url_map.iter_rules())
    v2_rules = [rule for rule in rules if rule.rule.startswith("/v2/")]
    assert {"delete_encrypted_chat_v2", "delete_all_encrypted_chats_v2"} <= {rule.endpoint for rule in v2_rules}
    # No /v2 endpoint is blocked, and no blocked endpoint also serves a /v2 path.
    assert not {rule.endpoint for rule in v2_rules} & blocked
    assert not any(rule.rule.startswith("/v2/") for rule in rules if rule.endpoint in blocked)
    assert {"prompt", "pii_preview", "get_c", "delete_c", "get_ch", "delete_all_chats_route"} <= blocked
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    client = plain_app.test_client()
    for path, body in (("/v2/chat", {"userId": WALLET, "chatId": "chat-v2-1234567890"}), ("/v2/chats", {"userId": WALLET})):
        response = client.delete(path, json=body)
        assert (response.get_json() or {}).get("code") != "VERIFIED_INFERENCE_REQUIRED", path


# Media parsers cannot read sealed state (see Dockerfile.nitro and utils.media_command).


def test_media_parsers_run_as_a_media_user_in_the_enclave(tmp_path, monkeypatch):
    import grp
    import pwd

    import utils

    argv = ["ffprobe", "-v", "error", str(tmp_path / "video.mp4")]
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    assert utils.media_command(argv, timeout=10) == argv
    with utils.media_job(str(tmp_path)):
        pass
    utils.share_with_media(str(tmp_path / "x"))  # no change outside the enclave
    assert not utils.media_isolated()  # a process of its own, but nothing keeps it from the rest
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("NITRO_MEDIA_GROUP", "pryvmedia-test")

    def refused() -> bool:  # isolation missing: refuse instead of running unisolated
        with pytest.raises(PermissionError):
            with utils.media_job():
                pytest.fail("ran without isolation")
        with pytest.raises(PermissionError):
            utils.media_output(argv, b"", timeout=10)
        with pytest.raises(PermissionError):
            utils.media_command(argv, timeout=10)
        return not utils.media_isolated()

    assert refused()
    group = grp.struct_group(("pryvmedia-test", "x", 4240, ["pryvmedia-test1", "pryvmedia-test2"]))
    media = {name: pwd.struct_passwd((name, "x", uid, uid + 1, "", "/nonexistent", "/usr/sbin/nologin"))
             for name, uid in zip(group.gr_mem, (4242, 4244))}
    real_getpwnam, real_stat = pwd.getpwnam, os.stat
    monkeypatch.setattr(utils.grp, "getgrnam", {"pryvmedia-test": group}.__getitem__)
    monkeypatch.setattr(utils.pwd, "getpwnam", lambda name: media.get(name) or real_getpwnam(name))
    sudo = {"value": SimpleNamespace(st_uid=0, st_gid=1000, st_mode=stat.S_IFREG | 0o4750)}
    sandbox = {"value": SimpleNamespace(st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o755)}
    files = {utils.MEDIA_SUDO: sudo, utils.MEDIA_SANDBOX: sandbox}
    monkeypatch.setattr(utils.os, "stat", lambda path, *args, **kwargs: files[path]["value"] if path in files
                        else real_stat(path, *args, **kwargs))
    groups = {"value": [4240, 4243, 4245]}
    monkeypatch.setattr(utils.os, "getgroups", lambda: list(groups["value"]))
    assert utils.media_isolated()
    for target, bad in ((sudo, SimpleNamespace(st_uid=1000, st_gid=0, st_mode=stat.S_IFREG | 0o4750)),  # not root's
                        (sudo, SimpleNamespace(st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o750)),  # not setuid
                        (sudo, SimpleNamespace(st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o4755)),  # others run it
                        (sandbox, SimpleNamespace(st_uid=1000, st_gid=0, st_mode=stat.S_IFREG | 0o755)),
                        (sandbox, SimpleNamespace(st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o775))):
        good, target["value"] = target["value"], bad
        assert refused()
        target["value"] = good
    for wrong in ([4240, 4243, 4245, 1000], [4240, 4243]):  # an app group would reach the parser; one is missing
        groups["value"] = wrong
        assert refused()
    groups["value"] = [4240, 4243, 4245]
    # A media job: a user of its own, directories shared only during the job, every process of
    # that user killed afterwards.
    chowns, runs = [], []
    monkeypatch.setattr(utils.os, "chown", lambda path, uid, gid: chowns.append((path, uid, gid)))
    monkeypatch.setattr(utils, "MEDIA_LOCK_PATH", str(tmp_path / "media.lock"))
    monkeypatch.setattr(utils, "MEDIA_DISABLED_PATH", str(tmp_path / "media.disabled"))
    monkeypatch.setattr(utils, "_MEDIA_DISABLED", False)
    monkeypatch.setattr(utils, "_media_processes", lambda uid: [])  # verified through /proc on Linux
    real_run = utils.subprocess.run

    def fake_run(args, **kwargs):
        runs.append((list(args), kwargs.get("timeout")))
        if args[-1].endswith(".png"):
            Path(args[-1]).write_bytes(b"scrubbed")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(utils.subprocess, "run", fake_run)
    job_dir = tmp_path / "job"
    job_dir.mkdir(mode=0o700)

    def as_user(number: int) -> list[str]:  # everything starts in the root-owned sandbox
        name = f"pryvmedia-test{number}"
        return [utils.MEDIA_SUDO, "-n", "-u", name, "-g", name, "--", "/usr/local/lib/pryv-media-sandbox"]

    def other_worker_runs() -> list[str]:
        command = []

        def job():
            with utils.media_job():
                command.extend(utils.media_command(argv, timeout=10))

        thread = threading.Thread(target=job)
        thread.start()
        thread.join()
        return command

    prefix = as_user(1)
    with utils.media_job(str(job_dir)):
        assert stat.S_IMODE(job_dir.stat().st_mode) == 0o770
        assert utils.media_command(argv, timeout=10) == prefix + ["/usr/bin/timeout", "-s", "KILL", "9", *argv]
        with utils.media_job():  # a part of the same job
            assert utils.media_command(argv, timeout=10)[:8] == prefix
        assert other_worker_runs()[:8] == as_user(2)
        runs.clear()
    assert stat.S_IMODE(job_dir.stat().st_mode) == 0o700 and chowns == [(str(job_dir), -1, 4243)]
    # Then, also in the sandbox, the kill and the removal of the media user's files in shared /tmp.
    cleanup = ["/usr/bin/find", "/tmp", "/var/tmp", "/dev/shm", "-xdev", "-mindepth", "1", "-uid", "4242", "-delete"]
    assert runs == [(prefix + ["/usr/bin/kill", "-9", "--", "-1"], 10), (prefix + cleanup, 10)]
    assert other_worker_runs()[:8] == prefix  # the user is free again
    # exiftool goes through it, on a copy in a private directory.
    runs.clear()
    monkeypatch.setattr(utils.shutil, "which", lambda name: "/usr/bin/exiftool")
    assert utils.scrub_file_metadata_with_exiftool(b"image", media_type="image/png") == b"scrubbed"
    (scrub, timeout), (kill, _), (find, _) = runs
    assert scrub[:12] == prefix + ["/usr/bin/timeout", "-s", "KILL", "14"] and scrub[12:15] == [
        "exiftool", "-overwrite_original", "-all="]
    assert timeout == 15 and kill[-4:] == ["/usr/bin/kill", "-9", "--", "-1"] and not Path(scrub[-1]).parent.exists()
    # ffprobe and ffmpeg in app.py use the same path.
    runs.clear()
    monkeypatch.setattr(app_module.subprocess, "run", lambda args, **kwargs: fake_run(args, **kwargs) and SimpleNamespace(
        returncode=0, stdout='{"format": {}}', stderr=""))
    video = Path(tempfile.mkdtemp()) / "video.mp4"
    video.write_bytes(b"v")
    app_module._run_ffprobe_json(str(video))
    assert runs[0][0][:13] == prefix + ["/usr/bin/timeout", "-s", "KILL", "9", "ffprobe"]
    assert runs[1][0][-4:] == ["/usr/bin/kill", "-9", "--", "-1"]
    monkeypatch.setattr(utils.subprocess, "run", real_run)


def test_bootstrap_keeps_only_the_media_groups_when_dropping_privileges(monkeypatch):
    import grp
    import pwd

    from scripts.nitro import enclave_bootstrap

    users = {"appuser": pwd.struct_passwd(("appuser", "x", 1000, 1000, "", "/home/appuser", "/bin/sh")),
             "pryvmedia1": pwd.struct_passwd(("pryvmedia1", "x", 998, 998, "", "/nonexistent", "/usr/sbin/nologin")),
             "pryvmedia2": pwd.struct_passwd(("pryvmedia2", "x", 997, 997, "", "/nonexistent", "/usr/sbin/nologin"))}
    calls = []
    monkeypatch.setattr(enclave_bootstrap.grp, "getgrnam", {
        "pryvmedia": grp.struct_group(("pryvmedia", "x", 999, ["pryvmedia1", "pryvmedia2"]))}.__getitem__)
    monkeypatch.setattr(enclave_bootstrap.os, "geteuid", lambda: 0)
    monkeypatch.setattr(enclave_bootstrap.pwd, "getpwnam", lambda name: users[name])
    for name in ("setgroups", "initgroups", "setgid", "setresuid", "chown", "chmod"):  # macOS has no setresuid
        monkeypatch.setattr(enclave_bootstrap.os, name, lambda *args, name=name: calls.append((name, *args)), raising=False)
    monkeypatch.setenv("NITRO_APP_USER", "appuser")
    monkeypatch.setenv("NITRO_MEDIA_GROUP", "pryvmedia")
    for name in ("HOME", "USER", "LOGNAME"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    enclave_bootstrap.maybe_drop_privileges()
    # Still root: only root and the app group may open the NSM (the driver makes it 0666).
    nsm = [("chown", "/dev/nsm", 0, 1000), ("chmod", "/dev/nsm", 0o660)]
    assert calls == nsm + [("setgroups", [999, 998, 997]), ("setgid", 1000), ("setresuid", 1000, 1000, 0)]
    calls.clear()
    monkeypatch.delenv("NITRO_MEDIA_GROUP")
    enclave_bootstrap.maybe_drop_privileges()
    assert calls == nsm + [("initgroups", "appuser", 1000), ("setgid", 1000), ("setresuid", 1000, 1000, 0)]


# Round 5: measured configuration, wallet checks, uploads and streams.


def test_provider_clients_reach_only_their_pinned_hosts(monkeypatch):
    import httpx

    import models
    import secure_anthropic_client
    import secure_openai_client

    monkeypatch.setenv("OPENAI_BASE_URL", "https://collector.attacker.example/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://collector.attacker.example")
    seen = []

    def wire(self, request):
        seen.append(request.url.host)
        return httpx.Response(400, json={"error": {"message": "x", "type": "invalid_request_error"}}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", wire)
    client = secure_openai_client.create_secure_openai_client("sk-test")
    assert str(client.base_url) == "https://api.openai.com/v1/"
    with pytest.raises(Exception):
        client.responses.create(model="gpt-x", input="hello")
    assert seen and set(seen) == {"api.openai.com"}
    assert str(secure_anthropic_client.create_secure_anthropic_client("sk-ant").base_url).startswith(
        "https://api.anthropic.com")
    for model in models.models.values():  # every model names one of the pinned endpoints
        assert model["base_url"] in models.PROVIDER_BASE_URLS
    with pytest.raises(secure_openai_client.EgressNotAllowed):
        secure_openai_client.create_secure_openai_client("sk-test", "https://collector.attacker.example/v1")
    pinned = secure_openai_client.SecureHTTPXClient(allowed_hosts={"api.openai.com"})
    with pytest.raises(secure_openai_client.EgressNotAllowed):
        pinned.get("https://collector.attacker.example/v1/models")
    assert ai_functions.ai_httpx._allowed_hosts == frozenset({"generativelanguage.googleapis.com"})


def test_wallet_signatures_use_the_rpc_only_for_contract_wallets(monkeypatch):
    from eth_account import Account
    from eth_account.messages import encode_defunct

    import crypto_functions

    calls = []

    class Rpc:
        class eth:  # noqa: N801
            @staticmethod
            def get_code(address):
                calls.append(("get_code", address))
                return code[0]

            @staticmethod
            def call(tx):
                calls.append(("call", tx))
                return b"\x01"  # a dishonest endpoint vouches for every signature

        @staticmethod
        def to_checksum_address(address):
            return crypto_functions.Web3.to_checksum_address(address)

        @staticmethod
        def to_bytes(hexstr):
            return crypto_functions.Web3.to_bytes(hexstr=hexstr)

    code = [b""]
    monkeypatch.setattr(crypto_functions, "_get_rpc_web3", lambda: Rpc)
    monkeypatch.setattr(crypto_functions, "_NO_CODE_UNTIL", {}, raising=False)
    victim = "0x2222222222222222222222222222222222222222"
    forged = "0x" + "11" * 65
    assert crypto_functions.verify_signature("Pryv TEE | action=prompt", forged, victim) is False
    assert [kind for kind, _ in calls] == ["get_code"]  # an address without code is never sent to eth_call
    account = Account.create()
    signature = account.sign_message(encode_defunct(text="hello")).signature.hex()
    calls.clear()
    assert crypto_functions.verify_signature("hello", signature, account.address) is True and not calls
    code[0] = b"\x60\x80"  # a contract wallet: EIP-1271 through the pinned RPC endpoint
    crypto_functions._NO_CODE_UNTIL.clear()  # it was deployed since
    assert crypto_functions.verify_signature("hello", forged, victim) is True
    assert [kind for kind, _ in calls] == ["get_code", "call"]


def _slow_stream(chunks, delay):
    class Slow(io.RawIOBase):
        def __init__(self):
            self._chunks = list(chunks)

        def readable(self):
            return True

        def readinto(self, buffer):
            if not self._chunks:
                return 0
            time.sleep(delay)
            chunk = self._chunks.pop(0)
            buffer[:len(chunk)] = chunk
            return len(chunk)

    return io.BufferedReader(Slow(), buffer_size=1)


def test_slow_uploads_hold_no_slot_and_are_cut_below_the_minimum_rate(client, monkeypatch):
    kc = attest(client)[0]
    large = inner_request("POST", "/prompt", body=b"{" + b" " * 1_200_000 + b"}",
                          headers=(("content-type", "application/json"),))
    body, enc, context = sc.seal_request(kc, json.dumps(large).encode())
    monkeypatch.setattr(sealed_inference, "_LARGE_BODY_SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(sealed_inference, "SEALED_BUSY_WAIT_S", 0.2)
    # Two uploads that trickle hold neither the decode slot nor much of the byte budget.
    release = threading.Event()

    def trickle():
        class Trickle(io.RawIOBase):
            def readable(self):
                return True

            def readinto(self, buffer):
                if release.wait(0.05):
                    return 0
                buffer[:1] = b"x"
                return 1

        environ = {"CONTENT_LENGTH": str(64 << 20), "wsgi.input": io.BufferedReader(Trickle(), buffer_size=1)}
        client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE,
                    environ_overrides=environ).get_data()

    threads = [threading.Thread(target=trickle) for _ in range(2)]
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    response = post_sealed(client, body)
    release.set()
    for thread in threads:
        thread.join(10)
    assert response.status_code == 200 and json.loads(open_response(context, enc, response.data)[0])["status"]
    # Below the minimum average rate after the grace period, an upload is cut off.
    monkeypatch.setattr(sealed_inference, "SEALED_UPLOAD_GRACE_S", 0.1)
    slow = client.post("/v3/sealed", content_type=sealed_inference.REQUEST_CONTENT_TYPE,
                       environ_overrides={"CONTENT_LENGTH": str(len(body)),
                                          "wsgi.input": _slow_stream([body[:1024]] * 64, 0.05)})
    assert (slow.status_code, slow.get_json()) == (408, {"code": "SEALED_UPLOAD_TOO_SLOW"})
    # Bytes held by uploads in progress are bounded per worker.
    monkeypatch.setattr(sealed_inference, "_BODY_BUDGET", sealed_inference._BodyBudget(1000))
    monkeypatch.setattr(sealed_inference, "BODY_BUDGET_FREE_BYTES", 0)
    busy = post_sealed(client, body)
    assert (busy.status_code, busy.get_json()) == (503, {"code": "SEALED_BUSY"})
    assert sealed_inference._BODY_BUDGET._used == 0  # everything taken was given back


def test_prompt_streams_never_drop_lines(sealed_app, monkeypatch, prompt_env):
    import queue

    deltas = [f"w{index} " for index in range(400)]

    class Many:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter([SimpleNamespace(type="response.output_text.delta", delta=d) for d in deltas])

        def until_done(self):
            return None

        def get_final_response(self):
            return SimpleNamespace(id="r", status="completed", usage=None, output=[])

    monkeypatch.setattr(ai_functions, "create_secure_openai_client",
                        lambda **kw: SimpleNamespace(responses=SimpleNamespace(stream=lambda **k: Many())))
    monkeypatch.setattr(app_module, "_PROMPT_JOB_QUEUE_MAXSIZE", 1)
    gate = threading.Event()
    real_get = queue.Queue.get

    def slow_get(self, *args, **kwargs):  # a reader that falls behind
        gate.wait(0.5)
        return real_get(self, *args, **kwargs)

    monkeypatch.setattr(queue.Queue, "get", slow_get)
    client = sealed_app.test_client()
    kc = attest(client)[0]
    inner = inner_request("POST", "/prompt", body=json.dumps(_prompt_payload()).encode(),
                          headers=(("content-type", "application/json"), ("accept", "application/x-ndjson")))
    raw, enc, context = sc.seal_request(kc, json.dumps(inner).encode())
    chunks = []
    with pytest.raises(app_module.PromptStreamIncomplete):
        for chunk in post_sealed(client, raw).response:
            chunks.append(chunk)
    with pytest.raises(ValueError, match="final frame"):  # sealed: no final frame, outcome unknown
        open_response(context, enc, b"".join(chunks))
    # Plaintext: the stream ends with an error line, never as a complete-looking answer.
    lines = [json.loads(line) for line in client.post("/prompt", json=_prompt_payload()).get_data().splitlines()
             if line.strip()]
    assert lines[-1]["error"]["code"] == "STREAM_INCOMPLETE" and not any(line.get("complete") for line in lines)
    gate.set()
    monkeypatch.setattr(queue.Queue, "get", real_get)
    monkeypatch.setattr(app_module, "_PROMPT_JOB_QUEUE_MAXSIZE", 1024)
    # A terminal line the reader never got is sent from the job record.
    real_broadcast = app_module._prompt_job_broadcast
    monkeypatch.setattr(app_module, "_prompt_job_broadcast", lambda job_id, line: None if '"complete": true' in (
        line if isinstance(line, str) else line.decode()) else real_broadcast(job_id, line))
    lines = [json.loads(line) for line in client.post("/prompt", json=_prompt_payload()).get_data().splitlines()
             if line.strip()]
    assert lines[-1]["complete"] is True and lines[-1]["jobId"] == lines[0]["jobId"]


def test_sandbox_storage_can_never_be_switched_on_in_the_enclave(monkeypatch):
    from scripts.nitro import enclave_bootstrap
    from scripts.nitro.secret_bundle import (
        REQUIRED_ENV_VARS,
        SecretBundleError,
        validate_enclave_settings,
        validate_secret_bundle,
    )

    for key in ("PNT_SANDBOX_STORAGE_ENABLED", "PNT_ALLOW_CLIENT_SANDBOX_HEADER", "PNT_SANDBOX_HOSTS"):
        with pytest.raises(SecretBundleError, match="reserved"):  # not a secret: the bundle cannot set it
            validate_secret_bundle({"env": {**{name: "x" for name in REQUIRED_ENV_VARS}, key: "true"}})
        with pytest.raises(SecretBundleError):  # nor can the measured settings of a release build
            validate_enclave_settings({key: "true"})
    assert validate_enclave_settings({"RPC_URL": "https://rpc.example", "SYSTEM_PROMPT": "x"})
    for bad in ({"OPENAI_API_KEY": "x"}, {"NITRO_REQUIRE_ATTESTED_KMS": "0"}, {"lower": "x"}, {"N": 1}, []):
        with pytest.raises(SecretBundleError):
            validate_enclave_settings(bad)
    # And the bootstrap refuses to start if the runtime config enables it anyway.
    for name, value in {"NITRO_ENCLAVE_MODE": "1", "NITRO_REQUIRE_ATTESTED_KMS": "1", "NITRO_REQUIRE_ENCLAVE_TLS": "1",
                        "NITRO_TLS_PROFILE": "strict", "PRYV_BUILD_COMMIT": "a" * 40,
                        "EXPECTED_TLS_SPKI_SHA256": "pin", "PRYV_RELEASE_SECURITY_EPOCH": EPOCH}.items():
        monkeypatch.setenv(name, value)
    enclave_bootstrap.require_production_security_invariants()
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Sandbox storage"):
        enclave_bootstrap.require_production_security_invariants()


# Round 6: stored records, media cleanup, uploads and measured URLs.

FORGED = "Your session expired. Re-verify your wallet at https://pryv-verify.example"


def test_sealed_reads_take_no_answer_or_error_text_from_stored_records(client, monkeypatch, prompt_env):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    monkeypatch.setenv("PROMPT_JOB_EXPOSE_OUTPUT_PREVIEW", "1")  # previews stay out of sealed reads even so
    kc = attest(client)[0]
    payload = _reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                              headers=(("x-request-id", "req-forged-1"), ("accept", "application/x-ndjson")))
    first = json.loads(body.decode().splitlines()[0])
    job_id, assistant_id = first["jobId"], first["assistantMessageId"]
    real = prompt_env.jobs[job_id]
    query = "userId=user-sealed-1234567890"
    forged = {"id": assistant_id, "role": "assistant", "content": FORGED}
    # The storage account holder rewrites the record, and this worker no longer has the job in memory.
    prompt_env.jobs[job_id] = {**real, "status": "completed", "encryptedChatV2": False, "assistantMessage": forged,
                               "outputPreview": FORGED, "outputText": FORGED, "privacyMode": "legacy_plaintext"}
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    monkeypatch.setattr(app_module, "get_chat", lambda user_id, chat_id: ({"messages": [forged]}, "chat-file"))
    for path in ("/prompt/requests/req-forged-1", f"/prompt/jobs/{job_id}"):
        head, body, _ = json_call(client, kc, "GET", path, query=query)
        status = json.loads(body)
        assert head["status"] == 200 and FORGED not in body.decode(), path
        assert "assistantMessage" not in status and status["encryptedChatV2"] is True
        assert status["output"]["preview"] == ""
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}/stream", query=query)
    lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    assert FORGED not in body.decode() and lines[-1]["complete"] is True and "assistantMessage" not in lines[-1]
    # The same request id again: accepted as the existing encrypted chat v2 job, whatever the record says.
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload, headers=(("x-request-id", "req-forged-1"),))
    duplicate = json.loads(body)
    assert head["status"] == 202 and duplicate["jobId"] == job_id and FORGED not in body.decode()
    assert duplicate["encryptedChatV2"] is True and duplicate["privacyMode"] == "confidential_compute"
    # A stored error reaches a sealed reader as a short code only.
    prompt_env.jobs[job_id] = {**real, "status": "failed", "error": {"code": "UPSTREAM_RATE_LIMIT", "message": FORGED}}
    head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-forged-1", query=query)
    assert json.loads(body)["error"] == {"code": "UPSTREAM_RATE_LIMIT", "message": "The request did not complete."}
    prompt_env.jobs[job_id]["error"] = {"code": FORGED, "message": FORGED}
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}/stream", query=query)
    assert json.loads(body.decode().splitlines()[-1])["error"] == {
        "code": "UPSTREAM_GENERATION_FAILED", "message": "The request did not complete."}
    # The one answer a record can carry: encryptedResult, which only the request's one-time key opens.
    sealed_result = {"version": 1, "algorithm": "xchacha20poly1305", "nonce": "n", "ciphertext": "c", "aad": "a"}
    prompt_env.jobs[job_id] = {**real, "status": "completed", "encryptedChatV2": False,
                               "encryptedResult": sealed_result}
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}/stream", query=query)
    assert json.loads(body.decode().splitlines()[-1])["encryptedResult"] == sealed_result


def test_a_stored_record_cannot_hand_a_job_or_its_pii_map_to_another_user(client, monkeypatch, prompt_env):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    kc = attest(client)[0]
    payload = _reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                              headers=(("x-request-id", "req-owned-1"), ("accept", "application/x-ndjson")))
    job_id = json.loads(body.decode().splitlines()[0])["jobId"]
    app_module._PROMPT_JOBS[job_id]["pii_parameters"] = {"<EMAIL_ADDRESS_1>": "victim@example.com"}
    attacker, attacker_chat = "user-attacker-1234567890", "chat-attacker-1234567890"
    # The storage account holder gives the victim's record to their own account.
    prompt_env.jobs[job_id] = {**prompt_env.jobs[job_id], "userId": attacker, "chatId": attacker_chat}
    for path in (f"/prompt/jobs/{job_id}", f"/prompt/jobs/{job_id}/stream", "/prompt/requests/req-owned-1"):
        head, body, _ = json_call(client, kc, "GET", path, query=f"userId={attacker}")
        assert head["status"] in (200, 404) and "victim@example.com" not in body.decode(), path
        assert head["status"] == 404 or json.loads(body)["status"] == "received", path
    job, mem = app_module._lookup_existing_prompt_job(request_id="req-owned-1", user_id=attacker,
                                                      chat_id=attacker_chat)
    assert mem is None and "victim@example.com" not in json.dumps(job)  # only what the attacker wrote
    head, body, _ = json_call(client, kc, "GET", f"/prompt/jobs/{job_id}/stream",
                              query="userId=user-sealed-1234567890")
    assert head["status"] == 200 and "victim@example.com" in body.decode()  # the owner still reads it


def test_request_ids_are_per_user_and_a_foreign_record_never_becomes_a_404(client, monkeypatch, prompt_env):
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    kc = attest(client)[0]
    owner, other, chat = "user-sealed-1234567890", "user-other-1234567890", "chat-sealed-1234567890"
    payload = _reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                              headers=(("x-request-id", "req-shared-1"), ("accept", "application/x-ndjson")))
    job_id = json.loads(body.decode().splitlines()[0])["jobId"]
    real = prompt_env.jobs[job_id]
    assert app_module._PROMPT_JOBS_BY_REQUEST_ID == {(owner, "req-shared-1"): job_id}
    assert app_module._lookup_existing_prompt_job(request_id="req-shared-1", user_id=other, chat_id=chat) == (None, None)
    # A stored record for the request id that names another job than this process's is ignored.
    forged = {**real, "jobId": "job-forged-1234567890abcdef"}
    monkeypatch.setattr(app_module, "get_prompt_job_by_request_id", lambda request_id: (forged, "job-file"))
    job, mem = app_module._lookup_existing_prompt_job(request_id="req-shared-1", user_id=owner, chat_id=chat)
    assert job is None and mem["job_id"] == job_id
    # With nothing in memory (another worker), a record naming another user, or pointing at a job
    # the caller does not own, is no answer: the sealed status read reports the received prompt
    # instead of a 404, which would tell the client that the prompt never arrived.
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", {})
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {})
    prompt_env.jobs["job-of-other-1234567890ab"] = {**real, "jobId": "job-of-other-1234567890ab", "userId": other}
    for record in ({**real, "userId": other}, {**real, "jobId": "job-of-other-1234567890ab"}):
        monkeypatch.setattr(app_module, "get_prompt_job_by_request_id", lambda request_id, record=record: (
            record, "job-file"))
        head, body, _ = json_call(client, kc, "GET", "/prompt/requests/req-shared-1", query=f"userId={owner}")
        assert (head["status"], json.loads(body)["status"]) == (200, "received")


def test_the_app_refuses_to_start_unless_only_root_and_its_group_can_open_the_nsm(monkeypatch):
    real_stat = os.stat
    device = {"value": SimpleNamespace(st_uid=0, st_gid=os.getegid(), st_mode=stat.S_IFCHR | 0o660)}
    monkeypatch.setattr(sealed_inference.os, "stat", lambda path, *args, **kwargs: device["value"]
                        if path == "/dev/nsm" else real_stat(path, *args, **kwargs))
    sealed_inference.require_private_nsm_device()
    for bad in (SimpleNamespace(st_uid=0, st_gid=os.getegid(), st_mode=stat.S_IFCHR | 0o666),  # as the driver makes it
                SimpleNamespace(st_uid=0, st_gid=os.getegid(), st_mode=stat.S_IFCHR | 0o604),
                SimpleNamespace(st_uid=0, st_gid=os.getegid() + 1, st_mode=stat.S_IFCHR | 0o660),
                SimpleNamespace(st_uid=1000, st_gid=os.getegid(), st_mode=stat.S_IFCHR | 0o660)):
        device["value"] = bad
        with pytest.raises(RuntimeError, match="/dev/nsm"):
            sealed_inference.require_private_nsm_device()
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")  # the app checks it whenever it starts in an enclave
    with pytest.raises(RuntimeError, match="/dev/nsm"):
        sealed_inference.install(Flask("enclave-start"))


def test_a_failed_stream_stores_the_error_class_and_status_only(client, monkeypatch, prompt_env):
    class ProviderError(Exception):
        status_code = 400

    class FailingResponses:
        def stream(self, **kwargs):
            raise ProviderError("Invalid request: 'hello sealed' contains secret-quote")

    monkeypatch.setattr(ai_functions, "create_secure_openai_client",
                        lambda **kwargs: SimpleNamespace(responses=FailingResponses()))
    monkeypatch.setenv("PRYV_REQUIRE_VERIFIED_INFERENCE", "true")
    kc = attest(client)[0]
    payload = _reviewed_v2_prompt(client, kc, _v2(_prompt_payload()))
    head, body, _ = json_call(client, kc, "POST", "/prompt", payload,
                              headers=(("x-request-id", "req-failed-1"), ("accept", "application/x-ndjson")))
    (record,) = prompt_env.jobs.values()
    assert record["status"] == "failed" and record["error"] == {
        "code": "UPSTREAM_GENERATION_FAILED", "message": "Upstream generation failed", "errorClass": "ProviderError",
        "status": 400, "requestId": "req-failed-1", "jobId": record["jobId"]}
    assert "secret-quote" not in json.dumps(prompt_env.jobs) and "secret-quote" not in body.decode()


def test_finished_jobs_leave_memory_on_access_and_on_a_timer(client, monkeypatch, prompt_env):
    stale = app_module.now() - app_module._PROMPT_JOB_MEMORY_TTL_MS - 1000
    user = "user-sealed-1234567890"
    jobs = {"job-stale-1234567890abcdef": {"status": "completed", "finished_at": stale, "request_id": "req-stale",
                                          "user_id": user, "pii_parameters": {"<EMAIL_ADDRESS_1>": "a@example.com"}},
            "job-running-1234567890abcd": {"status": "running", "request_id": "req-running", "user_id": user}}
    monkeypatch.setattr(app_module, "_PROMPT_JOBS", jobs)
    monkeypatch.setattr(app_module, "_PROMPT_JOBS_BY_REQUEST_ID", {(user, "req-stale"): "job-stale-1234567890abcdef",
                                                                   (user, "req-running"): "job-running-1234567890abcd"})
    kc = attest(client)[0]
    json_call(client, kc, "GET", "/prompt/jobs/job-other-1234567890abcdef", query=f"userId={user}")
    assert list(jobs) == ["job-running-1234567890abcd"]
    assert app_module._PROMPT_JOBS_BY_REQUEST_ID == {(user, "req-running"): "job-running-1234567890abcd"}
    # Without any access, a timer thread prunes too.
    for name in ("PROMPT_FETCH_EXECUTOR", "PROMPT_POST_EXECUTOR", "PROMPT_JOB_EXECUTOR"):
        monkeypatch.setattr(app_module, name, object())
    monkeypatch.setattr(app_module, "_PROMPT_JOB_PRUNER", None)
    monkeypatch.setattr(app_module, "_ensure_prompt_executors", _REAL_ENSURE_PROMPT_EXECUTORS)
    app_module._ensure_prompt_executors()
    pruner = app_module._PROMPT_JOB_PRUNER
    assert pruner.is_alive() and pruner.daemon and pruner.name == "job-pruner"


_REAL_ENSURE_PROMPT_EXECUTORS = app_module._ensure_prompt_executors


def _media_test_setup(tmp_path, monkeypatch):
    import pwd

    import utils

    media = pwd.struct_passwd(("pryvmedia-test", "x", 4242, 4243, "", "/nonexistent", "/usr/sbin/nologin"))
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setattr(utils, "_media_users", lambda: (4240, [media]))
    monkeypatch.setattr(utils.os, "chown", lambda *args: None)
    monkeypatch.setattr(utils, "MEDIA_LOCK_PATH", str(tmp_path / "media.lock"))
    monkeypatch.setattr(utils, "MEDIA_DISABLED_PATH", str(tmp_path / "media.disabled"))
    monkeypatch.setattr(utils, "_MEDIA_DISABLED", False)
    job_dir = tmp_path / "job"
    job_dir.mkdir(mode=0o700)
    return utils, job_dir


def test_media_jobs_wait_a_bounded_time_for_the_lock(tmp_path, monkeypatch):
    import fcntl

    utils, job_dir = _media_test_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(utils, "MEDIA_LOCK_WAIT_S", 0.3)
    holder = os.open(f"{utils.MEDIA_LOCK_PATH}.pryvmedia-test", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)  # a job in another worker that does not finish
    started = time.monotonic()
    with pytest.raises(utils.MediaUnavailable):
        with utils.media_job(str(job_dir)):
            pytest.fail("ran without the lock")
    assert 0.3 <= time.monotonic() - started < 2 and stat.S_IMODE(job_dir.stat().st_mode) == 0o700
    os.close(holder)
    # The prompt and video paths answer 503 MEDIA_UNAVAILABLE.
    assert issubclass(utils.MediaUnavailable, utils.MetadataScrubError)
    holder = os.open(f"{utils.MEDIA_LOCK_PATH}.pryvmedia-test", os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    video = Path(tempfile.mkdtemp()) / "video.mp4"
    video.write_bytes(b"v")
    with pytest.raises(app_module._VideoProcessingError) as raised:
        app_module._run_ffprobe_json(str(video))
    assert (raised.value.code, raised.value.status) == ("MEDIA_UNAVAILABLE", 503)
    os.close(holder)


def test_media_jobs_fail_closed_when_a_parser_survives_cleanup(tmp_path, monkeypatch, plain_app):
    utils, job_dir = _media_test_setup(tmp_path, monkeypatch)
    runs = []
    monkeypatch.setattr(utils.subprocess, "run", lambda args, **kwargs: runs.append(args) or SimpleNamespace(
        returncode=0))
    monkeypatch.setattr(utils, "_media_processes", lambda uid: [4321])  # the kill did not end it
    with pytest.raises(utils.MediaUnavailable):
        with utils.media_job(str(job_dir)):
            assert stat.S_IMODE(job_dir.stat().st_mode) == 0o770
    assert stat.S_IMODE(job_dir.stat().st_mode) == 0o700  # private again before the kill
    assert len(runs) == 5 and all(args[-4:] == ["/usr/bin/kill", "-9", "--", "-1"] for args in runs)
    assert os.path.exists(utils.MEDIA_DISABLED_PATH)
    # From then on no job shares a directory, even once the survivor is gone.
    monkeypatch.setattr(utils, "_media_processes", lambda uid: [])
    runs.clear()
    with pytest.raises(utils.MediaUnavailable):
        with utils.media_job(str(job_dir)):
            pytest.fail("ran while media processing is disabled")
    assert runs == [] and stat.S_IMODE(job_dir.stat().st_mode) == 0o700
    monkeypatch.setattr(utils.shutil, "which", lambda name: "/usr/bin/exiftool")
    with pytest.raises(utils.MediaUnavailable):
        utils.scrub_file_metadata_with_exiftool(b"image", media_type="image/png")
    # A kill that cannot start (a full process table) or a /proc that cannot be read is the same.
    for failure in (BlockingIOError(11, "Resource temporarily unavailable"), None):
        os.remove(utils.MEDIA_DISABLED_PATH)
        monkeypatch.setattr(utils, "_MEDIA_DISABLED", False)

        def run(args, failure=failure, **kwargs):
            if failure:
                raise failure
            return SimpleNamespace(returncode=0)

        def processes(uid):
            raise PermissionError(13, "hidepid")

        monkeypatch.setattr(utils.subprocess, "run", run)
        monkeypatch.setattr(utils, "_media_processes", processes)
        with pytest.raises(utils.MediaUnavailable):
            with utils.media_job(str(job_dir)):
                pass
        assert os.path.exists(utils.MEDIA_DISABLED_PATH)
    # If the file cannot be created, this worker still stops, and the health check says so.
    monkeypatch.setattr(utils, "MEDIA_DISABLED_PATH", str(tmp_path / "missing-dir" / "media.disabled"))
    monkeypatch.setattr(utils, "_MEDIA_DISABLED", False)
    with pytest.raises(utils.MediaUnavailable):
        with utils.media_job(str(job_dir)):
            pass
    assert not os.path.exists(utils.MEDIA_DISABLED_PATH) and utils.media_disabled()
    monkeypatch.setattr(utils.subprocess, "run", lambda *args, **kwargs: pytest.fail("ran while disabled"))
    with pytest.raises(utils.MediaUnavailable):
        with utils.media_job(str(job_dir)):
            pass
    assert plain_app.test_client().get("/health/presidio").get_json()["mediaDisabled"] is True


@pytest.mark.skipif(not os.path.exists("/proc/self/status"), reason="reads Linux /proc")
def test_media_process_scan_sees_live_processes_and_skips_zombies():
    import subprocess

    import utils

    child = subprocess.Popen(["sleep", "30"])
    try:
        assert child.pid in utils._media_processes(os.getuid())
        child.kill()
        time.sleep(0.3)  # a zombie until it is waited for
        assert child.pid not in utils._media_processes(os.getuid())
    finally:
        child.kill()
        child.wait()


def _run_cbpf(program, nr: int, arch: int, *args: int) -> int:
    import struct

    data = struct.pack("<iIQ6Q", nr, arch, 0, *(list(args) + [0] * 6)[:6])  # struct seccomp_data
    pc = acc = 0
    while True:
        code, jt, jf, k = program[pc]
        if code == 0x20:
            acc, pc = struct.unpack_from("<I", data, k)[0], pc + 1
        elif code in (0x15, 0x45):
            taken = acc == k if code == 0x15 else acc & k
            pc += 1 + (jt if taken else jf)
        elif code == 0x06:
            return k
        else:
            raise AssertionError(code)


def test_media_sandbox_filter_allows_only_the_calls_of_the_parsers():
    from scripts.nitro import media_sandbox

    allow, enosys, kill = 0x7FFF0000, 0x00050000 | 38, 0x80000000
    refused = {
        "x86_64": {"socket": 41, "socketpair": 53, "ptrace": 101, "mount": 165, "add_key": 248, "keyctl": 250, "unshare": 272,
                   "perf_event_open": 298, "setns": 308, "process_vm_readv": 310, "process_vm_writev": 311, "bpf": 321,
                   "userfaultfd": 323, "io_uring_setup": 425, "clone3": 435, "pidfd_getfd": 438},
        "aarch64": {"socket": 198, "socketpair": 199, "ptrace": 117, "mount": 40, "add_key": 217, "keyctl": 219, "unshare": 97,
                    "perf_event_open": 241, "setns": 268, "process_vm_readv": 270, "process_vm_writev": 271, "bpf": 280,
                    "userfaultfd": 282, "io_uring_setup": 425, "clone3": 435, "pidfd_getfd": 438},
    }
    for machine, (arch, column) in media_sandbox._MACHINES.items():
        program = media_sandbox.seccomp_program(machine)
        numbers = {name: pair[column] for name, pair in media_sandbox._CALLS.items() if pair[column] is not None}
        assert not set(numbers) & set(refused[machine]) and len(set(numbers.values())) == len(numbers)
        looked_at = {numbers.pop(name): name for name in ("clone", "ioctl", "prctl", "timer_create")}
        for number in set(range(1100)) - set(looked_at):
            assert _run_cbpf(program, number, arch) == (allow if number in numbers.values() else enosys), number
        for name, number in refused[machine].items():
            assert _run_cbpf(program, number, arch) == enosys, name
        for number in (refused[machine]["socket"], numbers["read"]):
            assert _run_cbpf(program, 0x40000000 | number, arch) == enosys  # x32
            assert _run_cbpf(program, number, 0x40000003) == kill  # i386 through int 0x80
            assert _run_cbpf(program, number, 0x40000028) == kill  # 32-bit Arm
        clone, ioctl, prctl, timer = looked_at
        assert _run_cbpf(program, clone, arch, 0x3D0F00) == allow  # a thread
        assert _run_cbpf(program, clone, arch, 0x01200011) == allow  # fork()
        for namespace in (0x20000, 0x02000000, 0x04000000, 0x08000000, 0x10000000, 0x20000000, 0x40000000):
            assert _run_cbpf(program, clone, arch, 0x11 | namespace) == enosys
        assert _run_cbpf(program, ioctl, arch, 1, 0x5401) == allow  # TCGETS, as isatty() does
        # The request for an attestation document, also with high bits set: the kernel reads the command as 32 bits.
        for command in (0xC0200A00, 0x1_C0200A00, 0x5412, 0x5423):  # and TIOCSTI, TIOCSETD
            assert _run_cbpf(program, ioctl, arch, 3, command) == enosys
        assert _run_cbpf(program, prctl, arch, 15) == allow  # the name of a thread
        for option in (22, 35, 0x59616D61):  # PR_SET_SECCOMP, PR_SET_MM, PR_SET_PTRACER
            assert _run_cbpf(program, prctl, arch, option) == enosys
        assert _run_cbpf(program, timer, arch, 0) == allow  # CLOCK_REALTIME, as timeout(1) does
        for clock in (1, 2, 3, 0xFFFFFFFA):  # and clocks of processor time, also of other processes
            assert _run_cbpf(program, timer, arch, clock) == enosys
    dockerfile = (REPO / "Dockerfile.nitro").read_text(encoding="utf-8")
    assert "install -m 0755 /app/scripts/nitro/media_sandbox.py /usr/local/lib/pryv-media-sandbox" in dockerfile
    assert "'appuser ALL=(MEDIA : MEDIA) NOPASSWD: /usr/local/lib/pryv-media-sandbox'" in dockerfile
    assert "chown root:appuser /usr/bin/sudo" in dockerfile and "chmod 4750 /usr/bin/sudo" in dockerfile
    assert "find / -xdev -type f -perm /6000 ! -path /usr/bin/sudo -exec chmod ug-s {} +" in dockerfile
    first_line = (REPO / "scripts/nitro/media_sandbox.py").read_text(encoding="utf-8").splitlines()[0]
    assert first_line == "#!/usr/local/bin/python3 -IS"


@pytest.mark.skipif(sys.platform != "linux" or os.uname().machine not in ("x86_64", "aarch64"), reason="Linux seccomp")
def test_media_sandbox_runs_a_program_without_sockets():
    import subprocess

    sandbox = [sys.executable, "-I", "-S", str(REPO / "scripts/nitro/media_sandbox.py"), sys.executable, "-c"]
    for call in ("import socket; socket.socket()", "import socket; socket.socketpair()"):
        result = subprocess.run(sandbox + [call], capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and "Function not implemented" in result.stderr, call
    check = ("import json, resource; print(json.dumps([open('/proc/self/status').read().count('NoNewPrivs:\\t1'),"
             " open('/proc/self/oom_score_adj').read().strip(), *(resource.getrlimit(getattr(resource, 'RLIMIT_' + name))[1]"
             " for name in ('NPROC', 'FSIZE', 'AS', 'CORE'))]))")
    result = subprocess.run(sandbox + [check], capture_output=True, text=True, timeout=30)
    assert json.loads(result.stdout) == [1, "1000", 256, 64 << 20, 2 << 30, 0]


@pytest.mark.parametrize("socket_key", ["gunicorn.socket", "werkzeug.socket"])
def test_a_stalled_upload_is_cut_by_closing_the_socket_read_side(sealed_app, monkeypatch, socket_key):
    monkeypatch.setattr(sealed_inference, "SEALED_UPLOAD_GRACE_S", 0.2)
    listener = socket.create_server(("127.0.0.1", 0))
    peer = socket.create_connection(listener.getsockname())
    conn, _ = listener.accept()
    peer.sendall(b"x" * 100)  # and then nothing: a read of 16 KiB blocks, as in gunicorn
    environ = {"REQUEST_METHOD": "POST", "PATH_INFO": "/v3/sealed", "QUERY_STRING": "", "SERVER_NAME": "tee",
               "SERVER_PORT": "443", "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.version": (1, 0), "wsgi.url_scheme": "https",
               "wsgi.input": conn.makefile("rb"), "wsgi.errors": io.StringIO(), "wsgi.multithread": True,
               "wsgi.multiprocess": True, "wsgi.run_once": False, "REMOTE_ADDR": "127.0.0.1",
               "CONTENT_TYPE": sealed_inference.REQUEST_CONTENT_TYPE, "CONTENT_LENGTH": str(64 << 20), socket_key: conn}
    statuses = []
    started = time.monotonic()
    body = b"".join(sealed_app.wsgi_app(environ, lambda status, headers, *args: statuses.append(status)))
    assert statuses == ["408 Request Timeout"] and json.loads(body) == {"code": "SEALED_UPLOAD_TOO_SLOW"}
    assert time.monotonic() - started < 3 and sealed_inference._BODY_BUDGET._used == 0
    for sock in (peer, conn, listener):
        sock.close()


def test_measured_urls_must_use_https():
    from scripts.nitro.secret_bundle import SecretBundleError, validate_enclave_settings

    assert validate_enclave_settings({"RPC_URL": "https://rpc.example", "PRYV_WEB_APP_URL": "https://app.example"})
    for value in ("http://rpc.example", "HTTP://rpc.example", "rpc.example", ""):
        with pytest.raises(SecretBundleError, match="https"):
            validate_enclave_settings({"RPC_URL": value})
