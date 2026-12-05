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


def test_parent_deployment_json_uses_a_nonsecret_allowlist(tmp_path: Path) -> None:
    helper_path = tmp_path / "deploy-helpers.sh"
    helper_path.write_text(_deploy_sh_without_main(), encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "OPENAI_API_KEY": "must-never-appear",
            "PNT_JWT": "must-never-appear",
            "STRIPE_SECRET_KEY": "must-never-appear",
            "APPLE_IAP_PRIVATE_KEY": "must-never-appear",
        }
    )
    subprocess.run(
        [
            "bash",
            "-lc",
            f'''
set -Eeuo pipefail
source "{helper_path}"
trap - EXIT
TMP_DIR="{tmp_path}"
AWS_REGION="us-east-1"
DOMAIN_NAME="api.example.test"
ENCLAVE_NAME="test-enclave"
REMOTE_BASE_DIR="/opt/pryv-tee"
REMOTE_RELEASE_NAME="release-1"
SOURCE_COMMIT="{'a' * 40}"
RELEASE_SECURITY_EPOCH="{'7' * 32}"
EIF_OUTPUT_NAME="pryv-tee.eif"
ENCLAVE_CID="16"
APP_PORT="5000"
PARENT_PROXY_PORT="5000"
PARENT_EGRESS_PROXY_PORT="3128"
PARENT_CREDENTIALS_VSOCK_PORT="7000"
PARENT_SECRET_BUNDLE_VSOCK_PORT="7001"
KMS_PROXY_PORT="8000"
ENCLAVE_CPU_COUNT="4"
ENCLAVE_MEMORY_MIB="5908"
ENCLAVE_CONFIG_KMS_KEY_ARN="arn:aws:kms:us-east-1:123456789012:key/11111111-1111-1111-1111-111111111111"
ENCLAVE_INSTANCE_ROLE_ARN="arn:aws:iam::123456789012:role/pryv-enclave"
EIF_SIGNING_KMS_KEY_ARN="arn:aws:kms:us-east-1:123456789012:key/22222222-2222-2222-2222-222222222222"
EIF_BUILD_ROLE_ARN="arn:aws:iam::123456789012:role/pryv-isolated-builder"
TLS_SPKI_PIN_SHA256="sha256//AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
write_deployment_json
''',
        ],
        check=True,
        cwd=REPO_ROOT,
        env=env,
    )

    deployment = json.loads((tmp_path / "deployment.json").read_text(encoding="utf-8"))
    serialized = json.dumps(deployment)
    assert "must-never-appear" not in serialized
    assert not any(
        token in serialized
        for token in ("OPENAI_API_KEY", "PNT_JWT", "STRIPE_SECRET_KEY", "APPLE_IAP_PRIVATE_KEY")
    )
    assert deployment["tlsSpkiSha256"].startswith("sha256//")
    assert deployment["releaseSecurityEpoch"] == "7" * 32
    assert deployment["artifactBuildRoleArn"].endswith("role/pryv-isolated-builder")
    assert deployment["enclaveInstanceRoleArn"].endswith("role/pryv-enclave")


def test_deploy_never_uploads_or_installs_a_dotenv() -> None:
    deploy = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    remote = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    units = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (REPO_ROOT / "deployment/nitro/systemd").glob("*.service")
    )

    assert "local-dotenv.env" not in deploy
    assert "source \"${STAGING_DIR}/local-dotenv.env\"" not in remote
    assert "EnvironmentFile=-/etc/pryv-tee/local-dotenv.env" not in units
    assert "/etc/pryv-tee/local-dotenv.env" in remote  # scrubbed, never installed
    assert "enclave-secrets.envelope.json" in deploy


def test_deploy_requires_clean_git_archive_and_reviewed_parent_paths() -> None:
    deploy = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "status --porcelain=v1 --untracked-files=all" in deploy
    assert "Production deployment is blocked for dirty or untracked worktrees" in deploy
    assert "git -C \"$REPO_ROOT\" archive" in deploy
    assert "parent-runtime.tgz" in deploy
    assert "app.py" not in deploy
    assert "mpp-gateway/src" not in deploy
    assert "pryv_mcp" not in deploy
    assert "tests/" not in deploy


def test_parent_never_receives_build_or_signing_material() -> None:
    deploy = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    remote = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")

    assert "SIGNING_PRIVATE_KEY_PATH" not in deploy
    assert "KMSTOOL_ENCLAVE_CLI_PATH" not in deploy
    assert "docker build" not in remote
    assert "nitro-cli build-enclave" not in remote
    assert "nitro-cli sign-eif" not in remote
    assert "EIF_ARTIFACT_PATH" in deploy
    assert "release-manifest.sig" in deploy
    assert "verify_manifest_signatures" in deploy
    assert "aws kms verify" in (REPO_ROOT / "scripts/nitro/manifest_signatures.sh").read_text()
    assert "aws kms list-grants" in deploy
    assert "verify_live_signing_key_policy" in deploy
    assert "--expected-build-role-arn" in deploy


def test_recipient_key_template_forbids_grant_creation() -> None:
    policy_template = (
        REPO_ROOT / "deployment/nitro/kms/enclave-recipient-key-policy.json.tmpl"
    ).read_text(encoding="utf-8")
    assert "kms:CreateGrant" not in policy_template
    assert "kms:Create*" not in policy_template
    assert "kms:ListGrants" in policy_template


def test_parent_bootstrap_proxies_restrict_the_expected_enclave_peer() -> None:
    credentials_server = (
        REPO_ROOT / "scripts/nitro/parent_credential_server.py"
    ).read_text(encoding="utf-8")
    ciphertext_server = (
        REPO_ROOT / "scripts/nitro/parent_ciphertext_server.py"
    ).read_text(encoding="utf-8")
    bridge = (REPO_ROOT / "scripts/nitro/run_parent_bridge.sh").read_text(
        encoding="utf-8"
    )

    for server in (credentials_server, ciphertext_server):
        assert 'expected_enclave_cid = int(os.environ["ENCLAVE_CID"])' in server
        assert "addr[0] != expected_enclave_cid" in server
    assert "ENCLAVE_INSTANCE_ROLE_NAME" in credentials_server
    assert 'ENCLAVE_CID="$ENCLAVE_CID"' in bridge


def test_trusted_builder_requires_real_nitro_attestation_binaries() -> None:
    builder = (REPO_ROOT / "scripts/nitro/build_release_artifacts.sh").read_text(
        encoding="utf-8"
    )
    dockerfile = (REPO_ROOT / "Dockerfile.nitro").read_text(encoding="utf-8")
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "KMSTOOL_ENCLAVE_CLI_PATH" in builder
    assert "LIBNSM_SO_PATH" in builder
    assert '== "7f454c46"' in builder
    assert "EIF_BUILD_ROLE_ARN" in builder
    assert "assumed-role" in builder
    assert "/usr/local/lib/libnsm.so" in dockerfile
    assert "!deployment/nitro/release/libnsm.so" in dockerignore


def test_remote_cutover_fails_closed_and_scrubs_legacy_material() -> None:
    remote = (REPO_ROOT / "scripts/nitro/remote_deploy.sh").read_text(encoding="utf-8")
    assert "fail_closed_cleanup" in remote
    assert "restore_previous_runtime_resources" not in remote
    assert "systemctl stop haproxy.service" in remote
    assert "systemctl disable --now caddy.service" in remote
    assert "docker system prune --all --force --volumes" in remote
    assert "scrub_legacy_parent_material" in remote
    assert 'rm -rf -- /var/lib/caddy /etc/caddy' in remote


def test_caddy_template_cannot_terminate_or_proxy_tls() -> None:
    caddy = (REPO_ROOT / "deployment/nitro/caddy/pryv-nitro-proxy.caddy.tmpl").read_text(
        encoding="utf-8"
    )
    meaningful_lines = [
        line.strip() for line in caddy.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]
    assert meaningful_lines == []


def test_haproxy_is_tcp_pass_through_to_the_enclave_bridge() -> None:
    config = (REPO_ROOT / "deployment/nitro/haproxy/pryv-tls-passthrough.cfg.tmpl").read_text(
        encoding="utf-8"
    )
    assert "mode tcp" in config
    assert "bind :443" in config
    assert "127.0.0.1:__PARENT_PROXY_PORT__" in config
    assert "ssl crt" not in config
    assert "http-request" not in config.split("frontend pryv_enclave_tls", 1)[1].split(
        "frontend pryv_http_redirect", 1
    )[0]
