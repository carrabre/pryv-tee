import enum
import ssl
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import app as app_module
import apple_iap as apple_iap_module
import pinata


def _synthetic_root_certificate_der() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Example Organization"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Test Root"),
        ]
    )
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.DER)


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


class _FakeVerificationStatus(enum.Enum):
    RETRYABLE_VERIFICATION_FAILURE = "RETRYABLE_VERIFICATION_FAILURE"
    INVALID_APP_IDENTIFIER = "INVALID_APP_IDENTIFIER"
    INVALID_CERTIFICATE = "INVALID_CERTIFICATE"


class _FakeVerificationException(Exception):
    def __init__(self, status: _FakeVerificationStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def _fake_signed_transaction_payload(
    *,
    bundle_id: str = "com.example.pryvtee",
    product_id: str = "pryv.pro",
    environment: str = "Sandbox",
) -> dict:
    return {
        "bundleId": bundle_id,
        "environment": environment,
        "productId": product_id,
        "transactionId": "tx_123",
        "originalTransactionId": "orig_123",
        "purchaseDate": 1760000000000,
        "expiresDate": 1762600000000,
        "signedDate": 1760000005000,
        "appAccountToken": "token-123",
    }


def _apple_entitlement(
    *,
    status: str = "active",
    environment: str = "Sandbox",
    product_id: str = "pryv.pro",
    tier: str = "pro",
    subscription_id: str = "tx_123",
    original_transaction_id: str = "orig_123",
) -> apple_iap_module.AppleEntitlement:
    active = status in {"active", "grace_period"}
    return apple_iap_module.AppleEntitlement(
        provider="apple",
        subscription_id=subscription_id,
        latest_transaction_id=subscription_id,
        original_transaction_id=original_transaction_id,
        product_id=product_id,
        tier=tier,
        status=status,
        normalized_status=status,
        current_period_start_ms=1760000000000,
        current_period_end_ms=1762600000000,
        expires_at_ms=1762600000000,
        grace_period_expires_at_ms=None,
        auto_renew_status=active,
        environment=environment,
        subscription_group_identifier=None,
        app_account_token="token-123",
        apple_status=status.upper(),
        last_seen_at_ms=1760000005000,
        raw_signed_transaction="a.b.c",
        raw_signed_renewal_info="",
        raw_signed_notification="",
    )


def test_build_entitlement_normalizes_apple_timestamp_units():
    transaction = type(
        "Transaction",
        (),
        {
            "environment": "Production",
            "productId": "pryv.pro",
            "transactionId": "tx_123",
            "originalTransactionId": "orig_123",
            "purchaseDate": 1760000000000000,
            "expiresDate": "1762600000000000",
            "signedDate": 1760000005000000,
            "appAccountToken": "token-123",
        },
    )()
    renewal = type(
        "Renewal",
        (),
        {
            "gracePeriodExpiresDate": 1763000000,
        },
    )()

    entitlement = apple_iap_module.build_entitlement_from_decoded(
        transaction=transaction,
        renewal=renewal,
    )

    assert entitlement.current_period_start_ms == 1760000000000
    assert entitlement.expires_at_ms == 1762600000000
    assert entitlement.current_period_end_ms == 1762600000000
    assert entitlement.last_seen_at_ms == 1760000005000
    assert entitlement.grace_period_expires_at_ms == 1763000000000


def test_apple_iap_configuration_uses_bundled_root_cert_fallback(tmp_path, monkeypatch):
    bundled_cert_dir = tmp_path / "root_certs"
    bundled_cert_dir.mkdir()
    source_cert = _synthetic_root_certificate_der()
    (bundled_cert_dir / "AppleRootCA-G3.cer").write_bytes(source_cert)

    monkeypatch.setattr(apple_iap_module, "DEBUG", False)
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(apple_iap_module, "APPLE_KEY_ID", "key-id")
    monkeypatch.setattr(apple_iap_module, "APPLE_ISSUER_ID", "issuer-id")
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_PRIVATE_KEY", "private-key")
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_PRIVATE_KEY_PATH", "")
    monkeypatch.setattr(apple_iap_module, "APPLE_APP_ID", 123456789)
    monkeypatch.setattr(apple_iap_module, "APPLE_ENV_DEFAULT", "Production")
    monkeypatch.setattr(
        apple_iap_module,
        "APPLE_ROOT_CERT_DIR",
        str(tmp_path / "missing_root_certs"),
    )
    monkeypatch.setattr(
        apple_iap_module,
        "_BUNDLED_APPLE_ROOT_CERT_DIR",
        bundled_cert_dir,
    )
    monkeypatch.setattr(apple_iap_module, "_APPLE_ROOT_CERTS_CACHE", None)

    assert apple_iap_module.validate_apple_iap_configuration() == []
    assert apple_iap_module.load_root_certificates() == [source_cert]


def test_root_certificate_loader_normalizes_pem_and_skips_invalid_files(
    tmp_path,
    monkeypatch,
):
    source_cert = _synthetic_root_certificate_der()
    cert_dir = tmp_path / "root_certs"
    cert_dir.mkdir()
    (cert_dir / "AppleRootCA-G3.pem").write_bytes(
        ssl.DER_cert_to_PEM_cert(source_cert).encode("ascii")
    )
    (cert_dir / "not-a-cert.cer").write_text("not a cert", encoding="utf-8")

    monkeypatch.setattr(apple_iap_module, "APPLE_ROOT_CERT_DIR", str(cert_dir))
    monkeypatch.setattr(
        apple_iap_module,
        "_BUNDLED_APPLE_ROOT_CERT_DIR",
        tmp_path / "missing_bundled_root_certs",
    )
    monkeypatch.setattr(apple_iap_module, "_APPLE_ROOT_CERTS_CACHE", None)

    assert apple_iap_module.load_root_certificates() == [source_cert]


def test_inline_private_key_loader_handles_double_escaped_newlines(monkeypatch):
    header = "-----BEGIN " + "PRIVATE KEY-----"
    footer = "-----END " + "PRIVATE KEY-----"
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_PRIVATE_KEY_PATH", "")
    monkeypatch.setattr(
        apple_iap_module,
        "APPLE_IAP_PRIVATE_KEY",
        f"{header}\\\\nabc123\\\\n{footer}\\\\n",
    )

    loaded_key = apple_iap_module._load_private_key_bytes().decode("utf-8")

    assert loaded_key == f"{header}\nabc123\n{footer}\n"


def test_sandbox_verifier_disables_online_checks_even_when_global_flag_is_enabled(
    monkeypatch,
):
    calls: list[tuple[str, bool]] = []

    class FakeVerifier:
        def __init__(
            self,
            *,
            root_certificates,
            enable_online_checks,
            environment,
            bundle_id,
            app_apple_id,
        ):
            calls.append((str(environment), enable_online_checks))

    monkeypatch.setattr(apple_iap_module, "_OFFICIAL_APPLE_LIBRARY_AVAILABLE", True)
    monkeypatch.setattr(apple_iap_module, "SignedDataVerifier", FakeVerifier)
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLE_ONLINE_CHECKS", True)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(apple_iap_module, "APPLE_APP_ID", 123456789)
    monkeypatch.setattr(apple_iap_module, "load_root_certificates", lambda: [b"cert"])
    monkeypatch.setattr(apple_iap_module, "_APPLE_VERIFIERS", {})

    apple_iap_module._get_verifier("Sandbox")
    apple_iap_module._get_verifier("Production")

    assert calls == [
        ("Environment.SANDBOX", False),
        ("Environment.PRODUCTION", True),
    ]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_FREE", "0")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_BASIC", "6")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_PRO", "19")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "_MPP_NONCE_CACHE", {})
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", False)

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_retryable_sandbox_verification_failure_never_falls_back(monkeypatch):
    monkeypatch.setattr(apple_iap_module, "VerificationStatus", _FakeVerificationStatus)
    monkeypatch.setattr(apple_iap_module, "VerificationException", _FakeVerificationException)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLE_ONLINE_CHECKS", False)

    def fake_decode_official(*_args, **_kwargs):
        raise _FakeVerificationException(
            _FakeVerificationStatus.RETRYABLE_VERIFICATION_FAILURE,
            "Verification failed with status RETRYABLE_VERIFICATION_FAILURE",
        )

    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        fake_decode_official,
    )
    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Sandbox",
        )
    assert exc_info.value.code == "APPLE_VERIFICATION_RETRYABLE"
    assert exc_info.value.diagnostics is not None
    assert exc_info.value.diagnostics.used_fallback is False


def test_retryable_sandbox_verification_failure_raises_when_fallback_disabled(monkeypatch):
    monkeypatch.setattr(apple_iap_module, "VerificationStatus", _FakeVerificationStatus)
    monkeypatch.setattr(apple_iap_module, "VerificationException", _FakeVerificationException)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            _FakeVerificationException(
                _FakeVerificationStatus.RETRYABLE_VERIFICATION_FAILURE,
                "Verification failed with status RETRYABLE_VERIFICATION_FAILURE",
            )
        ),
    )

    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Sandbox",
        )

    assert exc_info.value.code == "APPLE_VERIFICATION_RETRYABLE"
    assert exc_info.value.retryable is True
    assert exc_info.value.verification_status == "retryable_verification_failure"


def test_production_retryable_verification_never_falls_back(monkeypatch):
    monkeypatch.setattr(apple_iap_module, "VerificationStatus", _FakeVerificationStatus)
    monkeypatch.setattr(apple_iap_module, "VerificationException", _FakeVerificationException)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            _FakeVerificationException(
                _FakeVerificationStatus.RETRYABLE_VERIFICATION_FAILURE,
                "Verification failed with status RETRYABLE_VERIFICATION_FAILURE",
            )
        ),
    )

    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Production",
        )

    assert exc_info.value.code == "APPLE_VERIFICATION_RETRYABLE"
    assert exc_info.value.environment == "Production"
    assert exc_info.value.diagnostics is not None
    assert exc_info.value.diagnostics.used_fallback is False


def test_non_retryable_verification_failure_is_invalid(monkeypatch):
    monkeypatch.setattr(apple_iap_module, "VerificationStatus", _FakeVerificationStatus)
    monkeypatch.setattr(apple_iap_module, "VerificationException", _FakeVerificationException)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")
    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            _FakeVerificationException(
                _FakeVerificationStatus.INVALID_APP_IDENTIFIER,
                "Verification failed with status INVALID_APP_IDENTIFIER",
            )
        ),
    )

    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Sandbox",
        )

    assert exc_info.value.code == "APPLE_VERIFICATION_INVALID"
    assert exc_info.value.retryable is False
    assert exc_info.value.verification_status == "invalid_app_identifier"


def test_environment_sensitive_verification_failure_retries_with_detected_environment(
    monkeypatch,
):
    monkeypatch.setattr(apple_iap_module, "VerificationStatus", _FakeVerificationStatus)
    monkeypatch.setattr(apple_iap_module, "VerificationException", _FakeVerificationException)
    monkeypatch.setattr(apple_iap_module, "APPLE_BUNDLE_ID", "com.example.pryvtee")

    decode_calls: list[str] = []

    def fake_decode(_signed_transaction: str, *, environment: str):
        decode_calls.append(environment)
        if environment == "Production":
            raise _FakeVerificationException(
                _FakeVerificationStatus.INVALID_CERTIFICATE,
                "Verification failed with status INVALID_CERTIFICATE",
            )
        return type("Tx", (), _fake_signed_transaction_payload(environment="Sandbox"))()

    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        fake_decode,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "decode_jws_payload_unsafe",
        lambda _signed: _fake_signed_transaction_payload(environment="Sandbox"),
    )

    entitlement, diagnostics = (
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Production",
        )
    )

    assert entitlement.environment == "Sandbox"
    assert diagnostics.environment == "Sandbox"
    assert diagnostics.requested_environment == "Production"
    assert diagnostics.detected_environment == "Sandbox"
    assert diagnostics.retried_environment == "Sandbox"
    assert diagnostics.used_alternate_environment is True
    assert diagnostics.retry_reason == "invalid_certificate"
    assert diagnostics.attempted_environments == ("Production", "Sandbox")
    assert diagnostics.verification_status is None
    assert decode_calls == ["Production", "Sandbox"]


def test_local_testing_verification_is_rejected_with_structured_error(monkeypatch):
    monkeypatch.setattr(apple_iap_module, "DEBUG", False)

    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "LocalTesting",
        )

    assert exc_info.value.code == "APPLE_LOCAL_TESTING_UNSUPPORTED"
    assert exc_info.value.retryable is False
    assert exc_info.value.environment == "LocalTesting"
    assert str(exc_info.value) == (
        "Xcode/local StoreKit transactions are not supported by this backend. "
        "Use a real Apple Sandbox or TestFlight purchase instead."
    )


def test_local_testing_payload_is_rejected_before_official_sandbox_verification(
    monkeypatch,
):
    monkeypatch.setattr(
        apple_iap_module,
        "decode_jws_payload_unsafe",
        lambda _signed: _fake_signed_transaction_payload(environment="Xcode"),
    )
    monkeypatch.setattr(
        apple_iap_module,
        "_decode_official_signed_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("local StoreKit payload should not hit official verifier")
        ),
    )

    with pytest.raises(apple_iap_module.AppleVerificationError) as exc_info:
        apple_iap_module.normalize_from_signed_transaction_with_diagnostics(
            "a.b.c",
            "pryv.pro",
            "Sandbox",
        )

    assert exc_info.value.code == "APPLE_LOCAL_TESTING_UNSUPPORTED"
    assert exc_info.value.environment == "Xcode"
    assert exc_info.value.diagnostics is not None
    assert exc_info.value.diagnostics.requested_environment == "Sandbox"
    assert exc_info.value.diagnostics.detected_environment == "Xcode"


def test_apple_verify_route_returns_structured_retryable_failure(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "user_hash", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)

    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="official",
        online_checks_enabled=False,
        used_fallback=False,
        bundle_id_configured=True,
        verification_status="retryable_verification_failure",
        retryable=True,
    )

    def fake_normalize(*_args, **_kwargs):
        raise apple_iap_module.AppleVerificationError(
            "Apple server verification is temporarily unavailable. Please try again shortly.",
            code="APPLE_VERIFICATION_RETRYABLE",
            retryable=True,
            environment="Sandbox",
            verification_status="retryable_verification_failure",
            diagnostics=diagnostics,
        )

    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        fake_normalize,
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
        },
    )

    assert response.status_code == 503
    assert response.get_json() == {
        "error": "Apple server verification is temporarily unavailable. Please try again shortly.",
        "code": "APPLE_VERIFICATION_RETRYABLE",
        "retryable": True,
        "environment": "Sandbox",
        "verificationStatus": "retryable_verification_failure",
    }


def test_apple_verify_route_returns_structured_local_testing_error(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "user_hash", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)

    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="LocalTesting",
        verifier_mode="unsupported_local_testing",
        online_checks_enabled=False,
        used_fallback=False,
        bundle_id_configured=True,
    )

    def fake_normalize(*_args, **_kwargs):
        raise apple_iap_module.AppleVerificationError(
            "Xcode/local StoreKit transactions are not supported by this backend. Use a real Apple Sandbox or TestFlight purchase instead.",
            code="APPLE_LOCAL_TESTING_UNSUPPORTED",
            retryable=False,
            environment="LocalTesting",
            diagnostics=diagnostics,
        )

    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        fake_normalize,
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "LocalTesting",
        },
    )

    assert response.status_code == 400
    assert response.get_json() == {
        "error": "Xcode/local StoreKit transactions are not supported by this backend. Use a real Apple Sandbox or TestFlight purchase instead.",
        "code": "APPLE_LOCAL_TESTING_UNSUPPORTED",
        "retryable": False,
        "environment": "LocalTesting",
    }


def test_apple_verify_route_rejects_sandbox_transaction_on_production_host(
    client, monkeypatch
):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setenv("APPLE_IAP_PRODUCTION_HOST", "api.example.com")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "hashed-user", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: "token-123",
    )
    monkeypatch.setattr(
        apple_iap_module,
        "fetch_latest_apple_entitlement",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (
            _apple_entitlement(status="active", environment="Sandbox"),
            apple_iap_module.AppleVerificationDiagnostics(
                environment="Sandbox",
                verifier_mode="official",
                online_checks_enabled=False,
                used_fallback=False,
                bundle_id_configured=True,
            ),
        ),
    )
    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )

    response = client.post(
        "/apple-iap/verify",
        base_url="https://api.example.com",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "APPLE_SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND"
    assert saved_subscriptions == []


def test_apple_verify_route_does_not_create_subscription_from_inactive_entitlement(
    client, monkeypatch
):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "hashed-user", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: "token-123",
    )
    monkeypatch.setattr(
        apple_iap_module,
        "fetch_latest_apple_entitlement",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (
            _apple_entitlement(status="expired", environment="Production"),
            apple_iap_module.AppleVerificationDiagnostics(
                environment="Production",
                verifier_mode="official",
                online_checks_enabled=False,
                used_fallback=False,
                bundle_id_configured=True,
            ),
        ),
    )
    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Production",
        },
    )

    assert response.status_code == 409
    assert response.get_json()["code"] == "APPLE_INACTIVE_ENTITLEMENT_NOT_SAVED"
    assert saved_subscriptions == []


def test_apple_verify_route_returns_environment_mismatch_metadata(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "user_hash", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)

    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="official",
        online_checks_enabled=False,
        used_fallback=False,
        bundle_id_configured=True,
        verification_status="invalid_certificate",
        requested_environment="Production",
        detected_environment="Sandbox",
        attempted_environments=("Production", "Sandbox"),
        retried_environment="Sandbox",
    )

    def fake_normalize(*_args, **_kwargs):
        raise apple_iap_module.AppleVerificationError(
            "Verification failed with status INVALID_CERTIFICATE",
            code="APPLE_VERIFICATION_INVALID",
            retryable=False,
            environment="Sandbox",
            verification_status="invalid_certificate",
            diagnostics=diagnostics,
        )

    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        fake_normalize,
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Production",
        },
    )

    assert response.status_code == 400
    assert response.get_json() == {
        "error": "Verification failed with status INVALID_CERTIFICATE",
        "code": "APPLE_VERIFICATION_INVALID",
        "retryable": False,
        "environment": "Sandbox",
        "verificationStatus": "invalid_certificate",
        "requestedEnvironment": "Production",
        "detectedEnvironment": "Sandbox",
        "attemptedEnvironments": ["Production", "Sandbox"],
        "retriedEnvironment": "Sandbox",
    }


def test_apple_verify_route_saves_subscription_after_fallback(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    auth_calls: list[tuple[str | None, str | None]] = []
    bound_tokens: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (
            auth_calls.append((expected_user_id, expected_action)) or (expected_user_id or "hashed-user", None)
        ),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: None,
    )
    monkeypatch.setattr(
        pinata,
        "set_user_apple_app_account_token",
        lambda user_id, token: (
            bound_tokens.append((user_id, token)) or token
        ),
    )
    monkeypatch.setattr(
        pinata,
        "get_or_create_user_apple_app_account_token",
        lambda _user_id: "generated-token",
    )

    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )
    monkeypatch.setattr(
        apple_iap_module,
        "subscription_update_from_entitlement",
        lambda entitlement, notification_type=None, **_kwargs: {
            "notification_type": notification_type,
            "status": entitlement.status,
        },
    )
    monkeypatch.setattr(
        apple_iap_module,
        "replay_pending_apple_events",
        lambda **_kwargs: 0,
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {
            "has_subscription": True,
            "provider": "apple",
            "status": "active",
            "tier": "pro",
            "subscription_id": "tx_123",
        },
    )
    monkeypatch.setattr(
        apple_iap_module,
        "get_subscription_status_for_user_context",
        lambda _user_id: {
            "appAccountToken": "token-123",
            "productIds": ["pryv.basic", "pryv.pro"],
        },
    )

    entitlement = apple_iap_module.AppleEntitlement(
        provider="apple",
        subscription_id="tx_123",
        latest_transaction_id="tx_123",
        original_transaction_id="orig_123",
        product_id="pryv.pro",
        tier="pro",
        status="active",
        normalized_status="active",
        current_period_start_ms=1760000000000,
        current_period_end_ms=1762600000000,
        expires_at_ms=1762600000000,
        grace_period_expires_at_ms=None,
        auto_renew_status=True,
        environment="Sandbox",
        subscription_group_identifier=None,
        app_account_token="token-123",
        apple_status="ACTIVE",
        last_seen_at_ms=1760000005000,
        raw_signed_transaction="a.b.c",
        raw_signed_renewal_info="",
        raw_signed_notification="",
    )
    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="sandbox_retryable_fallback",
        online_checks_enabled=False,
        used_fallback=True,
        bundle_id_configured=True,
        bundle_id_present=True,
        bundle_id_matched=True,
        verification_status="retryable_verification_failure",
        retryable=True,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (entitlement, diagnostics),
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
        },
    )

    assert response.status_code == 200
    assert auth_calls == [("hashed-user", "apple_iap_verify")]
    assert bound_tokens == [("hashed-user", "token-123")]
    assert saved_subscriptions[0]["provider"] == "apple"
    assert saved_subscriptions[0]["tier"] == "pro"
    assert saved_subscriptions[0]["plan_id"] == "pryv.pro"
    assert saved_subscriptions[0]["webhook_data"]["app_account_token"] == "token-123"
    assert response.get_json()["appleIapContext"] == {
        "appAccountToken": "token-123",
        "productIds": ["pryv.basic", "pryv.pro"],
    }


def test_apple_verify_route_returns_retryable_error_when_post_save_entitlement_is_unresolved(
    client, monkeypatch
):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "hashed-user", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: "token-123",
    )

    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )
    monkeypatch.setattr(
        apple_iap_module,
        "replay_pending_apple_events",
        lambda **_kwargs: 0,
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {
            "has_subscription": False,
            "provider": None,
            "status": None,
            "tier": "free",
            "ui_state": "free",
            "subscription_id": None,
        },
    )
    monkeypatch.setattr(
        apple_iap_module,
        "get_subscription_status_for_user_context",
        lambda _user_id: {
            "appAccountToken": "token-123",
            "productIds": ["pryv.basic", "pryv.pro"],
        },
    )

    entitlement = apple_iap_module.AppleEntitlement(
        provider="apple",
        subscription_id="tx_123",
        latest_transaction_id="tx_123",
        original_transaction_id="orig_123",
        product_id="pryv.pro",
        tier="pro",
        status="active",
        normalized_status="active",
        current_period_start_ms=1760000000000,
        current_period_end_ms=1762600000000,
        expires_at_ms=1762600000000,
        grace_period_expires_at_ms=None,
        auto_renew_status=True,
        environment="Sandbox",
        subscription_group_identifier=None,
        app_account_token="token-123",
        apple_status="ACTIVE",
        last_seen_at_ms=1760000005000,
        raw_signed_transaction="a.b.c",
        raw_signed_renewal_info="",
        raw_signed_notification="",
    )
    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="sandbox_retryable_fallback",
        online_checks_enabled=False,
        used_fallback=True,
        bundle_id_configured=True,
        bundle_id_present=True,
        bundle_id_matched=True,
        verification_status="retryable_verification_failure",
        retryable=True,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (entitlement, diagnostics),
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
        },
    )

    assert response.status_code == 503
    assert saved_subscriptions[0]["provider"] == "apple"
    assert saved_subscriptions[0]["tier"] == "pro"
    assert response.get_json() == {
        "error": "Apple purchase verification completed, but the paid entitlement is not available yet. Please refresh in a moment.",
        "code": "APPLE_VERIFICATION_RETRYABLE",
        "retryable": True,
        "environment": "Sandbox",
        "verificationStatus": "post_verify_entitlement_unresolved",
    }


def test_apple_verify_route_rejects_existing_app_account_token_mismatch(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "hashed-user", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: "server-token",
    )
    monkeypatch.setattr(
        pinata,
        "find_user_id_by_app_account_token",
        lambda _token: "f" * 64,
    )

    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )

    entitlement = apple_iap_module.AppleEntitlement(
        provider="apple",
        subscription_id="tx_123",
        latest_transaction_id="tx_123",
        original_transaction_id="orig_123",
        product_id="pryv.pro",
        tier="pro",
        status="active",
        normalized_status="active",
        current_period_start_ms=1760000000000,
        current_period_end_ms=1762600000000,
        expires_at_ms=1762600000000,
        grace_period_expires_at_ms=None,
        auto_renew_status=True,
        environment="Sandbox",
        subscription_group_identifier=None,
        app_account_token="purchase-token",
        apple_status="ACTIVE",
        last_seen_at_ms=1760000005000,
        raw_signed_transaction="a.b.c",
        raw_signed_renewal_info="",
        raw_signed_notification="",
    )
    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="official",
        online_checks_enabled=False,
        used_fallback=False,
        bundle_id_configured=True,
        bundle_id_present=True,
        bundle_id_matched=True,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (entitlement, diagnostics),
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
            "appAccountToken": "purchase-token",
        },
    )

    assert response.status_code == 409
    assert response.get_json() == {
        "error": "Apple transaction appAccountToken mismatch. Refresh Apple IAP context and retry.",
        "expectedAppAccountToken": "server-token",
    }
    assert saved_subscriptions == []


def test_apple_verify_route_rebinds_unclaimed_app_account_token(client, monkeypatch):
    monkeypatch.setattr(apple_iap_module, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id or "hashed-user", None),
    )
    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: None)
    monkeypatch.setattr(
        pinata,
        "get_user_apple_app_account_token",
        lambda _user_id: "server-token",
    )
    monkeypatch.setattr(
        pinata,
        "find_user_id_by_app_account_token",
        lambda _token: None,
    )
    rebound_tokens = []
    monkeypatch.setattr(
        pinata,
        "set_user_apple_app_account_token",
        lambda user_id, token: rebound_tokens.append((user_id, token)) or token,
    )

    saved_subscriptions = []
    monkeypatch.setattr(
        app_module,
        "save_user_subscription",
        lambda **kwargs: saved_subscriptions.append(kwargs),
    )
    monkeypatch.setattr(
        apple_iap_module,
        "subscription_update_from_entitlement",
        lambda entitlement, notification_type=None, **_kwargs: {
            "notification_type": notification_type,
            "status": entitlement.status,
        },
    )
    monkeypatch.setattr(
        apple_iap_module,
        "replay_pending_apple_events",
        lambda **_kwargs: 0,
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id: {
            "has_subscription": True,
            "provider": "apple",
            "status": "active",
            "tier": "pro",
            "subscription_id": "tx_123",
        },
    )
    monkeypatch.setattr(
        apple_iap_module,
        "get_subscription_status_for_user_context",
        lambda _user_id: {
            "appAccountToken": "purchase-token",
            "productIds": ["pryv.basic", "pryv.pro"],
        },
    )

    entitlement = apple_iap_module.AppleEntitlement(
        provider="apple",
        subscription_id="tx_123",
        latest_transaction_id="tx_123",
        original_transaction_id="orig_123",
        product_id="pryv.pro",
        tier="pro",
        status="active",
        normalized_status="active",
        current_period_start_ms=1760000000000,
        current_period_end_ms=1762600000000,
        expires_at_ms=1762600000000,
        grace_period_expires_at_ms=None,
        auto_renew_status=True,
        environment="Sandbox",
        subscription_group_identifier=None,
        app_account_token="purchase-token",
        apple_status="ACTIVE",
        last_seen_at_ms=1760000005000,
        raw_signed_transaction="a.b.c",
        raw_signed_renewal_info="",
        raw_signed_notification="",
    )
    diagnostics = apple_iap_module.AppleVerificationDiagnostics(
        environment="Sandbox",
        verifier_mode="official",
        online_checks_enabled=False,
        used_fallback=False,
        bundle_id_configured=True,
        bundle_id_present=True,
        bundle_id_matched=True,
    )
    monkeypatch.setattr(
        apple_iap_module,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (entitlement, diagnostics),
    )

    response = client.post(
        "/apple-iap/verify",
        json={
            "userId": "hashed-user",
            "walletAddress": "0x1111111111111111111111111111111111111111",
            "signedTransaction": "a.b.c",
            "productId": "pryv.pro",
            "environment": "Sandbox",
            "appAccountToken": "server-token",
        },
    )

    assert response.status_code == 200
    assert rebound_tokens == [("hashed-user", "purchase-token")]
    assert saved_subscriptions[0]["webhook_data"]["app_account_token"] == "purchase-token"
    assert response.get_json()["appleIapContext"] == {
        "appAccountToken": "purchase-token",
        "productIds": ["pryv.basic", "pryv.pro"],
    }
