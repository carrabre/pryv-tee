import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path

import pytest

from scripts.nitro.secret_bundle import (
    SecretBundleError,
    materialize_secret_bundle,
    validate_enclave_settings,
    validate_release_settings,
    validate_secret_bundle,
)

REPO = Path(__file__).resolve().parents[1]

SECRETS = {
    "PNT_JWT": "pinata-jwt",
    "OPENAI_API_KEY": "openai-key",
    "XAI_API_KEY": "xai-key",
    "CLAUDE_API_KEY": "claude-key",
    "GOOGLE_API_KEY": "google-key",
    "STRIPE_SECRET_KEY": "stripe-key",
    "STRIPE_WEBHOOK_SECRET": "whsec_123",
    "WALLET_HASH_SALT": "wallet-salt",
    "PII_APPROVAL_HMAC_SECRET": "pii-secret",
    "API_KEY_INDEX_PEPPER": "pepper",
}

MEASURED = {
    "PNT_GATEWAY_HOST": "https://pinata.example",
    "STRIPE_PRICE_ID_BASIC": "price_basic",
    "STRIPE_PRICE_ID_PRO": "price_pro",
    "PLAN_MAX_USD_SPENT_FREE": "1",
    "PLAN_MAX_USD_SPENT_BASIC": "10",
    "PLAN_MAX_USD_SPENT_PRO": "100",
}


class NitroSecretBundleTests(unittest.TestCase):
    def test_validate_accepts_optional_mpp_and_mcp_secrets(self) -> None:
        bundle = {
            "env": {
                **SECRETS,
                "MPP_INTERNAL_SHARED_SECRET": "mpp-shared-secret",
                "MCP_INTERNAL_SHARED_SECRET": "mcp-shared-secret",
            },
            "files": {},
        }

        normalized = validate_secret_bundle(bundle, runtime_env=MEASURED)

        self.assertEqual(normalized["env"]["MPP_INTERNAL_SHARED_SECRET"], "mpp-shared-secret")
        self.assertEqual(normalized["env"]["MCP_INTERNAL_SHARED_SECRET"], "mcp-shared-secret")
        self.assertEqual(normalized["env"]["API_KEY_INDEX_PEPPER"], "pepper")

    def test_bundle_env_is_an_allowlist_of_secrets(self) -> None:
        # Endpoints, prompts, redaction and plan settings are measured; a bundle cannot carry them.
        for key in (
            "PNT_GATEWAY_HOST",
            "PLAN_MAX_USD_SPENT_PRO",
            "MPP_DEFAULT_RPM",
            "MCP_DEFAULT_TPM",
            "OPENAI_BASE_URL",
            "ANTHROPIC_BASE_URL",
            "RPC_URL",
            "SYSTEM_PROMPT",
            "PII_SCORE_THRESHOLD",
            "SPACY_MODEL_NAME",
            "SSL_CERT_FILE",
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(SecretBundleError, "reserved"):
                    validate_secret_bundle({"env": {**SECRETS, key: "attacker"}})

    def test_measured_settings_are_required_when_the_enclave_validates(self) -> None:
        bundle = {"env": dict(SECRETS), "files": {}}
        validate_secret_bundle(bundle)  # the operator tool has no runtime config to check
        with self.assertRaisesRegex(SecretBundleError, "PNT_GATEWAY_HOST"):
            validate_secret_bundle(bundle, runtime_env={**MEASURED, "PNT_GATEWAY_HOST": ""})

    def test_materialize_applies_measured_apple_settings(self) -> None:
        bundle = {
            "env": dict(SECRETS),
            "files": {
                "apple_iap_private_key": {"path": "apple/apple_iap_key.p8", "content": "key"},
            },
        }
        apple = {
            **MEASURED,
            "APPLE_IAP_ENABLED": "true",
            "APPLE_ISSUER_ID": "issuer",
            "APPLE_KEY_ID": "key-id",
            "APPLE_BUNDLE_ID": "ai.pryv.app",
            "APPLE_APP_ID": "123",
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            env = materialize_secret_bundle(bundle, default_root=Path(tmpdir), runtime_env=apple)
            self.assertTrue(env["APPLE_IAP_PRIVATE_KEY_PATH"].endswith("apple/apple_iap_key.p8"))
        self.assertEqual(env["APPLE_IAP_ENABLE_ONLINE_CHECKS"], "true")
        with self.assertRaisesRegex(SecretBundleError, "APPLE_KEY_ID"):
            validate_secret_bundle(bundle, runtime_env={**apple, "APPLE_KEY_ID": ""})


def _enclave_environment(tmp_path: Path) -> dict[str, str]:
    """What the app gets in an enclave built and deployed as documented: the image's ENV, the settings
    the release build writes, and the materialized bundle of docs/NITRO_DEPLOYMENT.md."""
    dockerfile = (REPO / "Dockerfile.nitro").read_text(encoding="utf-8")
    image = {}
    for block in re.findall(r"^ENV (.*?[^\\])$", dockerfile, re.M | re.S):
        image.update(pair.split("=", 1) for pair in block.replace("\\\n", " ").split())

    build = (REPO / "scripts/nitro/build_release_artifacts.sh").read_text(encoding="utf-8")
    settings = re.search(r"'\{env: \(\$settings \+ \{\n(.*?)\}\)\}'", build, re.S).group(1)
    measured = {name: "1" for name in re.findall(r"^    ([A-Z_]+): ", settings, re.M)}
    measured.update(NITRO_TLS_PROFILE="strict", DOMAIN_NAME="tee.example", PRYV_REQUIRE_VERIFIED_INFERENCE="true")

    guide = (REPO / "docs/NITRO_DEPLOYMENT.md").read_text(encoding="utf-8")
    bundle = json.loads(re.search(r"```json\n(.*?)\n```", guide, re.S).group(1))
    for spec in bundle["files"].values():
        spec["content"] = "eA=="
    secrets = materialize_secret_bundle(
        bundle, default_root=tmp_path / "runtime", require_enclave_tls=True, runtime_env={**image, **measured}
    )
    return {**image, **measured, **secrets}


def test_the_documented_bundle_starts_the_app(monkeypatch, tmp_path):
    import app as app_module
    from rate_limiter import SQLiteRateLimiter

    environment = _enclave_environment(tmp_path)
    assert environment["RATE_LIMIT_DB_PATH"].startswith("/tmp/nitro/")  # the workers share one limiter
    environment["RATE_LIMIT_DB_PATH"] = str(tmp_path / "rate-limits.sqlite3")
    for name in set(os.environ) - {"PATH", "HOME", "TMPDIR", "PYTEST_CURRENT_TEST"}:
        monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "anonymize_prompt", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)

    client = app_module.create_app().test_client()
    for thread in threading.enumerate():
        if thread.name == "pinata-setup":
            thread.join(5)

    assert client.get("/health/presidio").status_code == 200
    assert isinstance(app_module.build_rate_limiter(), SQLiteRateLimiter)
    # Without their secrets the internal routes refuse everyone.
    for path in ("/internal/mcp/models", "/internal/mpp/models"):
        assert client.get(path).status_code == 500, path


@pytest.mark.parametrize("name", ["WALLET_HASH_SALT", "PII_APPROVAL_HMAC_SECRET", "API_KEY_INDEX_PEPPER", "PNT_JWT"])
def test_the_app_still_refuses_to_start_without_a_critical_secret(monkeypatch, tmp_path, name):
    import app as app_module

    for key, value in {**_enclave_environment(tmp_path), name: ""}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    with pytest.raises(EnvironmentError, match=name):
        app_module.create_app()


@pytest.mark.parametrize("name", ["PRYV_AUTH_SHARED_SECRET", "MPP_SECRET_KEY", "SECRET", "MY_SECRET_NAME"])
def test_a_secret_cannot_be_a_measured_setting(name):
    with pytest.raises(SecretBundleError, match=name):
        validate_enclave_settings({name: "value"})


if __name__ == "__main__":
    unittest.main()


def test_payment_links_make_the_stripe_key_optional():
    keyless = {"env": {name: value for name, value in SECRETS.items() if name != "STRIPE_SECRET_KEY"}, "files": {}}
    links = json.dumps({"pro": {"id": "plink_1", "url": "https://pay.example.com/b/1", "unit_amount": 2500}})
    with pytest.raises(SecretBundleError, match="Nothing can be sold"):
        validate_secret_bundle(keyless, runtime_env=MEASURED)
    validate_secret_bundle(keyless, runtime_env={**MEASURED, "STRIPE_PAYMENT_LINKS": links})

    web = "https://www.example.com"
    settings = {"PUBLIC_WEB_APP_URL": web, "PRYV_ALLOWED_REDIRECT_ORIGINS": web, "PRYV_ALLOWED_CORS_ORIGINS": web, "STRIPE_PAYMENT_LINKS": links}
    with pytest.raises(SecretBundleError, match="STRIPE_PORTAL_LOGIN_URL"):
        validate_release_settings(settings)
    settings["STRIPE_PORTAL_LOGIN_URL"] = "https://pay.example.com/p/login/1"
    assert validate_release_settings(settings) == settings
    with pytest.raises(SecretBundleError, match="not valid JSON"):
        validate_release_settings({**settings, "STRIPE_PAYMENT_LINKS": "{"})
