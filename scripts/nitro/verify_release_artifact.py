#!/usr/bin/env python3
"""Fail-closed validation for a prebuilt Nitro EIF release manifest."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any


PCR_NAMES = ("PCR0", "PCR1", "PCR2", "PCR8")
SHA384_RE = re.compile(r"^[0-9a-f]{96}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SECURITY_EPOCH_RE = re.compile(r"^[0-9a-f]{32}$")
KMS_KEY_ARN_RE = re.compile(
    r"^arn:(?:aws|aws-us-gov|aws-cn):kms:[a-z0-9-]+:\d{12}:key/[0-9a-f-]+$"
)
IAM_ROLE_ARN_RE = re.compile(
    r"^arn:(?:aws|aws-us-gov|aws-cn):iam::\d{12}:role/[A-Za-z0-9+=,.@_/-]+$"
)


class ReleaseVerificationError(ValueError):
    """Raised when a release artifact or its signed manifest is invalid."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ReleaseVerificationError(f"Duplicate JSON key in release metadata: {key}")
        result[key] = value
    return result


def _load_json(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except FileNotFoundError as exc:
        raise ReleaseVerificationError(f"Missing release metadata file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReleaseVerificationError(f"Invalid release metadata JSON: {path}") from exc
    if not isinstance(parsed, dict):
        raise ReleaseVerificationError(f"Release metadata root must be an object: {path}")
    return parsed


MANIFEST_ECDSA_SIGNATURE = "release-manifest.sig"
MANIFEST_MLDSA_SIGNATURE = "release-manifest.mldsa.sig"


def verify_manifest_signatures(manifest_path: Path, signers: dict[str, Any]) -> dict[str, Any]:
    """Check both detached signatures that build_release_artifacts.sh makes over the exact
    manifest bytes, then parse those bytes: ECDSA P-384/SHA-384 (release-manifest.sig, DER) and
    ML-DSA-65 (release-manifest.mldsa.sig; pure, empty context, as KMS ML_DSA_SHAKE_256 RAW),
    both next to the manifest. `signers` pins the public keys in the format printed by
    `sign_sealed_policy.py signers`. Local-key counterpart of verify_manifest_signatures in
    manifest_signatures.sh, which asks AWS KMS.
    """
    # Imported here: deployment hosts run the rest of this script without cryptography.
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, mldsa

    try:
        if not isinstance(signers, dict) or signers.keys() != {"mldsa65", "ecdsaP384"}:
            raise ValueError("unexpected manifest signer fields")
        data = manifest_path.read_bytes()
        mldsa.MLDSA65PublicKey.from_public_bytes(
            base64.b64decode(signers["mldsa65"], validate=True)
        ).verify((manifest_path.parent / MANIFEST_MLDSA_SIGNATURE).read_bytes(), data)
        ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP384R1(), base64.b64decode(signers["ecdsaP384"], validate=True)
        ).verify(
            (manifest_path.parent / MANIFEST_ECDSA_SIGNATURE).read_bytes(),
            data,
            ec.ECDSA(hashes.SHA384()),
        )
        parsed = json.loads(data, object_pairs_hook=_reject_duplicate_keys)
    except (InvalidSignature, OSError, ValueError, TypeError) as exc:
        raise ReleaseVerificationError(
            f"Release manifest signatures did not verify: {manifest_path}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ReleaseVerificationError(f"Release metadata root must be an object: {manifest_path}")
    return parsed


def _required_object(parent: dict[str, Any], key: str) -> dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ReleaseVerificationError(f"Manifest field '{key}' must be an object.")
    return value


def _required_string(parent: dict[str, Any], key: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ReleaseVerificationError(f"Manifest field '{key}' must be a non-empty string.")
    return value.strip()


def _normalize_pcr(value: Any, *, name: str) -> str:
    if not isinstance(value, str):
        raise ReleaseVerificationError(f"{name} must be a hexadecimal string.")
    normalized = value.strip().lower()
    if not SHA384_RE.fullmatch(normalized):
        raise ReleaseVerificationError(f"{name} must be exactly 96 hexadecimal characters.")
    if normalized == "0" * 96:
        raise ReleaseVerificationError(f"{name} must not be all zeroes.")
    return normalized


def _find_key(value: Any, wanted: str) -> Any:
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() == wanted.lower():
                return child
            found = _find_key(child, wanted)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_key(child, wanted)
            if found is not None:
                return found
    return None


def _validate_tls_pin(value: str) -> str:
    if not value.startswith("sha256//"):
        raise ReleaseVerificationError(
            "transport.tlsSpkiSha256 must use curl's sha256//base64 pin format."
        )
    encoded = value.removeprefix("sha256//")
    try:
        digest = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ReleaseVerificationError("transport.tlsSpkiSha256 is not valid base64.") from exc
    if len(digest) != 32:
        raise ReleaseVerificationError("transport.tlsSpkiSha256 must encode a SHA-256 digest.")
    return value


def _sha384_file(path: Path) -> str:
    digest = hashlib.sha384()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(
    manifest: dict[str, Any],
    *,
    eif_path: Path,
    describe_eif: dict[str, Any],
    expected_source_commit: str | None = None,
    expected_recipient_key_arn: str | None = None,
    expected_signing_key_arn: str | None = None,
    expected_build_role_arn: str | None = None,
) -> dict[str, str]:
    if manifest.get("schemaVersion") != 2:
        raise ReleaseVerificationError("Unsupported release manifest schemaVersion.")

    release = _required_object(manifest, "release")
    artifact = _required_object(manifest, "artifact")
    source = _required_object(manifest, "source")
    builder = _required_object(manifest, "builder")
    measurements = _required_object(manifest, "measurements")
    kms = _required_object(manifest, "kms")
    transport = _required_object(manifest, "transport")

    security_epoch = _required_string(release, "securityEpoch")
    if not SECURITY_EPOCH_RE.fullmatch(security_epoch):
        raise ReleaseVerificationError(
            "release.securityEpoch must be 32 lowercase hexadecimal characters."
        )

    file_name = _required_string(artifact, "fileName")
    if Path(file_name).name != file_name or file_name != eif_path.name:
        raise ReleaseVerificationError("artifact.fileName does not match the EIF filename.")
    expected_digest = _normalize_pcr(
        _required_string(artifact, "sha384"), name="artifact.sha384"
    )
    actual_digest = _sha384_file(eif_path)
    if actual_digest != expected_digest:
        raise ReleaseVerificationError("EIF SHA-384 digest does not match the signed manifest.")
    size_bytes = artifact.get("sizeBytes")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
        raise ReleaseVerificationError("artifact.sizeBytes must be a positive integer.")
    if eif_path.stat().st_size != size_bytes:
        raise ReleaseVerificationError("EIF size does not match the signed manifest.")

    commit = _required_string(source, "commit").lower()
    if not COMMIT_RE.fullmatch(commit):
        raise ReleaseVerificationError("source.commit must be a full 40-character Git commit.")
    if source.get("dirty") is not False:
        raise ReleaseVerificationError("A release manifest must assert source.dirty=false.")
    _required_string(source, "repository")
    if expected_source_commit and commit != expected_source_commit.lower():
        raise ReleaseVerificationError("Release source commit does not match the deploy commit.")

    _required_string(builder, "identity")
    _required_string(builder, "workflow")
    _required_string(builder, "buildTimestamp")
    base_image = _required_string(builder, "baseImage")
    if not re.search(r"@sha256:[0-9a-f]{64}$", base_image):
        raise ReleaseVerificationError("builder.baseImage must be pinned by SHA-256 digest.")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", _required_string(builder, "imageId")):
        raise ReleaseVerificationError("Missing or invalid OCI image ID.")
    runtime = _required_object(builder, "tlsRuntime")
    _required_string(runtime, "python")
    _required_string(runtime, "openssl")
    _normalize_pcr(_required_string(builder, "sbomSha384"), name="builder.sbomSha384")
    _normalize_pcr(_required_string(builder, "kmstoolSha384"), name="builder.kmstoolSha384")
    _normalize_pcr(_required_string(builder, "libnsmSha384"), name="builder.libnsmSha384")

    recipient_key = _required_string(kms, "recipientKeyArn")
    signing_key = _required_string(kms, "artifactSigningKeyArn")
    build_role = _required_string(kms, "artifactBuildRoleArn")
    if not KMS_KEY_ARN_RE.fullmatch(recipient_key):
        raise ReleaseVerificationError("kms.recipientKeyArn must be a KMS key ARN.")
    if not KMS_KEY_ARN_RE.fullmatch(signing_key):
        raise ReleaseVerificationError("kms.artifactSigningKeyArn must be a KMS key ARN.")
    if not IAM_ROLE_ARN_RE.fullmatch(build_role):
        raise ReleaseVerificationError("kms.artifactBuildRoleArn must be an IAM role ARN.")
    if expected_recipient_key_arn and recipient_key != expected_recipient_key_arn:
        raise ReleaseVerificationError("Unexpected recipient KMS key ARN in release manifest.")
    if expected_signing_key_arn and signing_key != expected_signing_key_arn:
        raise ReleaseVerificationError("Unexpected artifact-signing KMS key ARN in release manifest.")
    if expected_build_role_arn and build_role != expected_build_role_arn:
        raise ReleaseVerificationError("Unexpected isolated build role ARN in release manifest.")
    if _required_string(kms, "manifestSigningAlgorithm") != "ECDSA_SHA_384":
        raise ReleaseVerificationError("Only ECDSA_SHA_384 manifest signatures are accepted.")
    signer = _required_object(kms, "pqManifestSigner")
    if (
        not KMS_KEY_ARN_RE.fullmatch(_required_string(signer, "keyArn"))
        or signer["keyArn"] == signing_key
        or signer.get("keySpec") != "ML_DSA_65"
        or signer.get("algorithm") != "ML_DSA_SHAKE_256"
    ):
        raise ReleaseVerificationError("Invalid secondary release-manifest signer.")
    _normalize_pcr(
        _required_string(kms, "signingCertificateSha384"),
        name="kms.signingCertificateSha384",
    )

    manifest_pcrs = {
        name: _normalize_pcr(measurements.get(name), name=f"measurements.{name}")
        for name in PCR_NAMES
    }
    described_pcrs = {
        name: _normalize_pcr(_find_key(describe_eif, name), name=f"describe-eif {name}")
        for name in PCR_NAMES
    }
    if manifest_pcrs != described_pcrs:
        raise ReleaseVerificationError("EIF measurements do not match the signed manifest.")

    is_signed = _find_key(describe_eif, "IsSigned")
    if is_signed is not True:
        raise ReleaseVerificationError("EIF must be signed by the non-exportable KMS signing key.")
    debug_mode = _find_key(describe_eif, "DebugMode")
    if debug_mode is True:
        raise ReleaseVerificationError("Debug EIFs are forbidden for deployment.")

    if transport.get("profile") not in ("compatibility", "strict"):
        raise ReleaseVerificationError("Missing or invalid measured TLS profile.")
    if transport.get("preferredGroup") != "X25519MLKEM768":
        raise ReleaseVerificationError("The release must prefer X25519MLKEM768.")

    tls_pin = _validate_tls_pin(_required_string(transport, "tlsSpkiSha256"))
    if transport.get("termination") != "enclave":
        raise ReleaseVerificationError("The signed manifest must require enclave TLS termination.")

    return {
        "releaseSecurityEpoch": security_epoch,
        "sourceCommit": commit,
        "artifactSha384": actual_digest,
        "recipientKeyArn": recipient_key,
        "artifactSigningKeyArn": signing_key,
        "artifactBuildRoleArn": build_role,
        "tlsSpkiSha256": tls_pin,
        **manifest_pcrs,
    }


def _describe_eif(eif_path: Path, nitro_cli: str) -> dict[str, Any]:
    completed = subprocess.run(
        [nitro_cli, "describe-eif", "--eif-path", str(eif_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise ReleaseVerificationError("nitro-cli describe-eif failed.")
    try:
        parsed = json.loads(completed.stdout, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ReleaseVerificationError("nitro-cli describe-eif returned invalid JSON.") from exc
    if not isinstance(parsed, dict):
        raise ReleaseVerificationError("nitro-cli describe-eif returned a non-object value.")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--eif", type=Path, required=True)
    parser.add_argument("--describe-eif-json", type=Path)
    parser.add_argument("--nitro-cli", default="nitro-cli")
    parser.add_argument("--expected-source-commit")
    parser.add_argument("--expected-recipient-key-arn")
    parser.add_argument("--expected-signing-key-arn")
    parser.add_argument("--expected-build-role-arn")
    parser.add_argument(
        "--print-field",
        choices=("tlsSpkiSha256", "sourceCommit", "releaseSecurityEpoch"),
    )
    args = parser.parse_args()

    manifest = _load_json(args.manifest)
    describe_eif = (
        _load_json(args.describe_eif_json)
        if args.describe_eif_json
        else _describe_eif(args.eif, args.nitro_cli)
    )
    verified = validate_manifest(
        manifest,
        eif_path=args.eif,
        describe_eif=describe_eif,
        expected_source_commit=args.expected_source_commit,
        expected_recipient_key_arn=args.expected_recipient_key_arn,
        expected_signing_key_arn=args.expected_signing_key_arn,
        expected_build_role_arn=args.expected_build_role_arn,
    )
    if args.print_field:
        print(verified[args.print_field])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReleaseVerificationError as exc:
        raise SystemExit(f"release verification failed: {exc}") from exc
