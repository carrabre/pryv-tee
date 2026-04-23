import tempfile
import unittest
from pathlib import Path

from scripts.nitro.secret_bundle import materialize_secret_bundle, validate_secret_bundle


class NitroSecretBundleTests(unittest.TestCase):
    def test_validate_accepts_optional_mpp_and_mcp_enclave_env(self) -> None:
        bundle = {
            "env": {
                "PNT_GATEWAY_HOST": "https://pinata.example",
                "PNT_JWT": "pinata-jwt",
                "OPENAI_API_KEY": "openai-key",
                "XAI_API_KEY": "xai-key",
                "CLAUDE_API_KEY": "claude-key",
                "GOOGLE_API_KEY": "google-key",
                "STRIPE_SECRET_KEY": "stripe-key",
                "STRIPE_WEBHOOK_SECRET": "whsec_123",
                "STRIPE_PRICE_ID_BASIC": "price_basic",
                "STRIPE_PRICE_ID_PRO": "price_pro",
                "PLAN_MAX_USD_SPENT_FREE": "1",
                "PLAN_MAX_USD_SPENT_BASIC": "10",
                "PLAN_MAX_USD_SPENT_PRO": "100",
                "WALLET_HASH_SALT": "wallet-salt",
                "PII_APPROVAL_HMAC_SECRET": "pii-secret",
                "API_KEY_INDEX_PEPPER": "pepper",
                "MPP_INTERNAL_SHARED_SECRET": "mpp-shared-secret",
                "MPP_DEFAULT_RPM": "120",
                "MPP_DEFAULT_TPM": "250000",
                "MCP_INTERNAL_SHARED_SECRET": "mcp-shared-secret",
                "MCP_DEFAULT_RPM": "90",
                "MCP_DEFAULT_TPM": "150000",
            },
            "files": {},
        }

        normalized = validate_secret_bundle(bundle)

        self.assertEqual(
            normalized["env"]["MPP_INTERNAL_SHARED_SECRET"],
            "mpp-shared-secret",
        )
        self.assertEqual(normalized["env"]["MPP_DEFAULT_RPM"], "120")
        self.assertEqual(normalized["env"]["MPP_DEFAULT_TPM"], "250000")
        self.assertEqual(normalized["env"]["MCP_INTERNAL_SHARED_SECRET"], "mcp-shared-secret")
        self.assertEqual(normalized["env"]["MCP_DEFAULT_RPM"], "90")
        self.assertEqual(normalized["env"]["MCP_DEFAULT_TPM"], "150000")
        self.assertEqual(normalized["env"]["API_KEY_INDEX_PEPPER"], "pepper")

    def test_materialize_preserves_optional_mpp_and_mcp_enclave_env(self) -> None:
        bundle = {
            "env": {
                "PNT_GATEWAY_HOST": "https://pinata.example",
                "PNT_JWT": "pinata-jwt",
                "OPENAI_API_KEY": "openai-key",
                "XAI_API_KEY": "xai-key",
                "CLAUDE_API_KEY": "claude-key",
                "GOOGLE_API_KEY": "google-key",
                "STRIPE_SECRET_KEY": "stripe-key",
                "STRIPE_WEBHOOK_SECRET": "whsec_123",
                "STRIPE_PRICE_ID_BASIC": "price_basic",
                "STRIPE_PRICE_ID_PRO": "price_pro",
                "PLAN_MAX_USD_SPENT_FREE": "1",
                "PLAN_MAX_USD_SPENT_BASIC": "10",
                "PLAN_MAX_USD_SPENT_PRO": "100",
                "WALLET_HASH_SALT": "wallet-salt",
                "PII_APPROVAL_HMAC_SECRET": "pii-secret",
                "API_KEY_INDEX_PEPPER": "pepper",
                "MPP_INTERNAL_SHARED_SECRET": "mpp-shared-secret",
                "MCP_INTERNAL_SHARED_SECRET": "mcp-shared-secret",
            },
            "files": {},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            env = materialize_secret_bundle(bundle, default_root=Path(tmpdir))

        self.assertEqual(env["MPP_INTERNAL_SHARED_SECRET"], "mpp-shared-secret")
        self.assertEqual(env["MCP_INTERNAL_SHARED_SECRET"], "mcp-shared-secret")
        self.assertEqual(env["API_KEY_INDEX_PEPPER"], "pepper")


if __name__ == "__main__":
    unittest.main()
