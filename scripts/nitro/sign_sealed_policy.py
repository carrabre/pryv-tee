#!/usr/bin/env python3
"""Build, sign and verify the pryv.sealed.v1 release policy.

Spec of record: docs/SEALED_INFERENCE.md in pryv-chat-ui. The policy approves release
measurements (PCR0/1/2/8) and security epochs. It is signed with ML-DSA-65 (pure, empty
context) and ECDSA P-384/SHA-384 over "pryv.sealed-policy.v1" || 0x00 || SHA-384(policy bytes).
Policies live at most 14 days, every release has distinct PCRs, and sequences only grow: `sign`
needs --previous (the last envelope) or, for the very first policy, --first. It prints which
releases the policy keeps, adds and removes, and each change must be named with --add or --remove,
so a forgotten or outdated --manifest can neither revoke nor re-approve a release. `sign` reads only
release manifests whose two detached signatures verify against --manifest-signers. Production
signs with AWS KMS (--kms-*); --test-keys uses local keys for development only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, mldsa

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.nitro.verify_release_artifact import (  # noqa: E402
    SECURITY_EPOCH_RE,
    ReleaseVerificationError,
    _normalize_pcr,
    verify_manifest_signatures,
)

POLICY_TYPE = "pryv.sealed-policy.v1"
DAY_MS = 24 * 60 * 60 * 1000
MAX_POLICY_DAYS = 14  # clients reject longer lifetimes; re-sign at least every 14 days
_PCR_RE = re.compile(r"[0-9a-f]{96}")
_PCR_NAMES = ("PCR0", "PCR1", "PCR2", "PCR8")
_RELEASE_KEYS = {"epoch", "pcr0", "pcr1", "pcr2", "pcr8", "notAfter"}
_RELEASE_PCRS = ("pcr0", "pcr1", "pcr2", "pcr8")
_POLICY_KEYS = {"type", "sequence", "issuedAt", "expiresAt", "releases"}
_ENVELOPE_KEYS = {"v", "policy", "mldsa65", "ecdsaP384"}
_TEST_KEY_FILE = "sealed-policy-test-signers.json"


class PolicyError(ValueError):
    """Raised for any invalid policy, envelope, signature or signer."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(value, length: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise PolicyError("expected a base64 string")
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise PolicyError("invalid base64") from exc
    if length is not None and len(data) != length:
        raise PolicyError("unexpected decoded length")
    return data


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PolicyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _is_int(value) -> bool:
    return type(value) is int and 0 <= value <= 2**53 - 1  # clients use JavaScript safe integers


def release_from_manifest(manifest: dict, not_after_ms: int) -> dict:
    """Read the epoch and PCRs of a schema 2 manifest from build_release_artifacts.sh."""
    try:
        if manifest.get("schemaVersion") != 2:
            raise PolicyError("unsupported release manifest schemaVersion")
        epoch = manifest["release"]["securityEpoch"]
        if not isinstance(epoch, str) or not SECURITY_EPOCH_RE.fullmatch(epoch):
            raise PolicyError("invalid release.securityEpoch")
        measurements = manifest["measurements"]
        pcrs = {name: _normalize_pcr(measurements.get(name), name=name) for name in _PCR_NAMES}
    except (KeyError, TypeError, ReleaseVerificationError) as exc:
        raise PolicyError(f"invalid release manifest: {exc}") from exc
    return {"epoch": epoch, "pcr0": pcrs["PCR0"], "pcr1": pcrs["PCR1"], "pcr2": pcrs["PCR2"],
            "pcr8": pcrs["PCR8"], "notAfter": not_after_ms}


def build_policy(releases: list[dict], *, sequence: int, issued_at_ms: int,
                 expires_at_ms: int) -> bytes:
    policy = {"type": POLICY_TYPE, "sequence": sequence, "issuedAt": issued_at_ms,
              "expiresAt": expires_at_ms, "releases": releases}
    data = json.dumps(policy, separators=(",", ":")).encode("utf-8")
    parse_policy(data, issued_at_ms)
    return data


def parse_policy(data: bytes, now_ms: int) -> dict:
    """Strictly parse policy bytes that already passed signature verification."""
    try:
        policy = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError) as exc:
        raise PolicyError("policy is not UTF-8 JSON") from exc
    if not isinstance(policy, dict) or policy.keys() != _POLICY_KEYS:
        raise PolicyError("unexpected policy fields")
    if policy["type"] != POLICY_TYPE:
        raise PolicyError("unexpected policy type")
    if not all(_is_int(policy[name]) for name in ("sequence", "issuedAt", "expiresAt")):
        raise PolicyError("sequence, issuedAt and expiresAt must be non-negative safe integers")
    if not 0 <= policy["expiresAt"] - policy["issuedAt"] <= MAX_POLICY_DAYS * DAY_MS:
        raise PolicyError("expiresAt must follow issuedAt by at most 14 days")
    if policy["expiresAt"] <= now_ms:
        raise PolicyError("policy expired")
    releases = policy["releases"]
    if not isinstance(releases, list):  # an empty list approves nothing, as clients read it
        raise PolicyError("releases must be a list")
    measured = set()
    for release in releases:
        if not isinstance(release, dict) or release.keys() != _RELEASE_KEYS:
            raise PolicyError("unexpected release fields")
        epoch = release["epoch"]
        if not isinstance(epoch, str) or not SECURITY_EPOCH_RE.fullmatch(epoch):
            raise PolicyError("invalid release epoch")
        for name in _RELEASE_PCRS:
            value = release[name]
            if not isinstance(value, str) or not _PCR_RE.fullmatch(value) or value == "0" * 96:
                raise PolicyError(f"invalid {name}")
        if not _is_int(release["notAfter"]):
            raise PolicyError("invalid release notAfter")
        pcrs = tuple(release[name] for name in _RELEASE_PCRS)
        if pcrs in measured:
            raise PolicyError("two releases share the same PCR0/1/2/8")
        measured.add(pcrs)
    return policy


def previous_policy(envelope) -> dict:
    """The policy of an earlier envelope, unverified so the history survives signer rotation."""
    if not isinstance(envelope, dict) or envelope.keys() != _ENVELOPE_KEYS:
        raise PolicyError("unexpected previous envelope fields")
    try:
        policy = json.loads(_unb64(envelope["policy"]).decode("utf-8"), object_pairs_hook=_unique)
    except ValueError as exc:
        raise PolicyError(f"invalid previous policy: {exc}") from exc
    if not isinstance(policy, dict) or policy.get("type") != POLICY_TYPE:
        raise PolicyError("the previous envelope is not a pryv.sealed-policy.v1 policy")
    if not _is_int(policy.get("sequence")):
        raise PolicyError("the previous policy has no valid sequence")
    releases = policy.get("releases")
    if not isinstance(releases, list) or not all(
        isinstance(release, dict) and release.keys() == _RELEASE_KEYS
        and all(isinstance(release[name], str) for name in ("epoch", *_RELEASE_PCRS))
        for release in releases
    ):
        raise PolicyError("the previous policy has invalid releases")
    return policy


def release_changes(previous: list[dict], releases: list[dict]) -> dict[str, list[dict]]:
    """Which releases a new policy keeps, adds and removes. A release is its measurements."""
    before, after = (
        {tuple(release[name] for name in _RELEASE_PCRS): release for release in group}
        for group in (previous, releases)
    )
    return {"kept": [after[pcrs] for pcrs in after if pcrs in before],
            "added": [after[pcrs] for pcrs in after if pcrs not in before],
            "removed": [before[pcrs] for pcrs in before if pcrs not in after]}


def confirm_changes(changes: dict[str, list[dict]], add: list[str], remove: list[str]) -> None:
    for kind, named, flag in (("added", add, "--add"), ("removed", remove, "--remove")):
        epochs = {release["epoch"] for release in changes[kind]}
        if unnamed := sorted(epochs - set(named)):
            raise PolicyError(f"releases that would be {kind}: name each one with {flag} if that is "
                              f"intended, or correct the --manifest list: {' '.join(unnamed)}")
        if unchanged := sorted(set(named) - epochs):
            raise PolicyError(f"{flag} names releases that would not be {kind}: {' '.join(unchanged)}")


def policy_message(policy: bytes) -> bytes:
    return POLICY_TYPE.encode("ascii") + b"\x00" + hashlib.sha384(policy).digest()


def public_signers(mldsa_key, ecdsa_key) -> dict:
    """Signer public keys in client format: raw ML-DSA-65 key and uncompressed P-384 point."""
    if not isinstance(mldsa_key, mldsa.MLDSA65PublicKey):
        raise PolicyError("the post-quantum signer must be an ML-DSA-65 key")
    if not isinstance(ecdsa_key, ec.EllipticCurvePublicKey) or not isinstance(
        ecdsa_key.curve, ec.SECP384R1
    ):
        raise PolicyError("the ECDSA signer must be a P-384 key")
    point = ecdsa_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return {"mldsa65": _b64(mldsa_key.public_bytes_raw()), "ecdsaP384": _b64(point)}


class LocalSigners:
    """Local signer keys for development and tests only."""

    def __init__(self, mldsa_key: mldsa.MLDSA65PrivateKey, ecdsa_key: ec.EllipticCurvePrivateKey):
        self._mldsa = mldsa_key
        self._ecdsa = ecdsa_key

    @classmethod
    def load_or_create(cls, directory) -> LocalSigners:
        path = Path(directory) / _TEST_KEY_FILE
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                mldsa.MLDSA65PrivateKey.from_seed_bytes(_unb64(data["mldsa65Seed"], 32)),
                serialization.load_der_private_key(_unb64(data["ecdsaP384Pkcs8"]), None),
            )
        signers = cls(mldsa.MLDSA65PrivateKey.generate(), ec.generate_private_key(ec.SECP384R1()))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pkcs8 = signers._ecdsa.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        content = {"mldsa65Seed": _b64(signers._mldsa.private_bytes_raw()),
                   "ecdsaP384Pkcs8": _b64(pkcs8)}
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(content, stream)
        return signers

    def public(self) -> dict:
        return public_signers(self._mldsa.public_key(), self._ecdsa.public_key())

    def sign(self, message: bytes) -> tuple[bytes, bytes]:
        return self._mldsa.sign(message), self._ecdsa.sign(message, ec.ECDSA(hashes.SHA384()))


class KmsSigners:
    """AWS KMS: ML_DSA_65 (ML_DSA_SHAKE_256, RAW) and ECC_NIST_P384 (ECDSA_SHA_384, RAW)."""

    def __init__(self, mldsa_key_id: str, ecdsa_key_id: str, region: str):
        if not mldsa_key_id or not ecdsa_key_id or mldsa_key_id == ecdsa_key_id or not region:
            raise PolicyError("two distinct KMS key ids and a region are required")
        self._mldsa_key_id = mldsa_key_id
        self._ecdsa_key_id = ecdsa_key_id
        self._region = region

    def _kms(self, *args: str) -> bytes:
        completed = subprocess.run(
            ["aws", "kms", *args, "--region", self._region, "--output", "text"],
            capture_output=True, text=True, check=False,
        )
        if completed.returncode != 0:
            raise PolicyError(f"aws kms {args[0]} failed with exit status {completed.returncode}")
        return _unb64(completed.stdout.strip())

    def public(self) -> dict:
        keys = [
            serialization.load_der_public_key(
                self._kms("get-public-key", "--key-id", key_id, "--query", "PublicKey")
            )
            for key_id in (self._mldsa_key_id, self._ecdsa_key_id)
        ]
        return public_signers(*keys)

    def sign(self, message: bytes) -> tuple[bytes, bytes]:
        with tempfile.NamedTemporaryFile() as stream:
            stream.write(message)
            stream.flush()
            signatures = [
                self._kms(
                    "sign", "--key-id", key_id, "--message", f"fileb://{stream.name}",
                    "--message-type", "RAW", "--signing-algorithm", algorithm,
                    "--query", "Signature",
                )
                for key_id, algorithm in ((self._mldsa_key_id, "ML_DSA_SHAKE_256"),
                                          (self._ecdsa_key_id, "ECDSA_SHA_384"))
            ]
        return signatures[0], signatures[1]


def verify_envelope(envelope: dict, signers: dict, now_ms: int) -> dict:
    """Verify both signatures over the exact policy bytes, then parse the policy."""
    if not isinstance(envelope, dict) or envelope.keys() != _ENVELOPE_KEYS:
        raise PolicyError("unexpected envelope fields")
    if type(envelope["v"]) is not int or envelope["v"] != 1:
        raise PolicyError("unsupported envelope version")
    if not isinstance(signers, dict) or signers.keys() != {"mldsa65", "ecdsaP384"}:
        raise PolicyError("unexpected signer fields")
    policy = _unb64(envelope["policy"])
    message = policy_message(policy)
    try:
        mldsa_key = mldsa.MLDSA65PublicKey.from_public_bytes(_unb64(signers["mldsa65"], 1952))
        mldsa_key.verify(_unb64(envelope["mldsa65"], 3309), message)
        point = _unb64(signers["ecdsaP384"], 97)
        ecdsa_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), point)
        ecdsa_key.verify(_unb64(envelope["ecdsaP384"]), message, ec.ECDSA(hashes.SHA384()))
    except (InvalidSignature, ValueError) as exc:
        raise PolicyError("policy signature verification failed") from exc
    return parse_policy(policy, now_ms)


def sign_envelope(policy: bytes, signers) -> dict:
    mldsa_signature, ecdsa_signature = signers.sign(policy_message(policy))
    envelope = {"v": 1, "policy": _b64(policy), "mldsa65": _b64(mldsa_signature),
                "ecdsaP384": _b64(ecdsa_signature)}
    verify_envelope(envelope, signers.public(), json.loads(policy)["issuedAt"])
    return envelope


def _signers(args):
    if args.test_keys and (args.kms_mldsa_key_id or args.kms_ecdsa_key_id):
        raise PolicyError("choose --test-keys or the --kms-* signers, not both")
    if args.test_keys:
        print("warning: TEST signer keys; never configure them in production builds",
              file=sys.stderr)
        return LocalSigners.load_or_create(args.test_keys)
    if args.kms_mldsa_key_id or args.kms_ecdsa_key_id:
        return KmsSigners(args.kms_mldsa_key_id, args.kms_ecdsa_key_id, args.aws_region)
    raise PolicyError(
        "a signer is required: --test-keys DIR or --kms-mldsa-key-id and --kms-ecdsa-key-id"
    )


def _write(data: dict, output) -> None:
    text = json.dumps(data, indent=2) + "\n"
    if output:
        Path(output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    sign = commands.add_parser("sign", help="build and sign a policy from verified manifests")
    signers = commands.add_parser("signers", help="print the signer public keys in client format")
    for command in (sign, signers):
        command.add_argument("--test-keys", metavar="DIR",
                             help="local test signer keys (created if absent)")
        command.add_argument("--kms-mldsa-key-id", help="AWS KMS ML_DSA_65 signing key id or ARN")
        command.add_argument("--kms-ecdsa-key-id",
                             help="AWS KMS ECC_NIST_P384 signing key id or ARN")
        command.add_argument("--aws-region", default=os.environ.get("AWS_REGION", "us-east-1"))
        command.add_argument("--output", help="write JSON here instead of stdout")
    sign.add_argument("--manifest", action="append", required=True, type=Path,
                      help="release-manifest.json of an approved release (repeatable), next to "
                           "its release-manifest.sig and release-manifest.mldsa.sig")
    sign.add_argument("--manifest-signers", type=Path, required=True,
                      help="pinned manifest signer public keys: `signers` output for the KMS "
                           "manifest keys (PQ manifest key as ML-DSA, EIF signing key as ECDSA)")
    sign.add_argument("--sequence", type=int, required=True,
                      help="higher than every policy issued before")
    sign.add_argument("--valid-days", type=int, default=MAX_POLICY_DAYS,
                      help="policy and release lifetime in days, 1 to 14 (default 14)")
    history = sign.add_mutually_exclusive_group(required=True)
    history.add_argument("--previous", type=Path,
                         help="the last envelope issued (any signer); --sequence must be higher")
    history.add_argument("--first", action="store_true",
                         help="the very first policy: no earlier envelope exists")
    sign.add_argument("--add", action="append", default=[], metavar="EPOCH",
                      help="security epoch of a release that --previous does not approve (repeatable)")
    sign.add_argument("--remove", action="append", default=[], metavar="EPOCH",
                      help="security epoch of a release that --previous approves and this policy "
                           "revokes (repeatable)")
    verify = commands.add_parser("verify", help="verify an envelope against signer public keys")
    verify.add_argument("--envelope", type=Path, required=True)
    verify.add_argument("--signers", type=Path, required=True)
    verify.add_argument("--now-ms", type=int, help="verification time (default: now)")
    args = parser.parse_args(argv)

    now_ms = int(time.time() * 1000)
    try:
        if args.command == "verify":
            policy = verify_envelope(
                json.loads(args.envelope.read_text(encoding="utf-8"), object_pairs_hook=_unique),
                json.loads(args.signers.read_text(encoding="utf-8"), object_pairs_hook=_unique),
                now_ms if args.now_ms is None else args.now_ms,
            )
            _write(policy, None)
            return 0
        if args.command == "sign":
            if args.sequence < 0 or not 0 < args.valid_days <= MAX_POLICY_DAYS:
                raise PolicyError("--sequence must be >= 0 and --valid-days between 1 and 14")
            previous = None
            if args.previous:
                previous = previous_policy(
                    json.loads(args.previous.read_text(encoding="utf-8"), object_pairs_hook=_unique)
                )
                if args.sequence <= previous["sequence"]:
                    raise PolicyError(
                        f"--sequence must be higher than the previous {previous['sequence']}"
                    )
            elif args.add or args.remove:
                raise PolicyError("--add and --remove describe changes to --previous")
        selected = _signers(args)
        if args.command == "signers":
            _write(selected.public(), args.output)
            return 0
        expires_at = now_ms + args.valid_days * DAY_MS
        manifest_signers = json.loads(
            args.manifest_signers.read_text(encoding="utf-8"), object_pairs_hook=_unique
        )
        releases = [
            release_from_manifest(verify_manifest_signatures(path, manifest_signers), expires_at)
            for path in args.manifest
        ]
        policy = build_policy(
            releases, sequence=args.sequence, issued_at_ms=now_ms, expires_at_ms=expires_at
        )
        changes = release_changes(previous["releases"] if previous else [], releases)
        for kind, group in changes.items():
            for release in group:
                print(f"{kind}: {release['epoch']} (PCR0 {release['pcr0'][:16]}...)", file=sys.stderr)
        if previous:
            confirm_changes(changes, args.add, args.remove)
        _write(sign_envelope(policy, selected), args.output)
        return 0
    except (PolicyError, ReleaseVerificationError, OSError, ValueError) as exc:
        print(f"sealed policy error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
