#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
APPLE_ROOT_CERT_SUFFIXES = {".cer", ".crt", ".der", ".pem"}


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if (
            len(value) >= 2
            and ((value[0] == value[-1] == '"') or (value[0] == value[-1] == "'"))
        ):
            value = value[1:-1]
        values[key] = value
    return values


def _env_value(name: str, dotenv_values: dict[str, str]) -> str:
    value = os.environ.get(name)
    if value is not None and value.strip():
        return value.strip()
    return str(dotenv_values.get(name) or "").strip()


def _is_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _normalize_apple_environment(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"sandbox", "xcode", "localtesting", "local_testing"}:
        return "Sandbox"
    return "Production"


def _status(ok: bool, detail: str) -> dict[str, Any]:
    return {"ok": bool(ok), "detail": detail}


def _path_exists(value: str) -> bool:
    return bool(value) and Path(value).expanduser().exists()


def _count_root_certs(path: Path | None) -> int:
    if path is None or not path.is_dir():
        return 0
    return sum(
        1
        for item in path.iterdir()
        if item.is_file() and item.suffix.lower() in APPLE_ROOT_CERT_SUFFIXES
    )


def _apple_root_cert_dir(dotenv_values: dict[str, str]) -> tuple[Path | None, str]:
    configured = _env_value("APPLE_ROOT_CERT_DIR", dotenv_values)
    candidates: list[tuple[Path, str]] = []
    if configured:
        candidates.append((Path(configured).expanduser(), "configured"))
    candidates.append((REPO_ROOT / "apple-secrets" / "root_certs", "bundled"))

    seen: set[str] = set()
    for candidate, source in candidates:
        marker = str(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        if _count_root_certs(candidate) > 0:
            return candidate, source
    return None, "missing"


def _check_apple(dotenv_values: dict[str, str]) -> dict[str, dict[str, Any]]:
    private_key_path = _env_value("APPLE_IAP_PRIVATE_KEY_PATH", dotenv_values)
    private_key_inline = _env_value("APPLE_IAP_PRIVATE_KEY", dotenv_values)
    root_cert_dir, root_cert_source = _apple_root_cert_dir(dotenv_values)
    root_cert_count = _count_root_certs(root_cert_dir)
    environment = _normalize_apple_environment(_env_value("APPLE_ENV_DEFAULT", dotenv_values))

    return {
        "APPLE_IAP_ENABLED": _status(
            _is_truthy(_env_value("APPLE_IAP_ENABLED", dotenv_values)),
            "true required for Apple restore",
        ),
        "APPLE_ENV_DEFAULT": _status(
            environment == "Production",
            f"{environment}; Production required for live App Store purchases",
        ),
        "APPLE_ISSUER_ID": _status(bool(_env_value("APPLE_ISSUER_ID", dotenv_values)), "present"),
        "APPLE_KEY_ID": _status(bool(_env_value("APPLE_KEY_ID", dotenv_values)), "present"),
        "APPLE_BUNDLE_ID": _status(bool(_env_value("APPLE_BUNDLE_ID", dotenv_values)), "present"),
        "APPLE_APP_ID": _status(bool(_env_value("APPLE_APP_ID", dotenv_values)), "present"),
        "APPLE_PRIVATE_KEY": _status(
            bool(private_key_inline) or _path_exists(private_key_path),
            "inline key present or private key path exists",
        ),
        "APPLE_ROOT_CERTS": _status(
            root_cert_count > 0,
            f"{root_cert_count} cert(s) via {root_cert_source}",
        ),
    }


def _check_deploy_inputs(dotenv_values: dict[str, str]) -> dict[str, dict[str, Any]]:
    has_target = bool(
        _env_value("EC2_HOST", dotenv_values) or _env_value("EC2_INSTANCE_ID", dotenv_values)
    )
    return {
        "AWS_REGION": _status(bool(_env_value("AWS_REGION", dotenv_values)), "present"),
        "EC2_TARGET": _status(has_target, "EC2_HOST or EC2_INSTANCE_ID required"),
        "ENCLAVE_SECRET_ID": _status(
            bool(_env_value("ENCLAVE_SECRET_ID", dotenv_values)),
            "present",
        ),
        "ENCLAVE_CONFIG_KMS_KEY_ARN": _status(
            bool(_env_value("ENCLAVE_CONFIG_KMS_KEY_ARN", dotenv_values)),
            "present",
        ),
        "SIGNING_CERT_PATH": _status(
            _path_exists(_env_value("SIGNING_CERT_PATH", dotenv_values)),
            "file exists",
        ),
        "SIGNING_PRIVATE_KEY_PATH": _status(
            _path_exists(_env_value("SIGNING_PRIVATE_KEY_PATH", dotenv_values)),
            "file exists",
        ),
        "KMSTOOL_ENCLAVE_CLI_PATH": _status(
            _path_exists(_env_value("KMSTOOL_ENCLAVE_CLI_PATH", dotenv_values)),
            "file exists",
        ),
    }


def _check_aws_auth() -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["aws", "sts", "get-caller-identity", "--query", "Account", "--output", "text"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except FileNotFoundError:
        return _status(False, "aws CLI not found")
    except subprocess.TimeoutExpired:
        return _status(False, "aws sts timed out")

    account = result.stdout.strip()
    return _status(result.returncode == 0 and bool(account) and account != "None", "authenticated")


def _flatten_ok(report: dict[str, Any]) -> bool:
    for section in report.values():
        if not isinstance(section, dict):
            continue
        for item in section.values():
            if isinstance(item, dict) and item.get("ok") is False:
                return False
    return True


def _print_human(report: dict[str, Any]) -> None:
    for section_name, section in report.items():
        print(f"{section_name}:")
        if not isinstance(section, dict):
            print(f"  {section}")
            continue
        for key, item in section.items():
            if not isinstance(item, dict):
                print(f"  {key}: {item}")
                continue
            marker = "ok" if item.get("ok") else "missing"
            print(f"  {key}: {marker} ({item.get('detail')})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preflight the subscription incident deploy without printing secrets."
    )
    parser.add_argument(
        "--dotenv",
        default=str(REPO_ROOT / ".env"),
        help="Path to dotenv file used by deploy.sh.",
    )
    parser.add_argument(
        "--check-aws",
        action="store_true",
        help="Also run aws sts get-caller-identity.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of human-readable output.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    dotenv_values = _read_dotenv(Path(args.dotenv).expanduser())
    report: dict[str, Any] = {
        "apple_iap": _check_apple(dotenv_values),
        "nitro_deploy": _check_deploy_inputs(dotenv_values),
    }
    if args.check_aws:
        report["aws_auth"] = {"STS": _check_aws_auth()}

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_human(report)
    return 0 if _flatten_ok(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())

