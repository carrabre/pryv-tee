from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.nitro import enclave_bootstrap
from scripts.nitro.secret_bundle import (
    SecretBundleError,
    materialize_secret_bundle,
    validate_secret_bundle,
)
from scripts.nitro.secret_envelope import (
    SecretEnvelopeError,
    decrypt_secret_bundle as decrypt_secret_envelope,
    encrypt_secret_bundle,
)
from scripts.nitro.verify_kms_key_policy import PolicyVerificationError, verify_policy
from scripts.nitro.verify_instance_role_policy import (
    RolePolicyVerificationError,
    verify_role_policy,
)
from scripts.nitro.verify_release_artifact import ReleaseVerificationError, validate_manifest
from scripts.nitro.verify_signing_key_policy import (
    SigningPolicyVerificationError,
    verify_signing_policy,
)


COMMIT = "a" * 40
SECURITY_EPOCH = "7" * 32
PCRS = {
    "PCR0": "1" * 96,
    "PCR1": "2" * 96,
    "PCR2": "3" * 96,
    "PCR8": "8" * 96,
}
RECIPIENT_KEY = "arn:aws:kms:us-east-1:123456789012:key/11111111-1111-1111-1111-111111111111"
SIGNING_KEY = "arn:aws:kms:us-east-1:123456789012:key/22222222-2222-2222-2222-222222222222"
ROLE_ARN = "arn:aws:iam::123456789012:role/pryv-enclave"
BUILD_ROLE_ARN = "arn:aws:iam::123456789012:role/pryv-isolated-builder"
TLS_PIN = "sha256//" + base64.b64encode(b"p" * 32).decode("ascii")


def _sha384(value: bytes) -> str:
    return hashlib.sha384(value).hexdigest()


def _manifest(eif_path: Path) -> dict:
    return {
        "schemaVersion": 2,
        "release": {"securityEpoch": SECURITY_EPOCH},
        "artifact": {
            "fileName": eif_path.name,
            "sha384": _sha384(eif_path.read_bytes()),
            "sizeBytes": eif_path.stat().st_size,
        },
        "source": {
            "repository": "https://example.test/pryv.git",
            "commit": COMMIT,
            "dirty": False,
        },
        "builder": {
            "identity": "release-workflow@refs/heads/main",
            "workflow": "https://ci.example.test/runs/1",
            "buildTimestamp": "2026-07-21T00:00:00Z",
            "baseImage": "python@sha256:" + "b" * 64,
            "imageId": "sha256:" + "a" * 64,
            "tlsRuntime": {"python": "3.12", "openssl": "OpenSSL 3.5.0"},
            "sbomSha384": "c" * 96,
            "kmstoolSha384": "e" * 96,
            "libnsmSha384": "f" * 96,
        },
        "kms": {
            "recipientKeyArn": RECIPIENT_KEY,
            "artifactSigningKeyArn": SIGNING_KEY,
            "artifactBuildRoleArn": BUILD_ROLE_ARN,
            "manifestSigningAlgorithm": "ECDSA_SHA_384",
            "signingCertificateSha384": "d" * 96,
        },
        "measurements": dict(PCRS),
        "transport": {
            "termination": "enclave",
            "tlsSpkiSha256": TLS_PIN,
            "profile": "compatibility",
            "preferredGroup": "X25519MLKEM768",
        },
    }


def _describe(*, signed: bool = True) -> dict:
    return {"IsSigned": signed, "Measurements": dict(PCRS), "DebugMode": False}


def _required_env() -> dict[str, str]:
    return {
        "PNT_GATEWAY_HOST": "https://pinata.example",
        "PNT_JWT": "pinata",
        "OPENAI_API_KEY": "openai",
        "XAI_API_KEY": "xai",
        "CLAUDE_API_KEY": "claude",
        "GOOGLE_API_KEY": "google",
        "STRIPE_SECRET_KEY": "stripe",
        "STRIPE_WEBHOOK_SECRET": "webhook",
        "STRIPE_PRICE_ID_BASIC": "basic",
        "STRIPE_PRICE_ID_PRO": "pro",
        "PLAN_MAX_USD_SPENT_FREE": "1",
        "PLAN_MAX_USD_SPENT_BASIC": "10",
        "PLAN_MAX_USD_SPENT_PRO": "100",
        "WALLET_HASH_SALT": "wallet",
        "PII_APPROVAL_HMAC_SECRET": "pii",
        "API_KEY_INDEX_PEPPER": "pepper",
    }


def _tls_bundle() -> dict:
    return {
        "env": _required_env(),
        "metadata": {
            "releaseSecurityEpoch": SECURITY_EPOCH,
            "sourceCommit": COMMIT,
            "tlsSpkiSha256": TLS_PIN,
        },
        "files": {
            "tls_certificate_chain": {
                "path": "tls/fullchain.pem",
                "encoding": "plain",
                "content": "certificate",
                "mode": "0600",
            },
            "tls_private_key": {
                "path": "tls/private-key.pem",
                "encoding": "plain",
                "content": "private-key",
                "mode": "0600",
            },
        },
    }


def test_signed_release_manifest_binds_digest_pcrs_and_tls_pin(tmp_path: Path) -> None:
    eif_path = tmp_path / "pryv-tee.eif"
    eif_path.write_bytes(b"immutable-eif")
    verified = validate_manifest(
        _manifest(eif_path),
        eif_path=eif_path,
        describe_eif=_describe(),
        expected_source_commit=COMMIT,
        expected_recipient_key_arn=RECIPIENT_KEY,
        expected_signing_key_arn=SIGNING_KEY,
        expected_build_role_arn=BUILD_ROLE_ARN,
    )
    assert verified["PCR0"] == PCRS["PCR0"]
    assert verified["tlsSpkiSha256"] == TLS_PIN
    assert verified["releaseSecurityEpoch"] == SECURITY_EPOCH
    assert verified["artifactBuildRoleArn"] == BUILD_ROLE_ARN


@pytest.mark.parametrize(
    "attack", ["artifact", "pcr", "unsigned", "debug", "parent_tls", "epoch", "missing_profile", "wrong_group", "old_schema"]
)
def test_release_verification_rejects_security_downgrades(tmp_path: Path, attack: str) -> None:
    eif_path = tmp_path / "pryv-tee.eif"
    eif_path.write_bytes(b"immutable-eif")
    manifest = _manifest(eif_path)
    described = _describe()
    if attack == "artifact":
        eif_path.write_bytes(b"tampered-eif")
    elif attack == "pcr":
        described["Measurements"]["PCR2"] = "9" * 96
    elif attack == "unsigned":
        described["IsSigned"] = False
    elif attack == "debug":
        described["DebugMode"] = True
    elif attack == "parent_tls":
        manifest["transport"]["termination"] = "parent"
    elif attack == "missing_profile":
        del manifest["transport"]["profile"]
    elif attack == "wrong_group":
        manifest["transport"]["preferredGroup"] = "X25519"
    elif attack == "old_schema":
        manifest["schemaVersion"] = 1
    else:
        manifest["release"]["securityEpoch"] = "not-an-epoch"
    with pytest.raises(ReleaseVerificationError):
        validate_manifest(manifest, eif_path=eif_path, describe_eif=described)


def test_release_verification_enforces_required_mldsa65_signer_and_tls_profile(tmp_path: Path) -> None:
    eif_path = tmp_path / "pryv-tee.eif"
    eif_path.write_bytes(b"immutable-eif")
    pq_key = "arn:aws:kms:us-east-1:123456789012:key/33333333-3333-3333-3333-333333333333"
    manifest = _manifest(eif_path)
    manifest["transport"]["profile"] = "strict"
    manifest["kms"]["pqManifestSigner"] = {
        "keyArn": pq_key,
        "keySpec": "ML_DSA_65",
        "algorithm": "ML_DSA_SHAKE_256",
    }

    validate_manifest(
        manifest,
        eif_path=eif_path,
        describe_eif=_describe(),
        expected_pq_signing_key_arn=pq_key,
        expected_tls_profile="strict",
    )

    # Downgrading TLS profile from strict -> compatibility must fail.
    compat_manifest = deepcopy(manifest)
    compat_manifest["transport"]["profile"] = "compatibility"
    with pytest.raises(ReleaseVerificationError, match="TLS profile"):
        validate_manifest(
            compat_manifest,
            eif_path=eif_path,
            describe_eif=_describe(),
            expected_pq_signing_key_arn=pq_key,
            expected_tls_profile="strict",
        )

    # Stripping the ML-DSA-65 secondary signer when required must fail.
    stripped = deepcopy(manifest)
    del stripped["kms"]["pqManifestSigner"]
    with pytest.raises(ReleaseVerificationError, match="ML-DSA-65"):
        validate_manifest(
            stripped,
            eif_path=eif_path,
            describe_eif=_describe(),
            expected_pq_signing_key_arn=pq_key,
            expected_tls_profile="strict",
        )

    # Swapping the ML-DSA-65 signer ARN or algorithm must fail.
    wrong_pq = deepcopy(manifest)
    wrong_pq["kms"]["pqManifestSigner"]["keyArn"] = (
        "arn:aws:kms:us-east-1:123456789012:key/44444444-4444-4444-4444-444444444444"
    )
    with pytest.raises(ReleaseVerificationError, match="ML-DSA-65"):
        validate_manifest(
            wrong_pq,
            eif_path=eif_path,
            describe_eif=_describe(),
            expected_pq_signing_key_arn=pq_key,
            expected_tls_profile="strict",
        )


def _strict_kms_policy() -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": ROLE_ARN},
                "Action": "kms:Decrypt",
                "Resource": "*",
                "Condition": {
                    "StringEqualsIgnoreCase": {
                        "kms:RecipientAttestation:ImageSha384": PCRS["PCR0"],
                        **{
                            f"kms:RecipientAttestation:{name}": value
                            for name, value in PCRS.items()
                        },
                    }
                },
            }
        ],
    }


def test_kms_policy_accepts_only_the_exact_attested_enclave() -> None:
    verify_policy(_strict_kms_policy(), enclave_role_arn=ROLE_ARN, pcrs=PCRS)


@pytest.mark.parametrize(
    "attack",
    [
        "broad_principal",
        "wildcard_action",
        "partial_wildcard",
        "not_action",
        "missing_pcr",
        "wrong_pcr",
        "create_grant",
        "extra_principal",
        "reencrypt",
    ],
)
def test_kms_policy_rejects_parent_usable_decrypt_paths(attack: str) -> None:
    policy = _strict_kms_policy()
    statement = policy["Statement"][0]
    if attack == "broad_principal":
        statement["Principal"] = {"AWS": "*"}
    elif attack == "wildcard_action":
        statement["Action"] = "kms:*"
    elif attack == "partial_wildcard":
        statement["Action"] = "kms:Decr*"
    elif attack == "not_action":
        statement.pop("Action")
        statement["NotAction"] = "kms:Encrypt"
    elif attack == "missing_pcr":
        del statement["Condition"]["StringEqualsIgnoreCase"]["kms:RecipientAttestation:PCR2"]
    elif attack == "wrong_pcr":
        statement["Condition"]["StringEqualsIgnoreCase"]["kms:RecipientAttestation:PCR0"] = "f" * 96
    elif attack == "create_grant":
        policy["Statement"].append(
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::123456789012:role/kms-admin"},
                "Action": "kms:CreateGrant",
                "Resource": "*",
            }
        )
    elif attack == "extra_principal":
        statement["Principal"]["Service"] = "lambda.amazonaws.com"
    else:
        policy["Statement"].append(
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::123456789012:role/rogue"},
                "Action": "kms:ReEncrypt*",
                "Resource": "*",
            }
        )
    with pytest.raises(PolicyVerificationError):
        verify_policy(policy, enclave_role_arn=ROLE_ARN, pcrs=PCRS)


def test_instance_credentials_are_limited_to_recipient_key_operations() -> None:
    policy = {
        "Version": "2012-10-17",
        "Statement": {
            "Effect": "Allow",
            "Action": ["kms:Decrypt", "kms:DescribeKey"],
            "Resource": RECIPIENT_KEY,
        },
    }
    verify_role_policy(policy, recipient_key_arn=RECIPIENT_KEY)

    for attack_policy in (
        {**policy, "Statement": {**policy["Statement"], "Action": "kms:*"}},
        {**policy, "Statement": {**policy["Statement"], "Resource": "*"}},
        {
            **policy,
            "Statement": [
                policy["Statement"],
                {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"},
            ],
        },
    ):
        with pytest.raises(RolePolicyVerificationError):
            verify_role_policy(attack_policy, recipient_key_arn=RECIPIENT_KEY)


def _strict_signing_policy() -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": BUILD_ROLE_ARN},
                "Action": ["kms:Sign", "kms:GetPublicKey", "kms:DescribeKey"],
                "Resource": "*",
            },
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::123456789012:role/pryv-deploy"},
                "Action": ["kms:Verify", "kms:GetPublicKey", "kms:DescribeKey"],
                "Resource": "*",
            },
        ],
    }


def test_signing_policy_accepts_only_the_isolated_build_role() -> None:
    verify_signing_policy(_strict_signing_policy(), build_role_arn=BUILD_ROLE_ARN)


@pytest.mark.parametrize(
    "attack", ["second_signer", "wildcard", "grant", "wrong_role", "extra_principal"]
)
def test_signing_policy_rejects_unapproved_signing_paths(attack: str) -> None:
    policy = _strict_signing_policy()
    if attack == "second_signer":
        policy["Statement"].append(
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::123456789012:role/rogue"},
                "Action": "kms:Sign",
                "Resource": "*",
            }
        )
    elif attack == "wildcard":
        policy["Statement"][1]["Action"] = "kms:*"
    elif attack == "grant":
        policy["Statement"].append(
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::123456789012:role/kms-admin"},
                "Action": "kms:CreateGrant",
                "Resource": "*",
            }
        )
    elif attack == "wrong_role":
        policy["Statement"][0]["Principal"] = {
            "AWS": "arn:aws:iam::123456789012:role/rogue"
        }
    else:
        policy["Statement"][0]["Principal"]["Service"] = "lambda.amazonaws.com"
    with pytest.raises(SigningPolicyVerificationError):
        verify_signing_policy(policy, build_role_arn=BUILD_ROLE_ARN)


def test_secret_envelope_round_trip_and_release_binding() -> None:
    data_key = b"k" * 32
    plaintext = json.dumps(_tls_bundle()).encode()
    envelope = encrypt_secret_bundle(
        plaintext,
        data_key=data_key,
        encrypted_data_key=b"opaque-kms-ciphertext",
        source_commit=COMMIT,
        tls_spki_pin=TLS_PIN,
        release_security_epoch=SECURITY_EPOCH,
    )
    assert decrypt_secret_envelope(
        envelope,
        data_key=data_key,
        expected_source_commit=COMMIT,
        expected_tls_spki_pin=TLS_PIN,
        expected_release_security_epoch=SECURITY_EPOCH,
    ) == plaintext

    tampered = deepcopy(envelope)
    ciphertext = bytearray(base64.b64decode(tampered["ciphertext"]))
    ciphertext[0] ^= 1
    tampered["ciphertext"] = base64.b64encode(ciphertext).decode()
    with pytest.raises(SecretEnvelopeError, match="authentication failed"):
        decrypt_secret_envelope(
            tampered,
            data_key=data_key,
            expected_source_commit=COMMIT,
            expected_tls_spki_pin=TLS_PIN,
            expected_release_security_epoch=SECURITY_EPOCH,
        )
    with pytest.raises(SecretEnvelopeError, match="source commit"):
        decrypt_secret_envelope(
            envelope,
            data_key=data_key,
            expected_source_commit="b" * 40,
            expected_tls_spki_pin=TLS_PIN,
            expected_release_security_epoch=SECURITY_EPOCH,
        )
    with pytest.raises(SecretEnvelopeError, match="security epoch"):
        decrypt_secret_envelope(
            envelope,
            data_key=data_key,
            expected_source_commit=COMMIT,
            expected_tls_spki_pin=TLS_PIN,
            expected_release_security_epoch="6" * 32,
        )


def test_enclave_tls_bundle_is_required_fixed_and_materialized_0600(tmp_path: Path) -> None:
    bundle = _tls_bundle()
    validate_secret_bundle(
        bundle,
        require_enclave_tls=True,
        expected_source_commit=COMMIT,
        expected_tls_spki_pin=TLS_PIN,
        expected_release_security_epoch=SECURITY_EPOCH,
    )
    env = materialize_secret_bundle(
        bundle,
        default_root=tmp_path,
        require_enclave_tls=True,
        expected_source_commit=COMMIT,
        expected_tls_spki_pin=TLS_PIN,
        expected_release_security_epoch=SECURITY_EPOCH,
    )
    key_path = Path(env["NITRO_TLS_KEY_PATH"])
    assert key_path.read_text() == "private-key"
    assert key_path.stat().st_mode & 0o777 == 0o600
    assert Path(env["NITRO_TLS_CERT_PATH"]).is_relative_to(tmp_path)


def test_secret_bundle_rejects_runtime_override_and_path_escape() -> None:
    reserved = _tls_bundle()
    reserved["env"]["NITRO_REQUIRE_ATTESTED_KMS"] = "0"
    with pytest.raises(SecretBundleError, match="reserved"):
        validate_secret_bundle(reserved)

    traversal = _tls_bundle()
    traversal["files"]["tls_private_key"]["path"] = "../../parent.key"
    with pytest.raises(SecretBundleError, match="relative"):
        validate_secret_bundle(traversal, require_enclave_tls=True)


@pytest.mark.parametrize(
    "key",
    [
        "APP_PORT",
        "PRYV_RELEASE_SECURITY_EPOCH",
        "PYTHONPATH",
        "GUNICORN_CMD_ARGS",
        "HTTPS_PROXY",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSLKEYLOGFILE",
        "AWS_CONFIG_FILE",
    ],
)
def test_secret_bundle_cannot_override_measured_runtime_or_tls_trust(key: str) -> None:
    bundle = _tls_bundle()
    bundle["env"][key] = "attacker-controlled"
    with pytest.raises(SecretBundleError, match="reserved"):
        validate_secret_bundle(bundle)


def test_enclave_outbound_proxy_is_immutable(monkeypatch) -> None:
    monkeypatch.setenv("PARENT_EGRESS_PROXY_PORT", "3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://attacker.invalid:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://attacker.invalid:8080")
    monkeypatch.setenv("https_proxy", "http://attacker.invalid:8080")
    monkeypatch.setenv("http_proxy", "http://attacker.invalid:8080")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")

    assert enclave_bootstrap.configure_outbound_proxy_env() == "http://127.0.0.1:3128"
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:3128"
    assert os.environ["NO_PROXY"] == "127.0.0.1,localhost"


def test_enclave_decrypt_uses_only_attested_kmstool(tmp_path: Path, monkeypatch) -> None:
    data_key = b"z" * 32
    plaintext = b'{"env": {}}'
    envelope = encrypt_secret_bundle(
        plaintext,
        data_key=data_key,
        encrypted_data_key=b"kms-ciphertext",
        source_commit=COMMIT,
        tls_spki_pin=TLS_PIN,
        release_security_epoch=SECURITY_EPOCH,
    )
    envelope_path = tmp_path / "envelope.json"
    envelope_path.write_text(json.dumps(envelope), encoding="utf-8")
    output_path = tmp_path / "plaintext.json"
    kmstool = tmp_path / "kmstool_enclave_cli"
    kmstool.write_bytes(b"\x7fELFfake")
    kmstool.chmod(0o700)

    monkeypatch.setenv("NITRO_REQUIRE_ATTESTED_KMS", "1")
    monkeypatch.setenv("PRYV_BUILD_COMMIT", COMMIT)
    monkeypatch.setenv("PRYV_RELEASE_SECURITY_EPOCH", SECURITY_EPOCH)
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", TLS_PIN)
    monkeypatch.setenv("KMSTOOL_ENCLAVE_CLI_BIN", str(kmstool))
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout=b"PLAINTEXT: " + base64.b64encode(data_key) + b"\n",
            stderr=b"",
        )

    monkeypatch.setattr(enclave_bootstrap.subprocess, "run", fake_run)
    credentials = {
        "AccessKeyId": "access",
        "SecretAccessKey": "secret",
        "Token": "token",
    }
    enclave_bootstrap.decrypt_secret_bundle(
        ciphertext_path=envelope_path,
        plaintext_path=output_path,
        credentials=credentials,
    )
    assert output_path.read_bytes() == plaintext
    assert calls and calls[0][1] == "decrypt"
    assert "--ciphertext" in calls[0]
    source = Path(enclave_bootstrap.__file__).read_text(encoding="utf-8")
    assert "import boto3" not in source
    assert "try_boto3_kms_decrypt" not in source


def test_production_security_invariants_fail_closed(monkeypatch) -> None:
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "1")
    monkeypatch.setenv("NITRO_REQUIRE_ATTESTED_KMS", "0")
    monkeypatch.setenv("NITRO_REQUIRE_ENCLAVE_TLS", "1")
    monkeypatch.setenv("PRYV_BUILD_COMMIT", COMMIT)
    monkeypatch.setenv("PRYV_RELEASE_SECURITY_EPOCH", SECURITY_EPOCH)
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", TLS_PIN)
    with pytest.raises(RuntimeError, match="NITRO_REQUIRE_ATTESTED_KMS"):
        enclave_bootstrap.require_production_security_invariants()


def test_enclave_tls_identity_validates_key_pair_hostname_and_signed_pin(
    tmp_path: Path, monkeypatch
) -> None:
    cert_path = tmp_path / "fullchain.pem"
    key_path = tmp_path / "private-key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=api.example.test",
            "-addext",
            "subjectAltName=DNS:api.example.test",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    key_path.chmod(0o600)
    public_key = subprocess.run(
        ["openssl", "x509", "-in", str(cert_path), "-pubkey", "-noout"],
        check=True,
        capture_output=True,
    ).stdout
    public_key_der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "DER"],
        input=public_key,
        check=True,
        capture_output=True,
    ).stdout
    pin = "sha256//" + base64.b64encode(hashlib.sha256(public_key_der).digest()).decode()

    monkeypatch.setenv("NITRO_TLS_CERT_PATH", str(cert_path))
    monkeypatch.setenv("NITRO_TLS_KEY_PATH", str(key_path))
    monkeypatch.setenv("DOMAIN_NAME", "api.example.test")
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", pin)
    enclave_bootstrap.validate_enclave_tls_identity()

    monkeypatch.setenv("DOMAIN_NAME", "other.example.test")
    with pytest.raises(RuntimeError, match="does not cover DOMAIN_NAME"):
        enclave_bootstrap.validate_enclave_tls_identity()
    monkeypatch.setenv("DOMAIN_NAME", "api.example.test")
    monkeypatch.setenv("EXPECTED_TLS_SPKI_SHA256", TLS_PIN)
    with pytest.raises(RuntimeError, match="KMS-signed release pin"):
        enclave_bootstrap.validate_enclave_tls_identity()
