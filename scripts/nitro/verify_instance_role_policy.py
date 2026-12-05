#!/usr/bin/env python3
"""Verify the credentials shared with the enclave have no general AWS access."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


class RolePolicyVerificationError(ValueError):
    pass


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return []


def verify_role_policy(policy: dict[str, Any], *, recipient_key_arn: str) -> None:
    statements = policy.get("Statement")
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or len(statements) != 1:
        raise RolePolicyVerificationError("The enclave role must have exactly one policy statement.")
    statement = statements[0]
    if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
        raise RolePolicyVerificationError("The enclave role statement must be Allow.")
    if any(key in statement for key in ("NotAction", "NotResource", "Principal", "NotPrincipal")):
        raise RolePolicyVerificationError("The enclave role policy contains a forbidden selector.")
    actions = {action.lower() for action in _strings(statement.get("Action"))}
    if actions != {"kms:decrypt", "kms:describekey"}:
        raise RolePolicyVerificationError(
            "The enclave role may allow only kms:Decrypt and kms:DescribeKey."
        )
    if _strings(statement.get("Resource")) != [recipient_key_arn]:
        raise RolePolicyVerificationError("The enclave role must target only the recipient KMS key.")
    if "Condition" in statement:
        raise RolePolicyVerificationError("Unexpected IAM conditions are forbidden in this fixed policy.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--recipient-key-arn", required=True)
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text(encoding="utf-8"))
    if not isinstance(policy, dict):
        raise RolePolicyVerificationError("IAM policy root must be an object.")
    verify_role_policy(policy, recipient_key_arn=args.recipient_key_arn)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RolePolicyVerificationError as exc:
        raise SystemExit(f"instance role policy verification failed: {exc}") from exc
