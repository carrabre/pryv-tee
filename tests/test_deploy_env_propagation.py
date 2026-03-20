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
                }
            }
        ),
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["REPO_ROOT"] = str(REPO_ROOT)
    env["TMP_DIR"] = str(tmp_path)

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
    assert bundle_env["MPP_SECRET_KEY"]
    assert bundle_env["MPP_INTERNAL_SHARED_SECRET"]
    assert bundle_env["MPP_TEMPO_CURRENCY"]
    assert bundle_env["MPP_DEBUG_LOGS"] == "1"

    deploy_env_text = (tmp_path / "deploy.env").read_text(encoding="utf-8")
    assert 'MPP_SECRET_KEY="' in deploy_env_text
    assert 'MPP_INTERNAL_SHARED_SECRET="' in deploy_env_text
    assert 'MPP_TEMPO_CURRENCY="' in deploy_env_text
    assert 'MPP_DEBUG_LOGS="' in deploy_env_text


def test_remote_deploy_sources_uploaded_local_dotenv() -> None:
    remote_deploy = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    assert 'LOCAL_DOTENV_REMOTE_PATH="${STAGING_DIR}/local-dotenv.env"' in remote_deploy
    assert 'source "${STAGING_DIR}/local-dotenv.env"' in remote_deploy
    assert 'LOCAL_DOTENV_ENV_FILE="/etc/pryv/local-dotenv.env"' in remote_deploy
