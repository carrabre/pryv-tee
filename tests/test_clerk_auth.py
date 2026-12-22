import json
import time
import uuid
from datetime import datetime, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from eth_account import Account
from eth_account.messages import encode_defunct

import clerk_auth
import wallet_auth
from crypto_functions import verify_signature

ISSUER = "https://test.clerk.accounts.dev"
SUBJECT = "user_2abc"


@pytest.fixture(scope="module")
def instance_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def clerk_env(monkeypatch, instance_key, tmp_path):
    pem = instance_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setenv("CLERK_ISSUER", ISSUER)
    monkeypatch.setenv("CLERK_JWT_PUBLIC_KEY", pem.decode())
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("RPC_URL", raising=False)


def make_token(key, devices, *, drop=(), **overrides):
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": SUBJECT, "iat": now, "nbf": now - 10, "exp": now + 60, "pryv_dk": devices}
    claims.update(overrides)
    return jwt.encode({k: v for k, v in claims.items() if k not in drop}, key, algorithm="RS256")


def sign(device, message, token):
    return "0x" + device.sign_message(encode_defunct(text=message)).signature.hex().removeprefix("0x") + "." + token


ADDRESS = clerk_auth.account_address(ISSUER, SUBJECT)


def test_address_matches_the_mobile_client():
    # The same vector is pinned in pryv-app __tests__/clerkAuth.test.ts.
    assert ADDRESS == "0xfdfba4df3f205b694772536c8cdcf85a9c86c034"


def test_accepts_an_enrolled_device_and_nothing_else(instance_key):
    device, other = Account.create(), Account.create()
    token = make_token(instance_key, [other.address, device.address])
    good = sign(device, "hello", token)
    assert verify_signature("hello", good, ADDRESS)
    assert verify_signature("hello", good, ADDRESS.upper().replace("0X", "0x"))
    assert not verify_signature("tampered", good, ADDRESS)
    assert not verify_signature("hello", good, device.address)
    assert not verify_signature("hello", good, clerk_auth.account_address(ISSUER, "user_other"))
    # A stolen token with a key the user never enrolled.
    assert not verify_signature("hello", sign(Account.create(), "hello", token), ADDRESS)
    # A device signature without the token, and a token without the signature.
    assert not verify_signature("hello", good.split(".")[0], ADDRESS)
    assert not verify_signature("hello", "." + token, ADDRESS)


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": 1},
        {"exp": int(time.time()) - 1000},
        {"iss": "https://evil.clerk.accounts.dev"},
        {"sub": "user_other"},
        {"sts": "pending"},
        {"pryv_dk": None},
        {"pryv_dk": "{{user.unsafe_metadata.pryv_devices}}"},
        {"nbf": int(time.time()) + 4000},
        {"drop": ("exp",)},
        {"drop": ("sub",)},
        {"drop": ("pryv_dk",)},
    ],
)
def test_rejects_bad_claims(instance_key, overrides):
    device = Account.create()
    overrides = dict(overrides)
    drop = overrides.pop("drop", ())
    token = make_token(instance_key, [device.address], drop=drop, **overrides)
    assert not verify_signature("hello", sign(device, "hello", token), ADDRESS)


def test_rejects_other_keys_and_algorithms(instance_key, monkeypatch):
    device = Account.create()
    forged = make_token(rsa.generate_private_key(public_exponent=65537, key_size=2048), [device.address])
    assert not verify_signature("hello", sign(device, "hello", forged), ADDRESS)
    now = int(time.time())
    claims = {"iss": ISSUER, "sub": SUBJECT, "iat": now, "exp": now + 60, "pryv_dk": [device.address]}
    for token in (
        jwt.encode(claims, None, algorithm="none") + "AA",
        jwt.encode(claims, "x" * 64, algorithm="HS256"),
    ):
        assert not verify_signature("hello", sign(device, "hello", token), ADDRESS)
    good = sign(device, "hello", make_token(instance_key, [device.address]))
    assert verify_signature("hello", good, ADDRESS)
    monkeypatch.delenv("CLERK_JWT_PUBLIC_KEY")
    assert not verify_signature("hello", good, ADDRESS)


def test_the_signed_message_rules_still_apply(instance_key):
    device = Account.create()
    token = make_token(instance_key, [device.address])
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    message = f"Pryv TEE | action=prompt | nonce={uuid.uuid4()} | ts={ts}"
    fields = {"wallet_address": ADDRESS, "message": message, "signature": sign(device, message, token)}
    assert wallet_auth.verify_wallet_auth_message(**fields, expected_action="chat_read").code == "ACTION_MISMATCH"
    assert wallet_auth.verify_wallet_auth_message(**fields, expected_action="prompt").ok
    assert wallet_auth.verify_wallet_auth_message(**fields, expected_action="prompt").code == "NONCE_REPLAY"


def test_user_hash_takes_the_credential_in_headers(instance_key, monkeypatch):
    monkeypatch.setenv("WALLET_HASH_SALT", "test-salt")
    import app as app_module

    device = Account.create()
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    message = f"Pryv TEE | action=user_hash | nonce={uuid.uuid4()} | ts={ts}"
    headers = {
        "x-wallet-address": ADDRESS,
        "x-pryv-tee-auth-message": message,
        "x-pryv-tee-auth-signature": sign(device, message, make_token(instance_key, [device.address])),
    }
    response = app_module.create_app().test_client().get("/user-hash", headers=headers)
    assert response.status_code == 200, response.data
    assert app_module.salt_wallet_address(ADDRESS) in json.dumps(response.get_json())
