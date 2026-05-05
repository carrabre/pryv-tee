from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "nitro" / "preflight_subscription_remediation.py"


def test_subscription_remediation_preflight_passes_without_printing_secrets(
    tmp_path: Path,
) -> None:
    root_certs = tmp_path / "root-certs"
    root_certs.mkdir()
    (root_certs / "AppleRootCA-G3.cer").write_bytes(b"cert")
    signing_cert = tmp_path / "signing-cert.pem"
    signing_key = tmp_path / "signing-key.pem"
    kmstool = tmp_path / "kmstool_enclave_cli"
    signing_cert.write_text("cert", encoding="utf-8")
    signing_key.write_text("key", encoding="utf-8")
    kmstool.write_text("kmstool", encoding="utf-8")

    dotenv = tmp_path / "deploy.env"
    dotenv.write_text(
        "\n".join(
            [
                "AWS_REGION=us-east-1",
                "EC2_HOST=example.invalid",
                "ENCLAVE_SECRET_ID=secret-id",
                "ENCLAVE_CONFIG_KMS_KEY_ARN=kms-arn",
                f"SIGNING_CERT_PATH={signing_cert}",
                f"SIGNING_PRIVATE_KEY_PATH={signing_key}",
                f"KMSTOOL_ENCLAVE_CLI_PATH={kmstool}",
                "APPLE_IAP_ENABLED=true",
                "APPLE_ENV_DEFAULT=Production",
                "APPLE_ISSUER_ID=issuer-secret",
                "APPLE_KEY_ID=key-secret",
                "APPLE_BUNDLE_ID=com.pryv.xyz",
                "APPLE_APP_ID=123456789",
                "APPLE_IAP_PRIVATE_KEY=private-key-secret",
                f"APPLE_ROOT_CERT_DIR={root_certs}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--dotenv", str(dotenv), "--json"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert result.returncode == 0
    assert "issuer-secret" not in result.stdout
    assert "key-secret" not in result.stdout
    assert "private-key-secret" not in result.stdout

    report = json.loads(result.stdout)
    assert all(item["ok"] for item in report["apple_iap"].values())
    assert all(item["ok"] for item in report["nitro_deploy"].values())


def test_subscription_remediation_preflight_fails_for_missing_deploy_inputs(
    tmp_path: Path,
) -> None:
    dotenv = tmp_path / "deploy.env"
    dotenv.write_text(
        "\n".join(
            [
                "APPLE_IAP_ENABLED=false",
                "APPLE_ENV_DEFAULT=Sandbox",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--dotenv", str(dotenv), "--json"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["apple_iap"]["APPLE_IAP_ENABLED"]["ok"] is False
    assert report["apple_iap"]["APPLE_ENV_DEFAULT"]["ok"] is False
    assert report["nitro_deploy"]["EC2_TARGET"]["ok"] is False

