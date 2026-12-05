#!/usr/bin/env python3
"""Authenticated envelope encryption for Nitro runtime secret bundles."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


SCHEMA_VERSION = 1
ALGORITHM = "AES-256-GCM"
MAX_PLAINTEXT_BYTES = 8 * 1024 * 1024
MAX_ENCRYPTED_DATA_KEY_BYTES = 16 * 1024
SECURITY_EPOCH_RE = re.compile(r"^[0-9a-f]{32}$")


class SecretEnvelopeError(ValueError):
    """Raised when the encrypted secret envelope is invalid or unauthentic."""


def _b64encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _b64decode(value: Any, *, field: str, maximum: int) -> bytes:
    if not isinstance(value, str) or not value:
        raise SecretEnvelopeError(f"Envelope field '{field}' must be non-empty base64.")
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise SecretEnvelopeError(f"Envelope field '{field}' is not valid base64.") from exc
    if not decoded or len(decoded) > maximum:
        raise SecretEnvelopeError(f"Envelope field '{field}' has an invalid size.")
    return decoded


def _aad(metadata: dict[str, str]) -> bytes:
    return json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")


def encrypt_secret_bundle(
    plaintext: bytes,
    *,
    data_key: bytes,
    encrypted_data_key: bytes,
    source_commit: str,
    tls_spki_pin: str,
    release_security_epoch: str,
) -> dict[str, Any]:
    if len(data_key) != 32:
        raise SecretEnvelopeError("The local envelope data key must be exactly 32 bytes.")
    if not plaintext or len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise SecretEnvelopeError("The secret bundle plaintext has an invalid size.")
    if not encrypted_data_key or len(encrypted_data_key) > MAX_ENCRYPTED_DATA_KEY_BYTES:
        raise SecretEnvelopeError("The KMS-encrypted data key has an invalid size.")
    if not SECURITY_EPOCH_RE.fullmatch(release_security_epoch):
        raise SecretEnvelopeError("The release security epoch is invalid.")
    metadata = {
        "releaseSecurityEpoch": release_security_epoch,
        "sourceCommit": source_commit,
        "tlsSpkiSha256": tls_spki_pin,
    }
    nonce = os.urandom(12)
    ciphertext = AESGCM(data_key).encrypt(nonce, plaintext, _aad(metadata))
    return {
        "schemaVersion": SCHEMA_VERSION,
        "algorithm": ALGORITHM,
        "metadata": metadata,
        "encryptedDataKey": _b64encode(encrypted_data_key),
        "nonce": _b64encode(nonce),
        "ciphertext": _b64encode(ciphertext),
    }


def validate_envelope(
    envelope: dict[str, Any],
    *,
    expected_source_commit: str,
    expected_tls_spki_pin: str,
    expected_release_security_epoch: str,
) -> tuple[dict[str, str], bytes, bytes, bytes]:
    if not isinstance(envelope, dict) or envelope.get("schemaVersion") != SCHEMA_VERSION:
        raise SecretEnvelopeError("Unsupported secret envelope schemaVersion.")
    if envelope.get("algorithm") != ALGORITHM:
        raise SecretEnvelopeError("Unsupported secret envelope algorithm.")
    metadata = envelope.get("metadata")
    if not isinstance(metadata, dict) or set(metadata) != {
        "releaseSecurityEpoch",
        "sourceCommit",
        "tlsSpkiSha256",
    }:
        raise SecretEnvelopeError("Secret envelope metadata is malformed.")
    if metadata.get("sourceCommit") != expected_source_commit:
        raise SecretEnvelopeError("Secret envelope source commit does not match this EIF.")
    if metadata.get("tlsSpkiSha256") != expected_tls_spki_pin:
        raise SecretEnvelopeError("Secret envelope TLS pin does not match this EIF.")
    if metadata.get("releaseSecurityEpoch") != expected_release_security_epoch:
        raise SecretEnvelopeError("Secret envelope security epoch does not match this EIF.")
    normalized_metadata = {
        "releaseSecurityEpoch": expected_release_security_epoch,
        "sourceCommit": expected_source_commit,
        "tlsSpkiSha256": expected_tls_spki_pin,
    }
    encrypted_data_key = _b64decode(
        envelope.get("encryptedDataKey"),
        field="encryptedDataKey",
        maximum=MAX_ENCRYPTED_DATA_KEY_BYTES,
    )
    nonce = _b64decode(envelope.get("nonce"), field="nonce", maximum=12)
    if len(nonce) != 12:
        raise SecretEnvelopeError("Secret envelope nonce must be exactly 12 bytes.")
    ciphertext = _b64decode(
        envelope.get("ciphertext"),
        field="ciphertext",
        maximum=MAX_PLAINTEXT_BYTES + 16,
    )
    return normalized_metadata, encrypted_data_key, nonce, ciphertext


def decrypt_secret_bundle(
    envelope: dict[str, Any],
    *,
    data_key: bytes,
    expected_source_commit: str,
    expected_tls_spki_pin: str,
    expected_release_security_epoch: str,
) -> bytes:
    if len(data_key) != 32:
        raise SecretEnvelopeError("Attested KMS returned an invalid envelope data key.")
    metadata, _encrypted_data_key, nonce, ciphertext = validate_envelope(
        envelope,
        expected_source_commit=expected_source_commit,
        expected_tls_spki_pin=expected_tls_spki_pin,
        expected_release_security_epoch=expected_release_security_epoch,
    )
    try:
        plaintext = AESGCM(data_key).decrypt(nonce, ciphertext, _aad(metadata))
    except Exception as exc:
        raise SecretEnvelopeError("Secret envelope authentication failed.") from exc
    if not plaintext or len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise SecretEnvelopeError("Decrypted secret bundle has an invalid size.")
    return plaintext


def load_envelope(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SecretEnvelopeError("Encrypted secret envelope is missing or malformed.") from exc
    if not isinstance(value, dict):
        raise SecretEnvelopeError("Encrypted secret envelope root must be an object.")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plaintext", type=Path, required=True)
    parser.add_argument("--data-key", type=Path, required=True)
    parser.add_argument("--encrypted-data-key", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--tls-spki-pin", required=True)
    parser.add_argument("--release-security-epoch", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    envelope = encrypt_secret_bundle(
        args.plaintext.read_bytes(),
        data_key=args.data_key.read_bytes(),
        encrypted_data_key=args.encrypted_data_key.read_bytes(),
        source_commit=args.source_commit,
        tls_spki_pin=args.tls_spki_pin,
        release_security_epoch=args.release_security_epoch,
    )
    args.output.write_text(
        json.dumps(envelope, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    os.chmod(args.output, 0o600)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SecretEnvelopeError as exc:
        raise SystemExit(f"secret envelope failed: {exc}") from exc
