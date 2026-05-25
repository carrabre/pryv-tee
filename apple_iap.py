"""
Apple In-App Purchase (IAP) helpers.

This module wraps Apple's official Python server library while preserving the
existing Flask + Pinata integration points used by the rest of the app.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import attr
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from plans import APPLE_PRODUCT_TIER_MAP
from utils import DEBUG, now

try:
    from appstoreserverlibrary.api_client import AppStoreServerAPIClient
    from appstoreserverlibrary.models.AutoRenewStatus import AutoRenewStatus
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.models.NotificationHistoryRequest import (
        NotificationHistoryRequest,
    )
    from appstoreserverlibrary.models.NotificationTypeV2 import NotificationTypeV2
    from appstoreserverlibrary.models.Status import Status
    from appstoreserverlibrary.models.Subtype import Subtype
    from appstoreserverlibrary.models.TransactionHistoryRequest import (
        Order,
        TransactionHistoryRequest,
    )
    from appstoreserverlibrary.signed_data_verifier import (
        SignedDataVerifier,
        VerificationException,
        VerificationStatus,
    )

    _OFFICIAL_APPLE_LIBRARY_AVAILABLE = True
except Exception:  # pragma: no cover - exercised via configuration validation
    AppStoreServerAPIClient = None
    AutoRenewStatus = None
    Environment = None
    NotificationHistoryRequest = None
    NotificationTypeV2 = None
    Order = None
    SignedDataVerifier = None
    Status = None
    Subtype = None
    TransactionHistoryRequest = None
    VerificationException = None
    VerificationStatus = None
    _OFFICIAL_APPLE_LIBRARY_AVAILABLE = False


def _env_str(*names: str, default: str = "") -> str:
    for name in names:
        value = os.environ.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _env_bool(*names: str, default: bool = False) -> bool:
    for name in names:
        value = os.environ.get(name)
        if value is None:
            continue
        return str(value).strip().lower() in {"1", "true", "yes", "on"}
    return default


def _env_int(*names: str) -> int | None:
    for name in names:
        value = os.environ.get(name)
        if value is None:
            continue
        try:
            return int(str(value).strip())
        except Exception:
            continue
    return None


# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

APPLE_IAP_ENABLED = _env_bool("APPLE_IAP_ENABLED", default=False)

APPLE_BUNDLE_ID = _env_str("APPLE_BUNDLE_ID", "APPLE_APP_BUNDLE_ID", default="")
APPLE_APP_BUNDLE_ID = APPLE_BUNDLE_ID  # Backwards-compat alias

APPLE_KEY_ID = _env_str("APPLE_KEY_ID", "APPLE_IAP_KEY_ID", default="")
APPLE_ISSUER_ID = _env_str("APPLE_ISSUER_ID", "APPLE_IAP_ISSUER_ID", default="")
APPLE_APP_ID = _env_int("APPLE_APP_ID", "APPLE_APPLE_ID")

APPLE_IAP_PRIVATE_KEY_PATH = _env_str(
    "APPLE_IAP_PRIVATE_KEY_PATH",
    "APPLE_PRIVATE_KEY_PATH",
    default="",
)
APPLE_IAP_PRIVATE_KEY = _env_str("APPLE_IAP_PRIVATE_KEY", default="")
APPLE_ROOT_CERT_DIR = _env_str(
    "APPLE_ROOT_CERT_DIR",
    default="/run/secrets/apple/root_certs",
)
_BUNDLED_APPLE_ROOT_CERT_DIR = Path(__file__).resolve().parent / "apple-secrets" / "root_certs"

APPLE_ENV_DEFAULT = _env_str("APPLE_ENV_DEFAULT", default="Production")

APPLE_NOTIFICATIONS_SANDBOX_ENABLED = _env_bool(
    "APPLE_NOTIFICATIONS_SANDBOX_ENABLED", default=True
)
APPLE_NOTIFICATIONS_PRODUCTION_ENABLED = _env_bool(
    "APPLE_NOTIFICATIONS_PRODUCTION_ENABLED", default=True
)

APPLE_ALLOW_SANDBOX_UNSAFE = _env_bool(
    "APPLE_IAP_ALLOW_UNSAFE_SANDBOX",
    "APPLE_ALLOW_SANDBOX_UNSAFE",
    default=False,
)
APPLE_IAP_ENABLE_ONLINE_CHECKS = _env_bool(
    "APPLE_IAP_ENABLE_ONLINE_CHECKS",
    default=True,
)
APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK = _env_bool(
    "APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK",
    default=False,
)

# Deprecated compatibility only. The notification route no longer relies on a
# custom shared secret.
APPLE_IAP_NOTIFICATION_SECRET = _env_str("APPLE_IAP_NOTIFICATION_SECRET", default="")

APPLE_ACTIVE_STATUSES = {"active", "grace_period", "billing_retry"}
APPLE_TERMINAL_STATUSES = {"expired", "revoked", "refunded"}
APPLE_LOCAL_TESTING_UNSUPPORTED_MESSAGE = (
    "Xcode/local StoreKit transactions are not supported by this backend. "
    "Use a real Apple Sandbox or TestFlight purchase instead."
)

_APPLE_RUNTIME_LOCK = threading.RLock()
_APPLE_ROOT_CERTS_CACHE: list[bytes] | None = None
_APPLE_VERIFIERS: dict[str, SignedDataVerifier] = {}
_APPLE_API_CLIENTS: dict[str, AppStoreServerAPIClient] = {}
_APPLE_DEGRADED_VALIDATION_WARNED = False


def dbg_apple(*args):
    return None


@dataclass
class AppleEntitlement:
    provider: str
    subscription_id: str
    latest_transaction_id: str
    original_transaction_id: str
    product_id: str
    tier: str
    status: str
    normalized_status: str
    current_period_start_ms: int
    current_period_end_ms: int
    expires_at_ms: int
    grace_period_expires_at_ms: int | None
    auto_renew_status: bool | None
    environment: str
    subscription_group_identifier: str | None
    app_account_token: str | None
    apple_status: str | None
    last_seen_at_ms: int
    raw_signed_transaction: str
    raw_signed_renewal_info: str
    raw_signed_notification: str


@dataclass
class AppleVerificationDiagnostics:
    environment: str
    verifier_mode: str
    online_checks_enabled: bool
    used_fallback: bool
    bundle_id_configured: bool
    requested_environment: str | None = None
    detected_environment: str | None = None
    attempted_environments: tuple[str, ...] = ()
    retried_environment: str | None = None
    used_alternate_environment: bool = False
    retry_reason: str | None = None
    bundle_id_present: bool | None = None
    bundle_id_matched: bool | None = None
    verification_status: str | None = None
    retryable: bool = False

    def to_log_payload(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "verifier_mode": self.verifier_mode,
            "online_checks_enabled": self.online_checks_enabled,
            "used_fallback": self.used_fallback,
            "requested_environment": self.requested_environment,
            "detected_environment": self.detected_environment,
            "attempted_environments": list(self.attempted_environments),
            "retried_environment": self.retried_environment,
            "used_alternate_environment": self.used_alternate_environment,
            "retry_reason": self.retry_reason,
            "bundle_id_configured": self.bundle_id_configured,
            "bundle_id_present": self.bundle_id_present,
            "bundle_id_matched": self.bundle_id_matched,
            "verification_status": self.verification_status,
            "retryable": self.retryable,
        }


class AppleVerificationError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool,
        environment: str,
        verification_status: str | None = None,
        diagnostics: AppleVerificationDiagnostics | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.environment = environment
        self.verification_status = verification_status
        self.diagnostics = diagnostics

    def to_response(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": str(self),
            "code": self.code,
            "retryable": self.retryable,
            "environment": self.environment,
        }
        if self.verification_status:
            payload["verificationStatus"] = self.verification_status
        if self.diagnostics:
            if self.diagnostics.requested_environment:
                payload["requestedEnvironment"] = self.diagnostics.requested_environment
            if self.diagnostics.detected_environment:
                payload["detectedEnvironment"] = self.diagnostics.detected_environment
            if self.diagnostics.attempted_environments:
                payload["attemptedEnvironments"] = list(
                    self.diagnostics.attempted_environments
                )
            if self.diagnostics.retried_environment:
                payload["retriedEnvironment"] = self.diagnostics.retried_environment
        return payload


def _normalize_environment_name(environment: Any) -> str:
    if Environment is not None and isinstance(environment, Environment):
        return str(environment.value)
    text = str(environment or "").strip()
    if not text:
        return "Production"
    normalized = text.lower()
    if normalized in {"sandbox"}:
        return "Sandbox"
    if normalized in {"xcode"}:
        return "Xcode"
    if normalized in {"localtesting", "local_testing"}:
        return "LocalTesting"
    return "Production"


def _coerce_environment(environment: Any):
    if Environment is None:
        return None
    normalized = _normalize_environment_name(environment)
    if normalized == "Sandbox":
        return Environment.SANDBOX
    if normalized == "Xcode":
        return Environment.XCODE
    if normalized == "LocalTesting":
        return Environment.LOCAL_TESTING
    return Environment.PRODUCTION


def _environment_supports_official_verification(environment: str) -> bool:
    return environment in {"Production", "Sandbox"}


def _unsafe_local_verification_allowed(environment: str, allow_unsafe_fallback: bool) -> bool:
    if environment not in {"Xcode", "LocalTesting"}:
        return False
    if not DEBUG:
        return False
    return bool(allow_unsafe_fallback or APPLE_ALLOW_SANDBOX_UNSAFE)


def _retryable_sandbox_fallback_allowed(
    environment: str,
    verification_error: AppleVerificationError,
) -> bool:
    return (
        environment == "Sandbox"
        and verification_error.retryable
        and APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK
    )


def get_allowed_product_ids() -> list[str]:
    return sorted(APPLE_PRODUCT_TIER_MAP.keys())


def _product_tier(product_id: str | None) -> str:
    if not product_id:
        return "basic"
    return APPLE_PRODUCT_TIER_MAP.get(product_id, "basic")


def _normalize_auto_renew_status(value: Any) -> bool | None:
    if value is None:
        return None
    try:
        if AutoRenewStatus is not None and isinstance(value, AutoRenewStatus):
            return value == AutoRenewStatus.ON
    except Exception:
        pass
    if isinstance(value, bool):
        return value
    try:
        return int(value) == 1
    except Exception:
        return None


def _enum_name(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "name") and isinstance(getattr(value, "name"), str):
        return getattr(value, "name")
    if hasattr(value, "value") and isinstance(getattr(value, "value"), str):
        return getattr(value, "value")
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return None


def _attr_to_dict(value: Any) -> Any:
    if value is None:
        return None
    if attr.has(value.__class__):
        return {field.name: _attr_to_dict(getattr(value, field.name)) for field in attr.fields(value.__class__)}
    if isinstance(value, list):
        return [_attr_to_dict(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_attr_to_dict(item) for item in value)
    if hasattr(value, "value"):
        enum_value = getattr(value, "value")
        if isinstance(enum_value, (str, int, float, bool)) or enum_value is None:
            return enum_value
    return value


def _load_private_key_bytes() -> bytes:
    if APPLE_IAP_PRIVATE_KEY_PATH:
        private_key_path = Path(APPLE_IAP_PRIVATE_KEY_PATH)
        if private_key_path.exists():
            return private_key_path.read_bytes()
    if APPLE_IAP_PRIVATE_KEY:
        private_key = APPLE_IAP_PRIVATE_KEY
        for _ in range(4):
            normalized_key = (
                private_key.replace("\\r\\n", "\n")
                .replace("\\n", "\n")
                .replace("\\\n", "\n")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
            if normalized_key == private_key:
                break
            private_key = normalized_key
        return private_key.encode("utf-8")
    raise ValueError("Apple private key not configured")


def _resolve_apple_root_cert_dir() -> Path | None:
    candidates: list[Path] = []
    if APPLE_ROOT_CERT_DIR:
        candidates.append(Path(APPLE_ROOT_CERT_DIR))
    candidates.append(_BUNDLED_APPLE_ROOT_CERT_DIR)

    seen: set[str] = set()
    for candidate in candidates:
        marker = str(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        if candidate.is_dir():
            return candidate
    return None


def _normalize_root_certificate_bytes(path: Path, raw: bytes) -> bytes | None:
    try:
        stripped = raw.lstrip()
        if stripped.startswith(b"-----BEGIN CERTIFICATE-----"):
            cert = x509.load_pem_x509_certificate(raw)
        else:
            cert = x509.load_der_x509_certificate(raw)
        return cert.public_bytes(serialization.Encoding.DER)
    except Exception as exc:
        dbg_apple("Skipping invalid Apple root certificate", str(path), str(exc))
        return None


def load_root_certificates() -> list[bytes]:
    global _APPLE_ROOT_CERTS_CACHE
    with _APPLE_RUNTIME_LOCK:
        if _APPLE_ROOT_CERTS_CACHE is not None:
            return list(_APPLE_ROOT_CERTS_CACHE)
        cert_dir = _resolve_apple_root_cert_dir()
        certs: list[bytes] = []
        if cert_dir is not None:
            for path in sorted(cert_dir.iterdir()):
                if path.suffix.lower() not in {".cer", ".crt", ".der", ".pem"}:
                    continue
                normalized = _normalize_root_certificate_bytes(path, path.read_bytes())
                if normalized is not None:
                    certs.append(normalized)
        if not certs:
            raise ValueError("No Apple root certificates found in configured or bundled locations")
        _APPLE_ROOT_CERTS_CACHE = certs
        return list(certs)


def _online_checks_enabled_for_environment(environment: Any) -> bool:
    # Sandbox transactions are often replayed from a historical signedDate, and
    # enclave egress makes OCSP checks a poor fit for local sandbox debugging.
    return bool(APPLE_IAP_ENABLE_ONLINE_CHECKS) and _normalize_environment_name(environment) == "Production"


def _require_official_library() -> None:
    if not _OFFICIAL_APPLE_LIBRARY_AVAILABLE:
        raise RuntimeError(
            "Apple official server library not installed. Add app-store-server-library to the environment."
        )


def _verifier_cache_key(environment: str) -> str:
    return _normalize_environment_name(environment)


def _get_verifier(environment: Any) -> SignedDataVerifier:
    _require_official_library()
    environment_name = _normalize_environment_name(environment)
    if not _environment_supports_official_verification(environment_name):
        raise ValueError(f"Official Apple verification is not available for {environment_name}")
    with _APPLE_RUNTIME_LOCK:
        cached = _APPLE_VERIFIERS.get(environment_name)
        if cached is not None:
            return cached
        env_enum = _coerce_environment(environment_name)
        app_apple_id = APPLE_APP_ID if environment_name == "Production" else None
        verifier = SignedDataVerifier(
            root_certificates=load_root_certificates(),
            enable_online_checks=_online_checks_enabled_for_environment(environment_name),
            environment=env_enum,
            bundle_id=APPLE_BUNDLE_ID,
            app_apple_id=app_apple_id,
        )
        _APPLE_VERIFIERS[environment_name] = verifier
        return verifier


def _get_api_client(environment: Any) -> AppStoreServerAPIClient:
    _require_official_library()
    environment_name = _normalize_environment_name(environment)
    if not _environment_supports_official_verification(environment_name):
        raise ValueError(f"Official Apple API client is not available for {environment_name}")
    with _APPLE_RUNTIME_LOCK:
        cached = _APPLE_API_CLIENTS.get(environment_name)
        if cached is not None:
            return cached
        env_enum = _coerce_environment(environment_name)
        client = AppStoreServerAPIClient(
            _load_private_key_bytes(),
            APPLE_KEY_ID,
            APPLE_ISSUER_ID,
            APPLE_BUNDLE_ID,
            env_enum,
        )
        _APPLE_API_CLIENTS[environment_name] = client
        return client


def _apple_iap_prerequisite_issues() -> list[str]:
    issues: list[str] = []
    if not _OFFICIAL_APPLE_LIBRARY_AVAILABLE:
        issues.append("Apple official server library is not installed")
    if not APPLE_BUNDLE_ID:
        issues.append("APPLE_BUNDLE_ID is required")
    if not APPLE_KEY_ID:
        issues.append("APPLE_KEY_ID is required")
    if not APPLE_ISSUER_ID:
        issues.append("APPLE_ISSUER_ID is required")
    if not (APPLE_IAP_PRIVATE_KEY_PATH or APPLE_IAP_PRIVATE_KEY):
        issues.append("APPLE_IAP_PRIVATE_KEY_PATH or APPLE_IAP_PRIVATE_KEY is required")
    if not APPLE_ROOT_CERT_DIR:
        issues.append("APPLE_ROOT_CERT_DIR is required")
    if (
        APPLE_APP_ID is None
        and (
            _normalize_environment_name(APPLE_ENV_DEFAULT) == "Production"
            or APPLE_NOTIFICATIONS_PRODUCTION_ENABLED
        )
    ):
        issues.append("APPLE_APP_ID is required")
    return issues


def _apple_iap_path_issues() -> list[str]:
    issues: list[str] = []
    if (
        APPLE_IAP_PRIVATE_KEY_PATH
        and not Path(APPLE_IAP_PRIVATE_KEY_PATH).exists()
        and not APPLE_IAP_PRIVATE_KEY
    ):
        issues.append(f"Apple private key path not found: {APPLE_IAP_PRIVATE_KEY_PATH}")
    if APPLE_ROOT_CERT_DIR and _resolve_apple_root_cert_dir() is None:
        issues.append(f"Apple root certificate directory not found: {APPLE_ROOT_CERT_DIR}")
    return issues


def _warn_local_debug_degraded_validation(prerequisite_issues: list[str]) -> None:
    global _APPLE_DEGRADED_VALIDATION_WARNED
    with _APPLE_RUNTIME_LOCK:
        if _APPLE_DEGRADED_VALIDATION_WARNED:
            return
        _APPLE_DEGRADED_VALIDATION_WARNED = True
    dbg_apple(
        "WARNING: Apple IAP local debug startup is using degraded validation. "
        "Official verification, notifications, and reconciliation remain unavailable "
        "until the Apple private key and root certificates are configured."
    )
    if prerequisite_issues:
        dbg_apple("Missing official Apple IAP prerequisites:", prerequisite_issues)


def validate_apple_iap_configuration() -> list[str]:
    if not APPLE_IAP_ENABLED:
        return []

    prerequisite_issues = _apple_iap_prerequisite_issues()
    if DEBUG and prerequisite_issues:
        if "APPLE_BUNDLE_ID is required" in prerequisite_issues:
            return ["APPLE_BUNDLE_ID is required"]
        _warn_local_debug_degraded_validation(prerequisite_issues)
        return []

    return prerequisite_issues + _apple_iap_path_issues()


def decode_jws_payload_unsafe(signed_jws: str) -> dict:
    if not signed_jws:
        raise ValueError("Empty JWS")
    parts = signed_jws.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid JWS format")
    try:
        payload_b64 = parts[1]
        padding = 4 - len(payload_b64) % 4
        if padding != 4:
            payload_b64 += "=" * padding
        payload_data = base64.urlsafe_b64decode(payload_b64)
        return json.loads(payload_data)
    except Exception as exc:
        raise ValueError(f"Failed to decode JWS payload: {exc}") from exc


def _decode_official_signed_transaction(
    signed_transaction: str,
    *,
    environment: str,
):
    verifier = _get_verifier(environment)
    return verifier.verify_and_decode_signed_transaction(signed_transaction)


def _decode_official_notification(
    signed_payload: str,
    *,
    environment: str,
):
    verifier = _get_verifier(environment)
    return verifier.verify_and_decode_notification(signed_payload)


def _decode_official_renewal_info(
    signed_renewal_info: str,
    *,
    environment: str,
):
    verifier = _get_verifier(environment)
    return verifier.verify_and_decode_renewal_info(signed_renewal_info)


def _verification_status_name(value: Any) -> str | None:
    if value is None:
        return None
    if VerificationStatus is not None and isinstance(value, VerificationStatus):
        return value.name.lower()
    name = getattr(value, "name", None)
    if isinstance(name, str) and name:
        return name.lower()
    if isinstance(value, str) and value:
        return value.strip().lower()
    return None


def _make_verification_diagnostics(environment: str) -> AppleVerificationDiagnostics:
    return AppleVerificationDiagnostics(
        environment=environment,
        verifier_mode=(
            "official" if _environment_supports_official_verification(environment) else "unsafe_local"
        ),
        online_checks_enabled=_online_checks_enabled_for_environment(environment),
        used_fallback=False,
        bundle_id_configured=bool(APPLE_BUNDLE_ID),
        requested_environment=environment,
        attempted_environments=(environment,),
    )


def _update_attempted_environments(
    diagnostics: AppleVerificationDiagnostics,
    *environments: str | None,
) -> None:
    attempts: list[str] = []
    for environment in environments:
        normalized = _normalize_environment_name(environment)
        if not environment or not normalized:
            continue
        if normalized not in attempts:
            attempts.append(normalized)
    diagnostics.attempted_environments = tuple(attempts)


def _extract_environment_hint_from_signed_transaction(
    signed_transaction: str,
) -> str | None:
    try:
        payload = decode_jws_payload_unsafe(signed_transaction)
    except Exception:
        return None
    raw_environment = payload.get("environment")
    if not isinstance(raw_environment, str) or not raw_environment.strip():
        return None
    normalized = raw_environment.strip().lower()
    if normalized == "sandbox":
        return "Sandbox"
    if normalized == "production":
        return "Production"
    if normalized == "xcode":
        return "Xcode"
    if normalized in {"localtesting", "local_testing"}:
        return "LocalTesting"
    return None


def _alternate_official_environment(environment: str) -> str | None:
    normalized = _normalize_environment_name(environment)
    if normalized == "Sandbox":
        return "Production"
    if normalized == "Production":
        return "Sandbox"
    return None


_ENVIRONMENT_SENSITIVE_VERIFICATION_STATUSES = {
    "invalid_certificate",
    "invalid_chain",
    "invalid_chain_length",
    "invalid_environment",
    "verification_failure",
}


def _get_environment_retry_target(
    signed_transaction: str,
    *,
    requested_environment: str,
    verification_error: AppleVerificationError,
    diagnostics: AppleVerificationDiagnostics,
) -> str | None:
    if verification_error.retryable:
        return None
    normalized_requested_environment = _normalize_environment_name(requested_environment)
    if not _environment_supports_official_verification(normalized_requested_environment):
        return None
    if (
        verification_error.verification_status
        not in _ENVIRONMENT_SENSITIVE_VERIFICATION_STATUSES
    ):
        return None

    hinted_environment = _extract_environment_hint_from_signed_transaction(
        signed_transaction
    )
    if hinted_environment:
        diagnostics.detected_environment = hinted_environment
        if not _environment_supports_official_verification(hinted_environment):
            return None
        if hinted_environment != normalized_requested_environment:
            return hinted_environment
        return None
    return _alternate_official_environment(normalized_requested_environment)


def _record_bundle_id_validation(
    diagnostics: AppleVerificationDiagnostics,
    payload_bundle_id: Any,
) -> None:
    bundle_id = str(payload_bundle_id).strip() if payload_bundle_id is not None else ""
    diagnostics.bundle_id_present = bool(bundle_id)
    if not APPLE_BUNDLE_ID:
        diagnostics.bundle_id_matched = None
        return
    diagnostics.bundle_id_matched = bundle_id == APPLE_BUNDLE_ID
    if not bundle_id or bundle_id != APPLE_BUNDLE_ID:
        raise ValueError("Bundle ID mismatch")


def _classify_verification_exception(
    exc: Exception,
    *,
    environment: str,
    diagnostics: AppleVerificationDiagnostics,
) -> AppleVerificationError | None:
    if VerificationException is not None and isinstance(exc, VerificationException):
        status_name = _verification_status_name(getattr(exc, "status", None))
        diagnostics.verification_status = status_name
        diagnostics.retryable = status_name == "retryable_verification_failure"
        if diagnostics.retryable:
            return AppleVerificationError(
                "Apple server verification is temporarily unavailable. Please try again shortly.",
                code="APPLE_VERIFICATION_RETRYABLE",
                retryable=True,
                environment=environment,
                verification_status=status_name,
                diagnostics=diagnostics,
            )
        return AppleVerificationError(
            str(exc),
            code="APPLE_VERIFICATION_INVALID",
            retryable=False,
            environment=environment,
            verification_status=status_name,
            diagnostics=diagnostics,
        )
    if isinstance(exc, ValueError):
        return AppleVerificationError(
            str(exc),
            code="APPLE_VERIFICATION_INVALID",
            retryable=False,
            environment=environment,
            verification_status=diagnostics.verification_status,
            diagnostics=diagnostics,
        )
    return None


def _unsafe_transaction_from_payload(payload: dict[str, Any]):
    return type("UnsafeAppleTransaction", (), payload)()


def verify_jws_and_decode(
    signed_transaction: str,
    allow_unsafe_fallback: bool = False,
    environment: str = "Production",
) -> dict:
    if not signed_transaction:
        raise ValueError("Empty signed transaction")
    environment_name = _normalize_environment_name(environment)
    if _environment_supports_official_verification(environment_name):
        try:
            decoded = _decode_official_signed_transaction(
                signed_transaction,
                environment=environment_name,
            )
            return _attr_to_dict(decoded) or {}
        except Exception:
            if _unsafe_local_verification_allowed(environment_name, allow_unsafe_fallback):
                return decode_jws_payload_unsafe(signed_transaction)
            raise
    if _unsafe_local_verification_allowed(environment_name, allow_unsafe_fallback):
        return decode_jws_payload_unsafe(signed_transaction)
    raise ValueError(f"Unsupported Apple transaction environment: {environment_name}")


def _status_from_components(
    *,
    status: Any = None,
    transaction: Any = None,
    renewal: Any = None,
    notification_type: str | None = None,
    subtype: str | None = None,
    expires_at_ms: int = 0,
    grace_period_expires_at_ms: int | None = None,
) -> tuple[str, str | None]:
    notification_type = _enum_name(notification_type) or notification_type
    subtype = _enum_name(subtype) or subtype
    status_name = _enum_name(status)

    if notification_type in {"REFUND", "REFUND_REVERSED", "CONSUMPTION_REQUEST"}:
        return "refunded", status_name or notification_type
    if notification_type == "REVOKE" or getattr(transaction, "revocationDate", None):
        return "revoked", status_name or notification_type or "REVOKED"

    if status is not None and Status is not None:
        try:
            if status == Status.ACTIVE:
                return "active", "ACTIVE"
            if status == Status.BILLING_GRACE_PERIOD:
                return "grace_period", "BILLING_GRACE_PERIOD"
            if status == Status.BILLING_RETRY:
                return "billing_retry", "BILLING_RETRY"
            if status == Status.EXPIRED:
                return "expired", "EXPIRED"
            if status == Status.REVOKED:
                return "revoked", "REVOKED"
        except Exception:
            pass

    now_ms = now()
    if grace_period_expires_at_ms and grace_period_expires_at_ms > now_ms:
        return "grace_period", status_name or subtype or "GRACE_PERIOD"

    if getattr(renewal, "isInBillingRetryPeriod", None):
        return "billing_retry", status_name or subtype or "BILLING_RETRY"

    if notification_type == "DID_FAIL_TO_RENEW" and subtype == "GRACE_PERIOD":
        return "grace_period", status_name or "BILLING_GRACE_PERIOD"
    if notification_type == "DID_FAIL_TO_RENEW":
        return "billing_retry", status_name or "BILLING_RETRY"
    if notification_type == "GRACE_PERIOD_EXPIRED":
        return "expired", status_name or "GRACE_PERIOD_EXPIRED"
    if notification_type == "EXPIRED":
        return "expired", status_name or "EXPIRED"

    if expires_at_ms:
        if expires_at_ms > now_ms:
            return "active", status_name or "ACTIVE"
        return "expired", status_name or "EXPIRED"

    return "unknown", status_name


def _validated_product_id(
    *,
    verified_product_id: str | None,
    fallback_product_id: str | None,
) -> str:
    product_id = verified_product_id or fallback_product_id or ""
    if not product_id:
        raise ValueError("Apple transaction missing productId")
    if product_id not in APPLE_PRODUCT_TIER_MAP:
        raise ValueError(f"Apple productId is not allowed: {product_id}")
    return product_id


def _coerce_apple_timestamp_ms(value: Any) -> int | None:
    if value is None:
        return None
    if hasattr(value, "timestamp") and callable(value.timestamp):
        return int(value.timestamp() * 1000)
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        timestamp = int(value)
    except (TypeError, ValueError, OverflowError):
        return None

    magnitude = abs(timestamp)
    if magnitude >= 10_000_000_000_000_000:
        return timestamp // 1_000_000
    if magnitude >= 10_000_000_000_000:
        return timestamp // 1_000
    if 0 < magnitude < 10_000_000_000:
        return timestamp * 1000
    return timestamp


def build_entitlement_from_decoded(
    *,
    transaction: Any = None,
    renewal: Any = None,
    status: Any = None,
    notification_type: str | None = None,
    subtype: str | None = None,
    fallback_product_id: str | None = None,
    raw_signed_transaction: str = "",
    raw_signed_renewal_info: str = "",
    raw_signed_notification: str = "",
) -> AppleEntitlement:
    original_transaction_id = (
        getattr(transaction, "originalTransactionId", None)
        or getattr(renewal, "originalTransactionId", None)
        or getattr(transaction, "transactionId", None)
        or ""
    )
    latest_transaction_id = (
        getattr(transaction, "transactionId", None)
        or getattr(transaction, "webOrderLineItemId", None)
        or getattr(transaction, "appTransactionId", None)
        or original_transaction_id
        or ""
    )
    environment = _normalize_environment_name(
        getattr(transaction, "environment", None)
        or getattr(renewal, "environment", None)
        or APPLE_ENV_DEFAULT
    )
    product_id = _validated_product_id(
        verified_product_id=(
            getattr(transaction, "productId", None)
            or getattr(renewal, "autoRenewProductId", None)
            or getattr(renewal, "productId", None)
        ),
        fallback_product_id=fallback_product_id,
    )
    tier = _product_tier(product_id)
    current_period_start_ms = _coerce_apple_timestamp_ms(
        getattr(transaction, "purchaseDate", None)
        or getattr(renewal, "recentSubscriptionStartDate", None)
        or 0
    ) or 0
    expires_at_ms = _coerce_apple_timestamp_ms(
        getattr(transaction, "expiresDate", None)
        or getattr(renewal, "renewalDate", None)
        or 0
    ) or 0
    grace_period_expires_at_ms_raw = getattr(renewal, "gracePeriodExpiresDate", None)
    grace_period_expires_at_ms = _coerce_apple_timestamp_ms(
        grace_period_expires_at_ms_raw
    )
    normalized_status, apple_status = _status_from_components(
        status=status,
        transaction=transaction,
        renewal=renewal,
        notification_type=notification_type,
        subtype=subtype,
        expires_at_ms=expires_at_ms,
        grace_period_expires_at_ms=grace_period_expires_at_ms,
    )
    app_account_token = (
        getattr(transaction, "appAccountToken", None)
        or getattr(renewal, "appAccountToken", None)
    )
    subscription_group_identifier = getattr(
        transaction, "subscriptionGroupIdentifier", None
    )
    return AppleEntitlement(
        provider="apple",
        subscription_id=str(latest_transaction_id or original_transaction_id or ""),
        latest_transaction_id=str(latest_transaction_id or original_transaction_id or ""),
        original_transaction_id=str(original_transaction_id or latest_transaction_id or ""),
        product_id=product_id,
        tier=tier,
        status=normalized_status,
        normalized_status=normalized_status,
        current_period_start_ms=current_period_start_ms,
        current_period_end_ms=expires_at_ms,
        expires_at_ms=expires_at_ms,
        grace_period_expires_at_ms=grace_period_expires_at_ms,
        auto_renew_status=_normalize_auto_renew_status(
            getattr(renewal, "autoRenewStatus", None)
        ),
        environment=environment,
        subscription_group_identifier=str(subscription_group_identifier)
        if subscription_group_identifier is not None
        else None,
        app_account_token=str(app_account_token) if app_account_token else None,
        apple_status=apple_status,
        last_seen_at_ms=_coerce_apple_timestamp_ms(
            getattr(transaction, "signedDate", None)
            or getattr(renewal, "signedDate", None)
            or now()
        )
        or now(),
        raw_signed_transaction=raw_signed_transaction,
        raw_signed_renewal_info=raw_signed_renewal_info,
        raw_signed_notification=raw_signed_notification,
    )


def normalize_from_signed_transaction(
    signed_transaction: str,
    product_id: str,
    environment: str = "Production",
) -> AppleEntitlement:
    entitlement, _diagnostics = normalize_from_signed_transaction_with_diagnostics(
        signed_transaction,
        product_id,
        environment,
    )
    return entitlement


def normalize_from_signed_transaction_with_diagnostics(
    signed_transaction: str,
    product_id: str,
    environment: str = "Production",
) -> tuple[AppleEntitlement, AppleVerificationDiagnostics]:
    if not signed_transaction:
        raise ValueError("signedTransaction is required")
    environment_name = _normalize_environment_name(environment)
    diagnostics = _make_verification_diagnostics(environment_name)
    detected_environment = _extract_environment_hint_from_signed_transaction(
        signed_transaction
    )
    diagnostics.detected_environment = detected_environment
    if detected_environment in {"Xcode", "LocalTesting"}:
        raise AppleVerificationError(
            APPLE_LOCAL_TESTING_UNSUPPORTED_MESSAGE,
            code="APPLE_LOCAL_TESTING_UNSUPPORTED",
            retryable=False,
            environment=detected_environment,
            diagnostics=diagnostics,
        )
    if _environment_supports_official_verification(environment_name):
        try:
            transaction = _decode_official_signed_transaction(
                signed_transaction,
                environment=environment_name,
            )
            diagnostics.environment = environment_name
            diagnostics.detected_environment = detected_environment or environment_name
            _record_bundle_id_validation(diagnostics, getattr(transaction, "bundleId", None))
            return (
                build_entitlement_from_decoded(
                    transaction=transaction,
                    fallback_product_id=product_id,
                    raw_signed_transaction=signed_transaction,
                ),
                diagnostics,
            )
        except Exception as exc:
            classified = _classify_verification_exception(
                exc,
                environment=environment_name,
                diagnostics=diagnostics,
            )
            if classified is not None and _retryable_sandbox_fallback_allowed(environment_name, classified):
                payload = decode_jws_payload_unsafe(signed_transaction)
                diagnostics.verifier_mode = "sandbox_retryable_fallback"
                diagnostics.used_fallback = True
                detected_environment = _extract_environment_hint_from_signed_transaction(
                    signed_transaction
                )
                diagnostics.detected_environment = detected_environment or environment_name
                _record_bundle_id_validation(diagnostics, payload.get("bundleId"))
                return (
                    build_entitlement_from_decoded(
                        transaction=_unsafe_transaction_from_payload(payload),
                        fallback_product_id=product_id,
                        raw_signed_transaction=signed_transaction,
                    ),
                    diagnostics,
                )
            if classified is not None:
                retry_environment = _get_environment_retry_target(
                    signed_transaction,
                    requested_environment=environment_name,
                    verification_error=classified,
                    diagnostics=diagnostics,
                )
                if retry_environment and retry_environment != environment_name:
                    diagnostics.used_alternate_environment = True
                    diagnostics.retried_environment = retry_environment
                    diagnostics.retry_reason = (
                        classified.verification_status or classified.code
                    )
                    _update_attempted_environments(
                        diagnostics, environment_name, retry_environment
                    )
                    try:
                        transaction = _decode_official_signed_transaction(
                            signed_transaction,
                            environment=retry_environment,
                        )
                        diagnostics.environment = retry_environment
                        diagnostics.verifier_mode = "official_environment_retry"
                        diagnostics.verification_status = None
                        diagnostics.retryable = False
                        detected_environment = _extract_environment_hint_from_signed_transaction(
                            signed_transaction
                        )
                        diagnostics.detected_environment = (
                            detected_environment or retry_environment
                        )
                        _record_bundle_id_validation(
                            diagnostics, getattr(transaction, "bundleId", None)
                        )
                        return (
                            build_entitlement_from_decoded(
                                transaction=transaction,
                                fallback_product_id=product_id,
                                raw_signed_transaction=signed_transaction,
                            ),
                            diagnostics,
                        )
                    except Exception as retry_exc:
                        diagnostics.environment = retry_environment
                        diagnostics.verifier_mode = "official_environment_retry_failed"
                        retry_classified = _classify_verification_exception(
                            retry_exc,
                            environment=retry_environment,
                            diagnostics=diagnostics,
                        )
                        if retry_classified is not None:
                            raise retry_classified from retry_exc
                        raise
                raise classified from exc
            if not _unsafe_local_verification_allowed(environment_name, allow_unsafe_fallback=True):
                raise
    if _unsafe_local_verification_allowed(environment_name, allow_unsafe_fallback=True):
        payload = verify_jws_and_decode(
            signed_transaction,
            allow_unsafe_fallback=True,
            environment=environment_name,
        )
        diagnostics.verifier_mode = "unsafe_local"
        diagnostics.used_fallback = True
        _record_bundle_id_validation(diagnostics, payload.get("bundleId"))
        return (
            build_entitlement_from_decoded(
                transaction=_unsafe_transaction_from_payload(payload),
                fallback_product_id=product_id,
                raw_signed_transaction=signed_transaction,
            ),
            diagnostics,
        )
    raise AppleVerificationError(
        APPLE_LOCAL_TESTING_UNSUPPORTED_MESSAGE,
        code="APPLE_LOCAL_TESTING_UNSUPPORTED",
        retryable=False,
        environment=environment_name,
        diagnostics=diagnostics,
    )


def extract_transaction_id_from_jws(signed_transaction: str) -> Optional[str]:
    try:
        payload = decode_jws_payload_unsafe(signed_transaction)
        return payload.get("originalTransactionId") or payload.get("transactionId")
    except Exception as exc:
        dbg_apple("Failed to extract transaction id from JWS", str(exc))
        return None


def _entitlement_rank(entitlement: AppleEntitlement) -> tuple[int, int, int]:
    status_rank = {
        "active": 5,
        "grace_period": 4,
        "billing_retry": 3,
        "unknown": 2,
        "expired": 1,
        "revoked": 0,
        "refunded": 0,
    }.get(entitlement.normalized_status, 0)
    return (
        status_rank,
        int(entitlement.expires_at_ms or 0),
        int(entitlement.last_seen_at_ms or 0),
    )


def select_best_entitlement(
    *entitlements: AppleEntitlement | None,
) -> AppleEntitlement | None:
    candidates = [entitlement for entitlement in entitlements if entitlement is not None]
    if not candidates:
        return None
    return max(candidates, key=_entitlement_rank)


def fetch_latest_apple_entitlement(
    original_transaction_id: str,
    environment: str = "Production",
) -> Optional[AppleEntitlement]:
    if not original_transaction_id:
        return None
    environment_name = _normalize_environment_name(environment)
    client = _get_api_client(environment_name)
    verifier = _get_verifier(environment_name)
    response = client.get_all_subscription_statuses(original_transaction_id)
    best: AppleEntitlement | None = None
    for group in getattr(response, "data", []) or []:
        for item in getattr(group, "lastTransactions", []) or []:
            transaction = None
            renewal = None
            signed_tx = getattr(item, "signedTransactionInfo", None) or ""
            signed_renewal = getattr(item, "signedRenewalInfo", None) or ""
            if signed_tx:
                transaction = verifier.verify_and_decode_signed_transaction(signed_tx)
            if signed_renewal:
                renewal = verifier.verify_and_decode_renewal_info(signed_renewal)
            entitlement = build_entitlement_from_decoded(
                transaction=transaction,
                renewal=renewal,
                status=getattr(item, "status", None),
                fallback_product_id=(
                    getattr(transaction, "productId", None)
                    or getattr(renewal, "autoRenewProductId", None)
                ),
                raw_signed_transaction=signed_tx,
                raw_signed_renewal_info=signed_renewal,
            )
            if best is None or _entitlement_rank(entitlement) > _entitlement_rank(best):
                best = entitlement
    return best


def fetch_transaction_history(
    original_transaction_id: str,
    environment: str = "Production",
) -> list[dict]:
    if not original_transaction_id:
        return []
    environment_name = _normalize_environment_name(environment)
    client = _get_api_client(environment_name)
    verifier = _get_verifier(environment_name)
    revision = None
    history: list[dict] = []
    while True:
        response = client.get_transaction_history(
            original_transaction_id,
            revision,
            TransactionHistoryRequest(sort=Order.ASCENDING),
        )
        for signed_tx in getattr(response, "signedTransactions", []) or []:
            decoded = verifier.verify_and_decode_signed_transaction(signed_tx)
            payload = _attr_to_dict(decoded) or {}
            payload["_signedTransaction"] = signed_tx
            history.append(payload)
        revision = getattr(response, "revision", None)
        if not getattr(response, "hasMore", False):
            break
    return history


def fetch_notification_history(
    *,
    environment: str = "Production",
    start_date_ms: int | None = None,
    end_date_ms: int | None = None,
    transaction_id: str | None = None,
    only_failures: bool | None = None,
) -> list[dict]:
    environment_name = _normalize_environment_name(environment)
    client = _get_api_client(environment_name)
    pagination_token = None
    notifications: list[dict] = []
    while True:
        response = client.get_notification_history(
            pagination_token,
            NotificationHistoryRequest(
                startDate=start_date_ms,
                endDate=end_date_ms,
                transactionId=transaction_id,
                onlyFailures=only_failures,
            ),
        )
        for item in getattr(response, "notificationHistory", []) or []:
            signed_payload = getattr(item, "signedPayload", None)
            if not signed_payload:
                continue
            payload, detected_environment = decode_notification_payload_details(
                signed_payload
            )
            payload_dict = _attr_to_dict(payload) or {}
            payload_dict["_signedPayload"] = signed_payload
            payload_dict["_detectedEnvironment"] = detected_environment
            notifications.append(payload_dict)
        pagination_token = getattr(response, "paginationToken", None)
        if not getattr(response, "hasMore", False):
            break
    return notifications


def decode_notification_payload_details(signed_payload: str):
    if not signed_payload:
        raise ValueError("signedPayload is required")
    environments_to_try: list[str] = []
    if APPLE_NOTIFICATIONS_PRODUCTION_ENABLED:
        environments_to_try.append("Production")
    if APPLE_NOTIFICATIONS_SANDBOX_ENABLED:
        environments_to_try.append("Sandbox")
    if not environments_to_try:
        environments_to_try = ["Production", "Sandbox"]
    last_error: Exception | None = None
    for environment_name in environments_to_try:
        try:
            payload = _decode_official_notification(
                signed_payload,
                environment=environment_name,
            )
            return payload, environment_name
        except Exception as exc:
            last_error = exc
    raise ValueError(f"Invalid Apple notification payload: {last_error}")


def decode_notification_payload(signed_payload: str) -> dict:
    payload, environment = decode_notification_payload_details(signed_payload)
    payload_dict = _attr_to_dict(payload) or {}
    payload_dict["_detectedEnvironment"] = environment
    return payload_dict


def decode_signed_notification_components(
    signed_payload: str,
) -> tuple[Any, Any, Any, str]:
    payload, detected_environment = decode_notification_payload_details(signed_payload)
    data = getattr(payload, "data", None)
    transaction = None
    renewal = None
    if data and getattr(data, "signedTransactionInfo", None):
        transaction = _decode_official_signed_transaction(
            data.signedTransactionInfo,
            environment=detected_environment,
        )
    if data and getattr(data, "signedRenewalInfo", None):
        renewal = _decode_official_renewal_info(
            data.signedRenewalInfo,
            environment=detected_environment,
        )
    return payload, transaction, renewal, detected_environment


def notification_to_entitlement(signed_payload: str) -> AppleEntitlement | None:
    payload, transaction, renewal, _detected_environment = decode_signed_notification_components(
        signed_payload
    )
    data = getattr(payload, "data", None)
    signed_tx = getattr(data, "signedTransactionInfo", None) if data else None
    signed_renewal = getattr(data, "signedRenewalInfo", None) if data else None
    if not transaction and not renewal:
        return None
    return build_entitlement_from_decoded(
        transaction=transaction,
        renewal=renewal,
        status=getattr(data, "status", None) if data else None,
        notification_type=getattr(payload, "notificationType", None),
        subtype=getattr(payload, "subtype", None),
        fallback_product_id=(
            getattr(transaction, "productId", None)
            or getattr(renewal, "autoRenewProductId", None)
        ),
        raw_signed_transaction=signed_tx or "",
        raw_signed_renewal_info=signed_renewal or "",
        raw_signed_notification=signed_payload,
    )


def get_subscription_status_for_user_context(user_id: str) -> dict:
    from pinata import get_or_create_user_apple_app_account_token

    return {
        "appAccountToken": get_or_create_user_apple_app_account_token(user_id),
        "productIds": get_allowed_product_ids(),
    }


def find_user_by_app_account_token(app_account_token: str) -> Optional[str]:
    from pinata import find_user_id_by_app_account_token as pinata_find

    return pinata_find(app_account_token)


def find_user_by_original_transaction_id(original_transaction_id: str) -> Optional[str]:
    from pinata import find_user_id_by_original_transaction_id as pinata_find

    return pinata_find(original_transaction_id)


def notification_already_processed(notification_uuid: str) -> bool:
    from pinata import find_apple_iap_event_by_notification_uuid

    if not notification_uuid:
        return False
    event = find_apple_iap_event_by_notification_uuid(notification_uuid)
    if not event:
        return False
    state = str((event.get("processing_state") or "")).lower()
    return state in {"processed", "ignored", "duplicate"}


def is_renewal_notification(notification_type: str) -> bool:
    return notification_type in {"DID_RENEW", "DID_RECOVER", "SUBSCRIBED"}


def verify_notification_secret(provided_secret: str) -> bool:
    if not APPLE_IAP_NOTIFICATION_SECRET:
        return False
    if not isinstance(provided_secret, str):
        return False
    return provided_secret == APPLE_IAP_NOTIFICATION_SECRET


def _subscription_update_from_entitlement(
    entitlement: AppleEntitlement,
    *,
    notification_uuid: str | None = None,
    notification_type: str | None = None,
    raw_signed_notification: str = "",
    last_reconciled_at_ms: int | None = None,
) -> dict:
    apple_metadata = {
        "environment": entitlement.environment,
        "recent_notification_type": notification_type,
        "last_signed_transaction": entitlement.raw_signed_transaction,
        "app_account_token": entitlement.app_account_token,
        "normalized_status": entitlement.normalized_status,
        "auto_renew_status": entitlement.auto_renew_status,
        "grace_period_expires_at": entitlement.grace_period_expires_at_ms,
    }
    return {
        "current_period_start": entitlement.current_period_start_ms,
        "current_period_end": entitlement.current_period_end_ms,
        "environment": entitlement.environment,
        "recent_notification_type": notification_type,
        "last_signed_transaction": entitlement.raw_signed_transaction,
        "app_account_token": entitlement.app_account_token,
        "latest_transaction_id": entitlement.latest_transaction_id,
        "subscription_group_identifier": entitlement.subscription_group_identifier,
        "apple_status": entitlement.apple_status,
        "expires_at": entitlement.expires_at_ms,
        "grace_period_expires_at": entitlement.grace_period_expires_at_ms,
        "auto_renew_status": entitlement.auto_renew_status,
        "last_seen_at": entitlement.last_seen_at_ms,
        "raw_last_transaction_jws": entitlement.raw_signed_transaction,
        "raw_last_notification_jws": raw_signed_notification or entitlement.raw_signed_notification,
        "last_notification_uuid": notification_uuid,
        "last_notification_type": notification_type,
        "last_reconciled_at": last_reconciled_at_ms,
        "apple_metadata": apple_metadata,
    }


def subscription_update_from_entitlement(
    entitlement: AppleEntitlement,
    *,
    notification_uuid: str | None = None,
    notification_type: str | None = None,
    raw_signed_notification: str = "",
    last_reconciled_at_ms: int | None = None,
) -> dict:
    return _subscription_update_from_entitlement(
        entitlement,
        notification_uuid=notification_uuid,
        notification_type=notification_type,
        raw_signed_notification=raw_signed_notification,
        last_reconciled_at_ms=last_reconciled_at_ms,
    )


def replay_pending_apple_events(
    *,
    user_id: str,
    original_transaction_id: str,
    app_account_token: str | None = None,
) -> int:
    from pinata import (
        get_pending_apple_iap_events,
        mark_apple_iap_event_processing_state,
        save_user_subscription,
    )

    if not user_id:
        return 0
    replayed = 0
    for event in get_pending_apple_iap_events(
        original_transaction_id=original_transaction_id,
        app_account_token=app_account_token,
    ):
        signed_payload = event.get("raw_jws") or ""
        if not signed_payload:
            continue
        try:
            entitlement = notification_to_entitlement(signed_payload)
            if entitlement is None:
                mark_apple_iap_event_processing_state(
                    event,
                    processing_state="pending_reconcile",
                    user_id=user_id,
                    error="Notification did not contain transaction or renewal data",
                )
                continue
            save_user_subscription(
                user_id=user_id,
                subscription_id=entitlement.subscription_id,
                status=entitlement.status,
                webhook_data=_subscription_update_from_entitlement(
                    entitlement,
                    notification_uuid=event.get("notification_uuid"),
                    notification_type=event.get("notification_type"),
                    raw_signed_notification=signed_payload,
                ),
                provider="apple",
                original_transaction_id=entitlement.original_transaction_id,
                tier=entitlement.tier,
                plan_id=entitlement.product_id,
            )
            mark_apple_iap_event_processing_state(
                event,
                processing_state="processed",
                user_id=user_id,
            )
            replayed += 1
        except Exception as exc:
            mark_apple_iap_event_processing_state(
                event,
                processing_state="error",
                user_id=user_id,
                error=str(exc),
            )
    return replayed
