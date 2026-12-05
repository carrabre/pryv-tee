#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.nitro.secret_bundle import SecretBundleError, load_secret_bundle, validate_secret_bundle


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate the JSON secret bundle used by the Nitro deployment."
    )
    parser.add_argument("bundle_path", help="Path to the JSON bundle to validate.")
    parser.add_argument("--require-enclave-tls", action="store_true")
    parser.add_argument("--expected-source-commit")
    parser.add_argument("--expected-tls-spki-pin")
    parser.add_argument("--expected-release-security-epoch")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        bundle = load_secret_bundle(args.bundle_path)
        validate_secret_bundle(
            bundle,
            require_enclave_tls=args.require_enclave_tls,
            expected_source_commit=args.expected_source_commit,
            expected_tls_spki_pin=args.expected_tls_spki_pin,
            expected_release_security_epoch=args.expected_release_security_epoch,
        )
    except SecretBundleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print("secret bundle: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
