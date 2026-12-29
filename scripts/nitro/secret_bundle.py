from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from stripe_links import parse_payment_links


# A bundle carries secrets only: credentials and keys. Everything that decides where content goes
# or how it is handled (endpoints, prompts, redaction, plans, prices, feature flags) is measured
# instead: it comes from the image or from deployment/nitro/release/enclave-runtime.json, which the
# release build writes (scripts/nitro/build_release_artifacts.sh).
REQUIRED_ENV_VARS = (
    "PNT_JWT",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "CLAUDE_API_KEY",
    "GOOGLE_API_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "WALLET_HASH_SALT",
    "PII_APPROVAL_HMAC_SECRET",
    "API_KEY_INDEX_PEPPER",
)

OPTIONAL_SECRET_ENV_VARS = (
    "STRIPE_SECRET_KEY",  # not needed when STRIPE_PAYMENT_LINKS sells the plans (stripe_links.py)
    "APPLE_IAP_PRIVATE_KEY",
    "MPP_INTERNAL_SHARED_SECRET",
    "MCP_INTERNAL_SHARED_SECRET",
    "STRIPE_SANDBOX_SECRET_KEY",
    "STRIPE_SANDBOX_WEBHOOK_SECRET",
    "STRIPE_TEST_SECRET_KEY",
    "STRIPE_TEST_WEBHOOK_SECRET",
)

SECRET_ENV_VARS = frozenset(REQUIRED_ENV_VARS + OPTIONAL_SECRET_ENV_VARS)

# Settings the app needs that a bundle used to carry; the measured runtime config must hold them.
MEASURED_REQUIRED_ENV_VARS = (
    "PNT_GATEWAY_HOST",
    "STRIPE_PRICE_ID_BASIC",
    "STRIPE_PRICE_ID_PRO",
    "PLAN_MAX_USD_SPENT_FREE",
    "PLAN_MAX_USD_SPENT_BASIC",
    "PLAN_MAX_USD_SPENT_PRO",
)

APPLE_REQUIRED_ENV_VARS = (
    "APPLE_ISSUER_ID",
    "APPLE_KEY_ID",
    "APPLE_BUNDLE_ID",
)

# Switches that let a request's Host or headers select sandbox storage. They stay off in the
# enclave: neither the bundle nor the measured settings may set them.
SANDBOX_STORAGE_SWITCHES = ("PNT_SANDBOX_STORAGE_ENABLED", "PNT_ALLOW_CLIENT_SANDBOX_HEADER", "PNT_SANDBOX_HOSTS")

# The hosts that PRYV_CLASSICAL_TLS_HOSTS may exempt from hybrid key exchange (secure_openai_client.py).
CLASSICAL_TLS_CANDIDATES = frozenset({"api.pinata.cloud", "api.stripe.com"})


def validate_enclave_settings(settings: Any) -> dict[str, str]:
    """Further measured settings for enclave-runtime.json (ENCLAVE_SETTINGS_FILE in the release
    build): non-secret strings only (the image is not confidential), https:// for every *_URL, never
    security switches or sandbox storage."""
    if not isinstance(settings, dict):
        raise SecretBundleError("Enclave settings must be a JSON object.")
    for key, value in settings.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or not isinstance(value, str):
            raise SecretBundleError(f"Invalid enclave setting: {key!r}")
        if (
            key in SECRET_ENV_VARS
            or "SECRET" in key
            or key in SANDBOX_STORAGE_SWITCHES
            or key.startswith(("NITRO_", "AWS_", "LD_", "PYTHON", "SSL_", "OPENSSL_"))
        ):
            raise SecretBundleError(f"{key} cannot be an enclave setting.")
        if key.endswith("_URL") and not value.startswith("https://"):
            raise SecretBundleError(f"{key} must be an https:// URL.")
    return dict(settings)


def validate_release_settings(settings: Any) -> dict[str, str]:
    """ENCLAVE_SETTINGS_FILE of a release build: also refuses a file that would only show its gaps
    after the cutover, when the old enclave is already gone."""
    settings = validate_enclave_settings(settings)
    origins: dict[str, list[str]] = {}
    for key in ("PUBLIC_WEB_APP_URL", "PRYV_ALLOWED_REDIRECT_ORIGINS", "PRYV_ALLOWED_CORS_ORIGINS"):
        # app.py ignores an entry it cannot use and falls back to http://127.0.0.1:8743.
        origins[key] = [value.strip() for value in settings.get(key, "").split(",")]
        if not all(re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", origin) for origin in origins[key]):
            raise SecretBundleError(f"{key} must name the web app, such as https://www.example.com, without a path.")
    if not set(origins["PUBLIC_WEB_APP_URL"]) <= set(origins["PRYV_ALLOWED_REDIRECT_ORIGINS"]):
        raise SecretBundleError("PRYV_ALLOWED_REDIRECT_ORIGINS must include PUBLIC_WEB_APP_URL.")
    exempt = {host.strip() for host in settings.get("PRYV_CLASSICAL_TLS_HOSTS", "").split(",") if host.strip()}
    if not exempt <= CLASSICAL_TLS_CANDIDATES:
        raise SecretBundleError("PRYV_CLASSICAL_TLS_HOSTS may name only " + ", ".join(sorted(CLASSICAL_TLS_CANDIDATES)) + ".")
    if settings.get("STRIPE_PAYMENT_LINKS"):
        try:
            parse_payment_links(settings["STRIPE_PAYMENT_LINKS"])
        except ValueError as exc:
            raise SecretBundleError(str(exc)) from exc
        if not settings.get("STRIPE_PORTAL_LOGIN_URL"):
            raise SecretBundleError("STRIPE_PAYMENT_LINKS needs STRIPE_PORTAL_LOGIN_URL, where customers cancel.")
    if _is_truthy(settings.get("APPLE_IAP_ENABLED")):
        missing = [key for key in (*APPLE_REQUIRED_ENV_VARS, "APPLE_APP_ID") if not settings.get(key)]
        if missing:
            raise SecretBundleError("Apple purchases are on, but these settings are missing: " + ", ".join(missing))
    return settings


APPLE_PRIVATE_KEY_FILE_ID = "apple_iap_private_key"
DEFAULT_APPLE_PRIVATE_KEY_PATH = "/run/secrets/apple/apple_iap_key.p8"
TLS_CERTIFICATE_FILE_ID = "tls_certificate_chain"
TLS_PRIVATE_KEY_FILE_ID = "tls_private_key"
TLS_CERTIFICATE_RELATIVE_PATH = "tls/fullchain.pem"
TLS_PRIVATE_KEY_RELATIVE_PATH = "tls/private-key.pem"
APPLE_PRIVATE_KEY_RELATIVE_PATH = "apple/apple_iap_key.p8"
# The only files a bundle may write, each at a fixed path below the secret root, so a bundle
# cannot plant anything else (such as runtime state) in the enclave.
SECRET_FILE_PATHS = {
    TLS_CERTIFICATE_FILE_ID: TLS_CERTIFICATE_RELATIVE_PATH,
    TLS_PRIVATE_KEY_FILE_ID: TLS_PRIVATE_KEY_RELATIVE_PATH,
    APPLE_PRIVATE_KEY_FILE_ID: APPLE_PRIVATE_KEY_RELATIVE_PATH,
}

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


def validate_secret_bundle(
    bundle: dict[str, Any],
    *,
    require_enclave_tls: bool = False,
    expected_source_commit: str | None = None,
    expected_tls_spki_pin: str | None = None,
    expected_release_security_epoch: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate a bundle. `runtime_env`, the measured runtime settings (the enclave passes its
    environment), adds the checks that need both: required settings and Apple IAP."""
    env = bundle.get("env")
    if not isinstance(env, dict):
        raise SecretBundleError("Secret bundle must contain an 'env' object.")
    normalized_env: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not key:
            raise SecretBundleError("All env keys must be non-empty strings.")
        if not isinstance(value, str):
            raise SecretBundleError(f"Env var '{key}' must be a string.")
        if key not in SECRET_ENV_VARS:
            raise SecretBundleError(
                f"Env var '{key}' is reserved: a secret bundle carries only allowlisted "
                "secrets, and settings belong to the measured runtime config."
            )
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
        if file_id not in SECRET_FILE_PATHS:
            raise SecretBundleError(f"Secret file '{file_id}' is not a known file id.")
        if not isinstance(spec, dict):
            raise SecretBundleError(f"Secret file '{file_id}' must be an object.")

        path = spec.get("path")
        encoding = spec.get("encoding", "plain")
        content = spec.get("content")
        mode = str(spec.get("mode", "0600"))

        if not isinstance(path, str) or not path:
            raise SecretBundleError(f"Secret file '{file_id}' is missing a valid path.")
        path_obj = Path(path)
        if path_obj.is_absolute() or ".." in path_obj.parts:
            raise SecretBundleError(
                f"Secret file '{file_id}' path must be relative and may not traverse directories."
            )
        if path != SECRET_FILE_PATHS[file_id]:
            raise SecretBundleError(
                f"Secret file '{file_id}' must use the fixed path '{SECRET_FILE_PATHS[file_id]}'."
            )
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

    metadata = bundle.get("metadata", {})
    if not isinstance(metadata, dict):
        raise SecretBundleError("Secret bundle 'metadata' must be an object when provided.")
    normalized_metadata: dict[str, str] = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise SecretBundleError("Secret bundle metadata must contain string keys and values.")
        normalized_metadata[key] = value

    if expected_source_commit:
        source_commit = normalized_metadata.get("sourceCommit", "").lower()
        if source_commit != expected_source_commit.lower():
            raise SecretBundleError(
                "Secret bundle metadata.sourceCommit does not match this enclave build."
            )
    if expected_tls_spki_pin:
        if normalized_metadata.get("tlsSpkiSha256") != expected_tls_spki_pin:
            raise SecretBundleError(
                "Secret bundle metadata.tlsSpkiSha256 does not match this enclave build."
            )
    if expected_release_security_epoch:
        if normalized_metadata.get("releaseSecurityEpoch") != expected_release_security_epoch:
            raise SecretBundleError(
                "Secret bundle metadata.releaseSecurityEpoch does not match this enclave build."
            )

    if require_enclave_tls:
        missing_tls_files = [
            file_id
            for file_id in (TLS_CERTIFICATE_FILE_ID, TLS_PRIVATE_KEY_FILE_ID)
            if file_id not in normalized_files
        ]
        if missing_tls_files:
            raise SecretBundleError(
                "Enclave TLS is required but secret files are missing: "
                + ", ".join(missing_tls_files)
            )
        expected_paths = {
            TLS_CERTIFICATE_FILE_ID: TLS_CERTIFICATE_RELATIVE_PATH,
            TLS_PRIVATE_KEY_FILE_ID: TLS_PRIVATE_KEY_RELATIVE_PATH,
        }
        for file_id, expected_path in expected_paths.items():
            if normalized_files[file_id]["path"] != expected_path:
                raise SecretBundleError(
                    f"Secret file '{file_id}' must use the fixed path '{expected_path}'."
                )
            if not normalized_files[file_id]["content"]:
                raise SecretBundleError(f"Secret file '{file_id}' must not be empty.")
        if normalized_files[TLS_PRIVATE_KEY_FILE_ID]["mode"] != "0600":
            raise SecretBundleError("The enclave TLS private key mode must be 0600.")

    if runtime_env is None:
        return {"env": normalized_env, "files": normalized_files, "metadata": normalized_metadata}
    missing_settings = [key for key in MEASURED_REQUIRED_ENV_VARS if not runtime_env.get(key)]
    if missing_settings:
        raise SecretBundleError(
            "The measured runtime config is missing: " + ", ".join(sorted(missing_settings))
        )
    if not normalized_env.get("STRIPE_SECRET_KEY") and not runtime_env.get("STRIPE_PAYMENT_LINKS"):
        raise SecretBundleError("Nothing can be sold: STRIPE_SECRET_KEY and STRIPE_PAYMENT_LINKS are both missing.")
    settings = {**runtime_env, **normalized_env}
    apple_enabled = _is_truthy(settings.get("APPLE_IAP_ENABLED"))
    if apple_enabled:
        missing_apple = [key for key in APPLE_REQUIRED_ENV_VARS if not settings.get(key)]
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
            not settings.get("APPLE_APP_ID")
            and (
                _normalize_apple_environment(settings.get("APPLE_ENV_DEFAULT")) == "production"
                or _is_truthy(settings.get("APPLE_NOTIFICATIONS_PRODUCTION_ENABLED"))
            )
        ):
            raise SecretBundleError(
                "Apple IAP production mode requires env.APPLE_APP_ID."
            )

    normalized_bundle = {
        "env": normalized_env,
        "files": normalized_files,
        "metadata": normalized_metadata,
    }
    return normalized_bundle


def materialize_secret_bundle(
    bundle: dict[str, Any],
    *,
    default_root: str | os.PathLike[str] = "/",
    require_enclave_tls: bool = False,
    expected_source_commit: str | None = None,
    expected_tls_spki_pin: str | None = None,
    expected_release_security_epoch: str | None = None,
    runtime_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    validated = validate_secret_bundle(
        bundle,
        require_enclave_tls=require_enclave_tls,
        expected_source_commit=expected_source_commit,
        expected_tls_spki_pin=expected_tls_spki_pin,
        expected_release_security_epoch=expected_release_security_epoch,
        runtime_env=runtime_env,
    )
    env = dict(validated["env"])
    apple_enabled = _is_truthy((runtime_env or {}).get("APPLE_IAP_ENABLED"))
    root = Path(default_root).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)

    for file_id, spec in validated["files"].items():
        destination = _resolve_destination(spec["path"], root)
        destination.parent.mkdir(parents=True, exist_ok=True)

        raw_content = spec["content"].encode("utf-8")
        if spec["encoding"] == "base64":
            try:
                data = base64.b64decode(raw_content, validate=True)
            except ValueError as exc:
                raise SecretBundleError(
                    f"Secret file '{file_id}' contains invalid base64 data."
                ) from exc
        else:
            data = raw_content

        destination.write_bytes(data)
        os.chmod(destination, int(spec["mode"], 8))

        if file_id == APPLE_PRIVATE_KEY_FILE_ID:
            env["APPLE_IAP_PRIVATE_KEY_PATH"] = str(destination)
        elif file_id == TLS_CERTIFICATE_FILE_ID:
            env["NITRO_TLS_CERT_PATH"] = str(destination)
        elif file_id == TLS_PRIVATE_KEY_FILE_ID:
            env["NITRO_TLS_KEY_PATH"] = str(destination)

    if (
        apple_enabled
        and not env.get("APPLE_IAP_PRIVATE_KEY_PATH")
        and APPLE_PRIVATE_KEY_FILE_ID not in validated["files"]
    ):
        env["APPLE_IAP_PRIVATE_KEY_PATH"] = DEFAULT_APPLE_PRIVATE_KEY_PATH
    if apple_enabled and not (runtime_env or {}).get("APPLE_IAP_ENABLE_ONLINE_CHECKS"):
        env["APPLE_IAP_ENABLE_ONLINE_CHECKS"] = "true"

    return env


def _resolve_destination(path_value: str, root: Path) -> Path:
    path = Path(path_value)
    if path.is_absolute() or ".." in path.parts:
        raise SecretBundleError("Secret file destinations must remain under the secret root.")
    destination = (root / path).resolve()
    try:
        destination.relative_to(root)
    except ValueError as exc:
        raise SecretBundleError("Secret file destination escaped the secret root.") from exc
    return destination


def dump_env_file(path: str | os.PathLike[str], env: dict[str, str]) -> None:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={_shell_quote(value)}" for key, value in sorted(env.items())]
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _shell_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n")
    return f"\"{escaped}\""
