from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _deploy_sh_without_main() -> str:
    deploy_sh = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    marker = '\nmain "$@"\n'
    assert marker in deploy_sh
    return deploy_sh.replace(marker, "\n", 1)


def test_local_dotenv_is_propagated_into_secret_bundle_and_deploy_env(tmp_path: Path) -> None:
    helper_path = tmp_path / "deploy-helpers.sh"
    helper_path.write_text(_deploy_sh_without_main(), encoding="utf-8")

    bundle_path = tmp_path / "secret-bundle.json"
    bundle_path.write_text(
        json.dumps(
            {
                "env": {
                    "PNT_GATEWAY_HOST": "x",
                    "PNT_JWT": "x",
                    "OPENAI_API_KEY": "x",
                    "XAI_API_KEY": "x",
                    "CLAUDE_API_KEY": "x",
                    "GOOGLE_API_KEY": "x",
                    "STRIPE_SECRET_KEY": "x",
                    "STRIPE_WEBHOOK_SECRET": "x",
                    "STRIPE_PRICE_ID_BASIC": "x",
                    "STRIPE_PRICE_ID_PRO": "x",
                    "PLAN_MAX_USD_SPENT_FREE": "1",
                    "PLAN_MAX_USD_SPENT_BASIC": "2",
                    "PLAN_MAX_USD_SPENT_PRO": "3",
                    "WALLET_HASH_SALT": "x",
                    "PII_APPROVAL_HMAC_SECRET": "x",
                    "API_KEY_INDEX_PEPPER": "x",
                }
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["REPO_ROOT"] = str(REPO_ROOT)
    env["TMP_DIR"] = str(tmp_path)
    env["PRYV_DOTENV_PATH"] = str(tmp_path / "missing.env")

    subprocess.run(
        [
            "bash",
            "-lc",
            f"""
set -Eeuo pipefail
source {helper_path}
trap - EXIT
REPO_ROOT="{REPO_ROOT}"
TMP_DIR="{tmp_path}"
overlay_env_from_local_dotenv "{bundle_path}"
write_deploy_env
""",
        ],
        check=True,
        cwd=REPO_ROOT,
        env=env,
    )

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle_env = bundle["env"]
    assert bundle_env["MPP_INTERNAL_SHARED_SECRET"]
    assert bundle_env["MCP_INTERNAL_SHARED_SECRET"]
    assert bundle_env["API_KEY_INDEX_PEPPER"]

    deploy_env_text = (tmp_path / "deploy.env").read_text(encoding="utf-8")
    assert 'MPP_SECRET_KEY="' in deploy_env_text
    assert 'MPP_INTERNAL_SHARED_SECRET="' in deploy_env_text
    assert 'MCP_INTERNAL_SHARED_SECRET="' in deploy_env_text
    assert 'MCP_DOMAIN_NAME="' in deploy_env_text
    assert 'MCP_RESOURCE_SERVER_URL="' in deploy_env_text
    assert 'MCP_WEB_APP_BASE_URL="' in deploy_env_text
    assert 'PRYV_AUTH_SHARED_SECRET="' in deploy_env_text
    assert 'MCP_ENABLE_WALLET_LOGIN_FALLBACK="' in deploy_env_text
    assert 'MPP_TEMPO_CURRENCY="' in deploy_env_text
    assert 'MPP_DEBUG_LOGS="' not in deploy_env_text


def test_local_dotenv_propagates_apple_iap_runtime_config(tmp_path: Path) -> None:
    helper_path = tmp_path / "deploy-helpers.sh"
    helper_path.write_text(_deploy_sh_without_main(), encoding="utf-8")

    dotenv_path = tmp_path / "apple.env"
    dotenv_path.write_text(
        "\n".join(
            [
                "APPLE_IAP_ENABLED=true",
                "APPLE_ENV_DEFAULT=Production",
                "APPLE_NOTIFICATIONS_PRODUCTION_ENABLED=true",
                "APPLE_IAP_ENABLE_ONLINE_CHECKS=true",
                "APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK=false",
                "APPLE_ISSUER_ID=test-issuer",
                "APPLE_KEY_ID=test-key",
                "APPLE_BUNDLE_ID=com.pryv.xyz",
                "APPLE_APP_ID=123456789",
                "APPLE_IAP_PRIVATE_KEY=test-private-key",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    bundle_path = tmp_path / "secret-bundle.json"
    bundle_path.write_text(
        json.dumps(
            {
                "env": {
                    "PNT_GATEWAY_HOST": "x",
                    "PNT_JWT": "x",
                    "OPENAI_API_KEY": "x",
                    "XAI_API_KEY": "x",
                    "CLAUDE_API_KEY": "x",
                    "GOOGLE_API_KEY": "x",
                    "STRIPE_SECRET_KEY": "x",
                    "STRIPE_WEBHOOK_SECRET": "x",
                    "STRIPE_PRICE_ID_BASIC": "x",
                    "STRIPE_PRICE_ID_PRO": "x",
                    "PLAN_MAX_USD_SPENT_FREE": "1",
                    "PLAN_MAX_USD_SPENT_BASIC": "2",
                    "PLAN_MAX_USD_SPENT_PRO": "3",
                    "WALLET_HASH_SALT": "x",
                    "PII_APPROVAL_HMAC_SECRET": "x",
                    "API_KEY_INDEX_PEPPER": "x",
                }
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["REPO_ROOT"] = str(REPO_ROOT)
    env["TMP_DIR"] = str(tmp_path)
    env["PRYV_DOTENV_PATH"] = str(dotenv_path)

    subprocess.run(
        [
            "bash",
            "-lc",
            f"""
set -Eeuo pipefail
source {helper_path}
trap - EXIT
REPO_ROOT="{REPO_ROOT}"
TMP_DIR="{tmp_path}"
overlay_env_from_local_dotenv "{bundle_path}"
""",
        ],
        check=True,
        cwd=REPO_ROOT,
        env=env,
    )

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle_env = bundle["env"]
    assert bundle_env["APPLE_IAP_ENABLED"] == "true"
    assert bundle_env["APPLE_ENV_DEFAULT"] == "Production"
    assert bundle_env["APPLE_NOTIFICATIONS_PRODUCTION_ENABLED"] == "true"
    assert bundle_env["APPLE_IAP_ENABLE_ONLINE_CHECKS"] == "true"
    assert bundle_env["APPLE_IAP_ALLOW_RETRYABLE_SANDBOX_FALLBACK"] == "false"
    assert bundle_env["APPLE_ISSUER_ID"] == "test-issuer"
    assert bundle_env["APPLE_KEY_ID"] == "test-key"
    assert bundle_env["APPLE_BUNDLE_ID"] == "com.pryv.xyz"
    assert bundle_env["APPLE_APP_ID"] == "123456789"
    assert bundle_env["APPLE_IAP_PRIVATE_KEY"] == "test-private-key"


def test_local_dotenv_propagates_sandbox_runtime_config(tmp_path: Path) -> None:
    helper_path = tmp_path / "deploy-helpers.sh"
    helper_path.write_text(_deploy_sh_without_main(), encoding="utf-8")

    dotenv_path = tmp_path / "sandbox.env"
    dotenv_path.write_text(
        "\n".join(
            [
                "PNT_SANDBOX_STORAGE_ENABLED=true",
                "PNT_SANDBOX_GROUP_PREFIX=sandbox_",
                "PNT_SANDBOX_HOSTS=dev.pryv.ai,test.pryv.ai,api-sandbox.pryv.ai",
                "STRIPE_SANDBOX_SECRET_KEY=sk_test_123",
                "STRIPE_SANDBOX_WEBHOOK_SECRET=whsec_test_123",
                "STRIPE_SANDBOX_PRICE_ID_BASIC=price_test_basic",
                "STRIPE_SANDBOX_PRICE_ID_PRO=price_test_pro",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    bundle_path = tmp_path / "secret-bundle.json"
    bundle_path.write_text(
        json.dumps(
            {
                "env": {
                    "PNT_GATEWAY_HOST": "x",
                    "PNT_JWT": "x",
                    "OPENAI_API_KEY": "x",
                    "XAI_API_KEY": "x",
                    "CLAUDE_API_KEY": "x",
                    "GOOGLE_API_KEY": "x",
                    "STRIPE_SECRET_KEY": "x",
                    "STRIPE_WEBHOOK_SECRET": "x",
                    "STRIPE_PRICE_ID_BASIC": "x",
                    "STRIPE_PRICE_ID_PRO": "x",
                    "PLAN_MAX_USD_SPENT_FREE": "1",
                    "PLAN_MAX_USD_SPENT_BASIC": "2",
                    "PLAN_MAX_USD_SPENT_PRO": "3",
                    "WALLET_HASH_SALT": "x",
                    "PII_APPROVAL_HMAC_SECRET": "x",
                    "API_KEY_INDEX_PEPPER": "x",
                }
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["REPO_ROOT"] = str(REPO_ROOT)
    env["TMP_DIR"] = str(tmp_path)
    env["PRYV_DOTENV_PATH"] = str(dotenv_path)

    subprocess.run(
        [
            "bash",
            "-lc",
            f"""
set -Eeuo pipefail
source {helper_path}
trap - EXIT
REPO_ROOT="{REPO_ROOT}"
TMP_DIR="{tmp_path}"
overlay_env_from_local_dotenv "{bundle_path}"
write_deploy_env
""",
        ],
        check=True,
        cwd=REPO_ROOT,
        env=env,
    )

    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    bundle_env = bundle["env"]
    assert bundle_env["PNT_SANDBOX_STORAGE_ENABLED"] == "true"
    assert bundle_env["PNT_SANDBOX_GROUP_PREFIX"] == "sandbox_"
    assert bundle_env["PNT_SANDBOX_HOSTS"] == "dev.pryv.ai,test.pryv.ai,api-sandbox.pryv.ai"
    assert bundle_env["STRIPE_SANDBOX_SECRET_KEY"] == "sk_test_123"
    assert bundle_env["STRIPE_SANDBOX_WEBHOOK_SECRET"] == "whsec_test_123"
    assert bundle_env["STRIPE_SANDBOX_PRICE_ID_BASIC"] == "price_test_basic"
    assert bundle_env["STRIPE_SANDBOX_PRICE_ID_PRO"] == "price_test_pro"

    deploy_env_text = (tmp_path / "deploy.env").read_text(encoding="utf-8")
    assert 'SANDBOX_DOMAIN_NAMES="dev.pryv.ai, test.pryv.ai, api-sandbox.pryv.ai"' in deploy_env_text


def test_remote_deploy_sources_uploaded_local_dotenv() -> None:
    deploy_sh = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "load_operator_env_from_local_dotenv" in deploy_sh
    assert "load_operator_env_from_local_dotenv\n  validate_inputs" in deploy_sh

    remote_deploy = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    assert 'LOCAL_DOTENV_REMOTE_PATH="${STAGING_DIR}/local-dotenv.env"' in remote_deploy
    assert 'source "${STAGING_DIR}/local-dotenv.env"' in remote_deploy
    assert 'LOCAL_DOTENV_ENV_FILE="/etc/pryv/local-dotenv.env"' in remote_deploy
    assert 'SHARED_LOG_DIR="${SHARED_DIR}/logs"' not in remote_deploy
    assert 'PARENT_ENCLAVE_LOG_PORT="${PARENT_ENCLAVE_LOG_PORT:-5502}"' not in remote_deploy
    assert 'PARENT_ENCLAVE_LOG_VSOCK_PORT="${PARENT_ENCLAVE_LOG_VSOCK_PORT:-5501}"' not in remote_deploy
    assert 'ENCLAVE_LOG_PORT="${ENCLAVE_LOG_PORT:-5501}"' not in remote_deploy
    assert 'PARENT_ENCLAVE_LOG_PATH="${PARENT_ENCLAVE_LOG_PATH:-${SHARED_LOG_DIR}/enclave-runtime.log}"' not in remote_deploy


def test_remote_deploy_omits_log_bridge_ports_from_enclave_runtime() -> None:
    remote_deploy = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    assert '--arg enclave_log_port "$ENCLAVE_LOG_PORT"' not in remote_deploy
    assert '--arg parent_enclave_log_vsock_port "$PARENT_ENCLAVE_LOG_VSOCK_PORT"' not in remote_deploy
    assert '--arg parent_runtime_log_vsock_port "$PARENT_RUNTIME_LOG_VSOCK_PORT"' not in remote_deploy
    assert 'ENCLAVE_LOG_PORT: $enclave_log_port' not in remote_deploy
    assert 'PARENT_ENCLAVE_LOG_VSOCK_PORT: $parent_enclave_log_vsock_port' not in remote_deploy
    assert 'PARENT_RUNTIME_LOG_VSOCK_PORT: $parent_runtime_log_vsock_port' not in remote_deploy



def test_remote_deploy_restores_previous_runtime_resources_on_rollback() -> None:
    remote_deploy = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    assert 'restore_previous_runtime_resources() {' in remote_deploy
    assert 'sync_nitro_env_resources "$previous_cpu_count" "$previous_memory_mib"' in remote_deploy
    assert 'bash "${PREVIOUS_CURRENT}/scripts/nitro/bootstrap_parent.sh" --configure-only "$NITRO_ENV_FILE"' in remote_deploy
    assert 'restore_previous_runtime_resources 2>/dev/null || true' in remote_deploy
