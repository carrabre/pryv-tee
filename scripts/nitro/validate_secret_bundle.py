#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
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
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Print the normalized bundle after validation.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        bundle = load_secret_bundle(args.bundle_path)
        normalized = validate_secret_bundle(bundle)
    except SecretBundleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.pretty:
        print(json.dumps(normalized, indent=2, sort_keys=True))
    else:
        print("secret bundle: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
