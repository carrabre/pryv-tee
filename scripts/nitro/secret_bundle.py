from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any


REQUIRED_ENV_VARS = (
    "PNT_GATEWAY_HOST",
    "PNT_JWT",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "CLAUDE_API_KEY",
    "GOOGLE_API_KEY",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "STRIPE_PRICE_ID_BASIC",
    "STRIPE_PRICE_ID_PRO",
    "PLAN_MAX_USD_SPENT_FREE",
    "PLAN_MAX_USD_SPENT_BASIC",
    "PLAN_MAX_USD_SPENT_PRO",
    "WALLET_HASH_SALT",
    "PII_APPROVAL_HMAC_SECRET",
    "API_KEY_INDEX_PEPPER",
)

APPLE_REQUIRED_ENV_VARS = (
    "APPLE_ISSUER_ID",
    "APPLE_KEY_ID",
    "APPLE_BUNDLE_ID",
)

MPP_ENCLAVE_ENV_VARS = (
    "MPP_INTERNAL_SHARED_SECRET",
    "MPP_INTERNAL_NONCE_TTL_MS",
    "MPP_INTERNAL_MAX_SKEW_MS",
    "MPP_DEFAULT_RPM",
    "MPP_DEFAULT_TPM",
)

MCP_ENCLAVE_ENV_VARS = (
    "MCP_INTERNAL_SHARED_SECRET",
    "MCP_INTERNAL_NONCE_TTL_MS",
    "MCP_INTERNAL_MAX_SKEW_MS",
    "MCP_DEFAULT_RPM",
    "MCP_DEFAULT_TPM",
)

SANDBOX_STORAGE_ENV_VARS = (
    "PNT_SANDBOX_STORAGE_ENABLED",
    "PNT_SANDBOX_GROUP_PREFIX",
    "PNT_SANDBOX_HOSTS",
)

STRIPE_SANDBOX_ENV_VARS = (
    "STRIPE_SANDBOX_SECRET_KEY",
    "STRIPE_SANDBOX_WEBHOOK_SECRET",
    "STRIPE_SANDBOX_PRICE_ID_BASIC",
    "STRIPE_SANDBOX_PRICE_ID_PRO",
    "STRIPE_TEST_SECRET_KEY",
    "STRIPE_TEST_WEBHOOK_SECRET",
    "STRIPE_TEST_PRICE_ID_BASIC",
    "STRIPE_TEST_PRICE_ID_PRO",
)

APPLE_PRIVATE_KEY_FILE_ID = "apple_iap_private_key"
DEFAULT_APPLE_PRIVATE_KEY_PATH = "/run/secrets/apple/apple_iap_key.p8"


class SecretBundleError(ValueError):
    """Raised when the encrypted Nitro secret bundle is malformed."""


def _is_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _normalize_apple_environment(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"sandbox", "xcode", "localtesting", "local_testing"}:
        return "sandbox"
    return "production"


def load_secret_bundle(path: str | os.PathLike[str]) -> dict[str, Any]:
    bundle_path = Path(path)
    try:
        raw = json.loads(bundle_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SecretBundleError(f"Secret bundle file not found: {bundle_path}") from exc
    except json.JSONDecodeError as exc:
        raise SecretBundleError(f"Secret bundle is not valid JSON: {bundle_path}") from exc

    if not isinstance(raw, dict):
        raise SecretBundleError("Secret bundle root must be a JSON object.")
    return raw


def validate_secret_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
    env = bundle.get("env")
    if not isinstance(env, dict):
        raise SecretBundleError("Secret bundle must contain an 'env' object.")
    normalized_env: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not key:
            raise SecretBundleError("All env keys must be non-empty strings.")
        if not isinstance(value, str):
            raise SecretBundleError(f"Env var '{key}' must be a string.")
        normalized_env[key] = value

    missing = [key for key in REQUIRED_ENV_VARS if not normalized_env.get(key)]
    if missing:
        raise SecretBundleError(
            "Secret bundle is missing required env vars: " + ", ".join(sorted(missing))
        )

    files = bundle.get("files", {})
    if files is None:
        files = {}
    if not isinstance(files, dict):
        raise SecretBundleError("Secret bundle 'files' must be an object when provided.")

    normalized_files: dict[str, dict[str, str]] = {}
    for file_id, spec in files.items():
        if not isinstance(file_id, str) or not file_id:
            raise SecretBundleError("Each secret file id must be a non-empty string.")
        if not isinstance(spec, dict):
            raise SecretBundleError(f"Secret file '{file_id}' must be an object.")

        path = spec.get("path")
        encoding = spec.get("encoding", "plain")
        content = spec.get("content")
        mode = str(spec.get("mode", "0600"))

        if not isinstance(path, str) or not path:
            raise SecretBundleError(f"Secret file '{file_id}' is missing a valid path.")
        if not isinstance(content, str):
            raise SecretBundleError(f"Secret file '{file_id}' must include string content.")
        if encoding not in {"plain", "base64"}:
            raise SecretBundleError(
                f"Secret file '{file_id}' has unsupported encoding '{encoding}'."
            )
        if len(mode) != 4 or any(ch not in "01234567" for ch in mode):
            raise SecretBundleError(
                f"Secret file '{file_id}' mode must be a four-digit octal string."
            )

        normalized_files[file_id] = {
            "path": path,
            "encoding": encoding,
            "content": content,
            "mode": mode,
        }

    apple_enabled = _is_truthy(normalized_env.get("APPLE_IAP_ENABLED"))
    if apple_enabled:
        missing_apple = [key for key in APPLE_REQUIRED_ENV_VARS if not normalized_env.get(key)]
        if missing_apple:
            raise SecretBundleError(
                "Apple IAP is enabled but required env vars are missing: "
                + ", ".join(sorted(missing_apple))
            )
        if not normalized_env.get("APPLE_IAP_PRIVATE_KEY") and APPLE_PRIVATE_KEY_FILE_ID not in normalized_files:
            raise SecretBundleError(
                "Apple IAP is enabled but the secret bundle is missing "
                f"files.{APPLE_PRIVATE_KEY_FILE_ID} or env.APPLE_IAP_PRIVATE_KEY."
            )
        if (
            not normalized_env.get("APPLE_APP_ID")
            and (
                _normalize_apple_environment(normalized_env.get("APPLE_ENV_DEFAULT")) == "production"
                or _is_truthy(normalized_env.get("APPLE_NOTIFICATIONS_PRODUCTION_ENABLED"))
            )
        ):
            raise SecretBundleError(
                "Apple IAP production mode requires env.APPLE_APP_ID."
            )

    normalized_bundle = {
        "env": normalized_env,
        "files": normalized_files,
    }
    return normalized_bundle


def materialize_secret_bundle(
    bundle: dict[str, Any],
    *,
    default_root: str | os.PathLike[str] = "/",
) -> dict[str, str]:
    validated = validate_secret_bundle(bundle)
    env = dict(validated["env"])
    root = Path(default_root)

    for file_id, spec in validated["files"].items():
        destination = _resolve_destination(spec["path"], root)
        destination.parent.mkdir(parents=True, exist_ok=True)

        raw_content = spec["content"].encode("utf-8")
        if spec["encoding"] == "base64":
            data = base64.b64decode(raw_content)
        else:
            data = raw_content

        destination.write_bytes(data)
        os.chmod(destination, int(spec["mode"], 8))

        if file_id == APPLE_PRIVATE_KEY_FILE_ID:
            env["APPLE_IAP_PRIVATE_KEY_PATH"] = str(destination)

    if (
        _is_truthy(env.get("APPLE_IAP_ENABLED"))
        and not env.get("APPLE_IAP_PRIVATE_KEY_PATH")
        and APPLE_PRIVATE_KEY_FILE_ID not in validated["files"]
    ):
        env["APPLE_IAP_PRIVATE_KEY_PATH"] = DEFAULT_APPLE_PRIVATE_KEY_PATH
    if _is_truthy(env.get("APPLE_IAP_ENABLED")):
        env.setdefault("APPLE_IAP_ENABLE_ONLINE_CHECKS", "true")
        env.setdefault("APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK", "false")

    return env


def _resolve_destination(path_value: str, root: Path) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    return root / path


def dump_env_file(path: str | os.PathLike[str], env: dict[str, str]) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={_shell_quote(value)}" for key, value in sorted(env.items())]
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _shell_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")
    return f"\"{escaped}\""
