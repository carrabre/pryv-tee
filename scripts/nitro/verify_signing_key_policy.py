#!/usr/bin/env python3
"""Verify that only the approved isolated builder can use the EIF signing key."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
from pathlib import Path
from typing import Any


class SigningPolicyVerificationError(ValueError):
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
    return any(
        fnmatch.fnmatchcase(wanted_action.lower(), action.lower())
        for action in _values(statement.get("Action"))
    )


def verify_signing_policy(policy: dict[str, Any], *, build_role_arn: str) -> None:
    statements = policy.get("Statement")
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        raise SigningPolicyVerificationError("KMS policy Statement must be a list.")

    if any(
        isinstance(statement, dict) and _allows_action(statement, "kms:CreateGrant")
        for statement in statements
    ):
        raise SigningPolicyVerificationError(
            "The signing key policy must not allow CreateGrant."
        )

    # Whoever may replace this policy may sign after all.
    for statement in statements:
        if not isinstance(statement, dict) or not _allows_action(statement, "kms:PutKeyPolicy"):
            continue
        principal = statement.get("Principal")
        administrators = _values(principal.get("AWS")) if isinstance(principal, dict) else []
        if (
            not administrators
            or set(principal) != {"AWS"}
            or not all(re.fullmatch(r"arn:[a-z-]+:iam::[0-9]{12}:(role|user)/[^*?]+", arn) for arn in administrators)
        ):
            raise SigningPolicyVerificationError("Only named KMS administrators may change the key policy.")

    signing_statements = [
        statement
        for statement in statements
        if isinstance(statement, dict) and _allows_action(statement, "kms:Sign")
    ]
    if len(signing_statements) != 1:
        raise SigningPolicyVerificationError(
            "The signing key must contain exactly one Allow path capable of kms:Sign."
        )

    statement = signing_statements[0]
    if any(
        key in statement
        for key in ("NotAction", "NotPrincipal", "NotResource", "Condition")
    ):
        raise SigningPolicyVerificationError(
            "The isolated builder signing statement contains a forbidden selector."
        )
    principal = statement.get("Principal")
    if (
        not isinstance(principal, dict)
        or set(principal) != {"AWS"}
        or _values(principal.get("AWS")) != [build_role_arn]
    ):
        raise SigningPolicyVerificationError(
            "Only the approved isolated build role may sign release artifacts."
        )
    actions = {action.lower() for action in _values(statement.get("Action"))}
    if actions != {"kms:sign", "kms:getpublickey", "kms:describekey"}:
        raise SigningPolicyVerificationError(
            "The build role may use only Sign, GetPublicKey, and DescribeKey."
        )
    if _values(statement.get("Resource")) != ["*"]:
        raise SigningPolicyVerificationError(
            "The fixed signing key-policy resource must be '*'."
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--build-role-arn", required=True)
    args = parser.parse_args()

    raw = json.loads(args.policy.read_text(encoding="utf-8"))
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise SigningPolicyVerificationError("KMS policy root must be an object.")
    verify_signing_policy(raw, build_role_arn=args.build_role_arn)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SigningPolicyVerificationError as exc:
        raise SystemExit(f"signing key policy verification failed: {exc}") from exc
