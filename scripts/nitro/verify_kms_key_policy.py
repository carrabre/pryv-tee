#!/usr/bin/env python3
"""Verify that KMS plaintext release is limited to one measured enclave role."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
from pathlib import Path
from typing import Any


class PolicyVerificationError(ValueError):
    pass


def _values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return []


def _allows_action(statement: dict[str, Any], wanted_action: str) -> bool:
    if statement.get("Effect") != "Allow":
        return False
    if "NotAction" in statement:
        return True
    actions = [action.lower() for action in _values(statement.get("Action"))]
    return any(fnmatch.fnmatchcase(wanted_action.lower(), action) for action in actions)


def _allows_decrypt(statement: dict[str, Any]) -> bool:
    return _allows_action(statement, "kms:Decrypt")


def verify_policy(
    policy: dict[str, Any],
    *,
    enclave_role_arn: str,
    pcrs: dict[str, str],
) -> None:
    statements = policy.get("Statement")
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        raise PolicyVerificationError("KMS policy Statement must be a list.")

    forbidden_bypass_actions = (
        "kms:CreateGrant",
        "kms:ReEncryptFrom",
        "kms:ReplicateKey",
    )
    if any(
        isinstance(item, dict) and _allows_action(item, action)
        for item in statements
        for action in forbidden_bypass_actions
    ):
        raise PolicyVerificationError(
            "The recipient key policy permits a grant, re-encryption, or replication "
            "path that could bypass measured decryption."
        )

    # Whoever may replace this policy may decrypt after all. Named administrators only, and never the
    # enclave role, whose credentials the parent holds.
    for item in statements:
        if not isinstance(item, dict) or not _allows_action(item, "kms:PutKeyPolicy"):
            continue
        principal = item.get("Principal")
        administrators = _values(principal.get("AWS")) if isinstance(principal, dict) else []
        if (
            not administrators
            or set(principal) != {"AWS"}
            or enclave_role_arn in administrators
            or not all(re.fullmatch(r"arn:[a-z-]+:iam::[0-9]{12}:(role|user)/[^*?]+", arn) for arn in administrators)
        ):
            raise PolicyVerificationError("Only named KMS administrators may change the key policy.")

    decrypt_statements = [
        item for item in statements if isinstance(item, dict) and _allows_decrypt(item)
    ]
    if len(decrypt_statements) != 1:
        raise PolicyVerificationError(
            "KMS key policy must contain exactly one Allow path capable of kms:Decrypt."
        )
    statement = decrypt_statements[0]
    if any(key in statement for key in ("NotAction", "NotPrincipal", "NotResource")):
        raise PolicyVerificationError("A forbidden selector exists on the decrypt statement.")
    principal = statement.get("Principal")
    if (
        not isinstance(principal, dict)
        or set(principal) != {"AWS"}
        or _values(principal.get("AWS")) != [enclave_role_arn]
    ):
        raise PolicyVerificationError("Only the expected enclave instance role may decrypt.")
    actions = {value.lower() for value in _values(statement.get("Action"))}
    if actions != {"kms:decrypt"}:
        raise PolicyVerificationError("The enclave policy statement may allow only kms:Decrypt.")
    if _values(statement.get("Resource")) != ["*"]:
        raise PolicyVerificationError("The fixed decrypt key-policy resource must be '*'.")

    condition = statement.get("Condition")
    if not isinstance(condition, dict) or set(condition) != {"StringEqualsIgnoreCase"}:
        raise PolicyVerificationError(
            "The decrypt statement must use only StringEqualsIgnoreCase attestation conditions."
        )
    comparisons = condition["StringEqualsIgnoreCase"]
    if not isinstance(comparisons, dict):
        raise PolicyVerificationError("KMS attestation comparisons must be an object.")
    expected = {
        "kms:RecipientAttestation:ImageSha384": pcrs["PCR0"],
        "kms:RecipientAttestation:PCR0": pcrs["PCR0"],
        "kms:RecipientAttestation:PCR1": pcrs["PCR1"],
        "kms:RecipientAttestation:PCR2": pcrs["PCR2"],
        "kms:RecipientAttestation:PCR8": pcrs["PCR8"],
    }
    normalized = {
        str(key): str(value).lower() for key, value in comparisons.items()
    }
    if normalized != expected:
        raise PolicyVerificationError(
            "Live KMS attestation conditions do not exactly match the signed release PCRs."
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--enclave-role-arn", required=True)
    for name in ("pcr0", "pcr1", "pcr2", "pcr8"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()

    raw = json.loads(args.policy.read_text(encoding="utf-8"))
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise PolicyVerificationError("KMS policy root must be an object.")
    verify_policy(
        raw,
        enclave_role_arn=args.enclave_role_arn,
        pcrs={
            "PCR0": args.pcr0.lower(),
            "PCR1": args.pcr1.lower(),
            "PCR2": args.pcr2.lower(),
            "PCR8": args.pcr8.lower(),
        },
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PolicyVerificationError as exc:
        raise SystemExit(f"KMS policy verification failed: {exc}") from exc
