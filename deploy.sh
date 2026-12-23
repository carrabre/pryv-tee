#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

# Deploys only prebuilt, KMS-signed Nitro artifacts. This script never sends a
# dotenv, plaintext secret, signing key, working-tree snapshot, or Docker build
# context to the parent instance.

AWS_REGION="${AWS_REGION:-us-east-1}"
EC2_INSTANCE_ID="${EC2_INSTANCE_ID:-}"
EC2_HOST="${EC2_HOST:-}"
SSH_USER="${SSH_USER:-ec2-user}"
SSH_PORT="${SSH_PORT:-}"
SSH_IDENTITY_FILE="${SSH_IDENTITY_FILE:-}"
DOMAIN_NAME="${DOMAIN_NAME:-}"
ENCLAVE_NAME="${ENCLAVE_NAME:-pryv-tee}"
ENCLAVE_SECRET_ID="${ENCLAVE_SECRET_ID:-}"
ENCLAVE_CONFIG_KMS_KEY_ARN="${ENCLAVE_CONFIG_KMS_KEY_ARN:-}"
ENCLAVE_INSTANCE_ROLE_ARN="${ENCLAVE_INSTANCE_ROLE_ARN:-}"
ENCLAVE_INSTANCE_ROLE_POLICY_ARN="${ENCLAVE_INSTANCE_ROLE_POLICY_ARN:-}"
EIF_SIGNING_KMS_KEY_ARN="${EIF_SIGNING_KMS_KEY_ARN:-}"
EIF_BUILD_ROLE_ARN="${EIF_BUILD_ROLE_ARN:-}"
PQ_MANIFEST_SIGNING_KMS_KEY_ARN="${PQ_MANIFEST_SIGNING_KMS_KEY_ARN:-}"
EIF_ARTIFACT_PATH="${EIF_ARTIFACT_PATH:-}"
EIF_MANIFEST_PATH="${EIF_MANIFEST_PATH:-}"
EIF_MANIFEST_SIGNATURE_PATH="${EIF_MANIFEST_SIGNATURE_PATH:-}"
EIF_DESCRIBE_PATH="${EIF_DESCRIBE_PATH:-}"
EIF_SBOM_PATH="${EIF_SBOM_PATH:-}"
REMOTE_BASE_DIR="${REMOTE_BASE_DIR:-/opt/pryv-tee}"
EIF_OUTPUT_NAME="${EIF_OUTPUT_NAME:-pryv-tee.eif}"
ENCLAVE_CID="${ENCLAVE_CID:-16}"
APP_PORT="${APP_PORT:-5000}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT:-5000}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT:-3128}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT:-7000}"
PARENT_SECRET_BUNDLE_VSOCK_PORT="${PARENT_SECRET_BUNDLE_VSOCK_PORT:-7001}"
KMS_PROXY_PORT="${KMS_PROXY_PORT:-8000}"
ENCLAVE_CPU_COUNT="${ENCLAVE_CPU_COUNT:-4}"
ENCLAVE_MEMORY_MIB="${ENCLAVE_MEMORY_MIB:-10240}"
LIVE_HEALTHCHECK_URL="${LIVE_HEALTHCHECK_URL:-}"
EXPECTED_NITRO_TLS_PROFILE="${EXPECTED_NITRO_TLS_PROFILE:-strict}"
PRYV_DEDICATED_HOST="${PRYV_DEDICATED_HOST:-0}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
SOURCE_COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
REMOTE_RELEASE_NAME="${REMOTE_RELEASE_NAME:-$(date -u +%Y%m%d%H%M%S)-${SOURCE_COMMIT:0:12}}"
STAGING_NONCE="$(openssl rand -hex 12)"
REMOTE_STAGING_DIR="/tmp/pryv-nitro.${REMOTE_RELEASE_NAME}.${STAGING_NONCE}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pryv-nitro-deploy.XXXXXX")"
DEPLOY_PYTHON="${DEPLOY_PYTHON:-}"
SSH_TARGET=""
TLS_SPKI_PIN_SHA256=""
RELEASE_SECURITY_EPOCH=""
SSH_ARGS=()

log() { printf '[deploy] %s\n' "$*"; }
die() { printf '[deploy] error: %s\n' "$*" >&2; exit 1; }

secure_delete_local_file() {
  local path="$1"
  [[ -f "$path" ]] || return 0
  if command -v shred >/dev/null 2>&1; then
    shred -u -- "$path" 2>/dev/null || rm -f -- "$path"
  else
    rm -P -- "$path" 2>/dev/null || rm -f -- "$path"
  fi
}

cleanup() {
  local exit_code=$?
  secure_delete_local_file "${TMP_DIR}/secret-bundle.json"
  secure_delete_local_file "${TMP_DIR}/data-key.bin"
  secure_delete_local_file "${TMP_DIR}/data-key.ciphertext.b64"
  if [[ -n "$SSH_TARGET" && "$REMOTE_STAGING_DIR" == /tmp/pryv-nitro.* ]]; then
    ssh "${SSH_ARGS[@]}" "$SSH_TARGET" "rm -rf -- '$REMOTE_STAGING_DIR'" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$TMP_DIR"
  exit "$exit_code"
}
trap cleanup EXIT

require_tool() {
  command -v "$1" >/dev/null 2>&1 || die "Missing required tool: $1"
}

require_file() {
  [[ -f "$1" ]] || die "Required file does not exist: $1"
}

load_operator_env_from_local_dotenv() {
  local dotenv_path="${PRYV_DOTENV_PATH:-${REPO_ROOT}/.env}"
  [[ -f "$dotenv_path" ]] || return 0
  set -a
  # Operator-side only. No bytes from this file are placed in a parent artifact.
  # shellcheck disable=SC1090
  source "$dotenv_path"
  set +a
}

select_deploy_python() {
  if [[ -n "$DEPLOY_PYTHON" ]]; then
    return
  fi
  if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    DEPLOY_PYTHON="${REPO_ROOT}/.venv/bin/python"
  else
    DEPLOY_PYTHON="$(command -v python3 || true)"
  fi
  [[ -n "$DEPLOY_PYTHON" ]] || die "A Python interpreter is required."
  "$DEPLOY_PYTHON" -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM' >/dev/null 2>&1 || \
    die "DEPLOY_PYTHON must provide the cryptography package."
}

validate_clean_source() {
  [[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "Unable to resolve a full Git commit."
  if [[ -n "$(git -C "$REPO_ROOT" status --porcelain=v1 --untracked-files=all)" ]]; then
    die "Production deployment is blocked for dirty or untracked worktrees. Commit and review the exact release first."
  fi
  [[ "$REMOTE_RELEASE_NAME" =~ ^[A-Za-z0-9._-]+$ ]] || die "REMOTE_RELEASE_NAME contains unsafe characters."
}

validate_inputs() {
  local tools=(aws curl git go jq openssl scp ssh tar)
  for tool_name in "${tools[@]}"; do require_tool "$tool_name"; done
  select_deploy_python
  validate_clean_source
  (cd "$REPO_ROOT/scripts/pqtls" && go build -trimpath -o "$TMP_DIR/tlscheck" .)
  for variable_name in \
    AWS_REGION DOMAIN_NAME ENCLAVE_SECRET_ID ENCLAVE_CONFIG_KMS_KEY_ARN \
    ENCLAVE_INSTANCE_ROLE_ARN ENCLAVE_INSTANCE_ROLE_POLICY_ARN \
    EIF_SIGNING_KMS_KEY_ARN PQ_MANIFEST_SIGNING_KMS_KEY_ARN EXPECTED_RELEASE_SECURITY_EPOCH \
    EIF_BUILD_ROLE_ARN EIF_ARTIFACT_PATH EIF_MANIFEST_PATH \
    EIF_MANIFEST_SIGNATURE_PATH EIF_DESCRIBE_PATH EIF_SBOM_PATH; do
    [[ -n "${!variable_name:-}" ]] || die "$variable_name is required."
  done
  [[ "$ENCLAVE_INSTANCE_ROLE_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/.+ ]] || die "ENCLAVE_INSTANCE_ROLE_ARN is invalid."
  [[ "$ENCLAVE_INSTANCE_ROLE_POLICY_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:policy/.+ ]] || die "ENCLAVE_INSTANCE_ROLE_POLICY_ARN is invalid."
  [[ "$EIF_BUILD_ROLE_ARN" =~ ^arn:(aws|aws-us-gov|aws-cn):iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || die "EIF_BUILD_ROLE_ARN is invalid."
  [[ "$PRYV_DEDICATED_HOST" == "1" ]] || die "Set PRYV_DEDICATED_HOST=1 only after confirming this host has no unrelated workloads; legacy credential scrubbing is mandatory."
  for path in \
    "$EIF_ARTIFACT_PATH" "$EIF_MANIFEST_PATH" "$EIF_MANIFEST_SIGNATURE_PATH" \
    "$EIF_DESCRIBE_PATH" "$EIF_SBOM_PATH"; do
    require_file "$path"
  done
  [[ "$(basename "$EIF_ARTIFACT_PATH")" == "$EIF_OUTPUT_NAME" ]] || die "EIF artifact filename must be $EIF_OUTPUT_NAME."
  [[ -z "$SSH_IDENTITY_FILE" ]] || require_file "$SSH_IDENTITY_FILE"
  aws sts get-caller-identity --output json >/dev/null 2>&1 || \
    die "AWS CLI is not authenticated. Refresh the operator session before deploying."
}

prepare_ssh_args() {
  SSH_ARGS=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new)
  [[ -z "$SSH_PORT" ]] || SSH_ARGS+=(-o Port="$SSH_PORT")
  [[ -z "$SSH_IDENTITY_FILE" ]] || SSH_ARGS+=(-i "$SSH_IDENTITY_FILE")
}

resolve_ec2_host() {
  [[ -z "$EC2_HOST" ]] || return 0
  [[ -n "$EC2_INSTANCE_ID" ]] || die "Set EC2_HOST or EC2_INSTANCE_ID."
  EC2_HOST="$(aws ec2 describe-instances \
    --region "$AWS_REGION" \
    --instance-ids "$EC2_INSTANCE_ID" \
    --query 'Reservations[0].Instances[0].PublicDnsName' \
    --output text)"
  if [[ -z "$EC2_HOST" || "$EC2_HOST" == "None" ]]; then
    EC2_HOST="$(aws ec2 describe-instances \
      --region "$AWS_REGION" \
      --instance-ids "$EC2_INSTANCE_ID" \
      --query 'Reservations[0].Instances[0].PublicIpAddress' \
      --output text)"
  fi
  [[ -n "$EC2_HOST" && "$EC2_HOST" != "None" ]] || die "Unable to resolve the EC2 SSH host."
}

verify_release_artifacts() {
  local sbom_expected sbom_actual minimum_memory_mib
  source "$REPO_ROOT/scripts/nitro/manifest_signatures.sh"
  verify_manifest_signatures "$EIF_MANIFEST_PATH" "$EIF_MANIFEST_SIGNATURE_PATH"

  TLS_SPKI_PIN_SHA256="$("$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/verify_release_artifact.py" \
    --manifest "$EIF_MANIFEST_PATH" \
    --eif "$EIF_ARTIFACT_PATH" \
    --describe-eif-json "$EIF_DESCRIBE_PATH" \
    --expected-source-commit "$SOURCE_COMMIT" \
    --expected-recipient-key-arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --expected-signing-key-arn "$EIF_SIGNING_KMS_KEY_ARN" \
    --expected-build-role-arn "$EIF_BUILD_ROLE_ARN" \
    --print-field tlsSpkiSha256)" || die "Release artifact verification failed."
  [[ "$(jq -er '.transport.profile' "$EIF_MANIFEST_PATH")" == "$EXPECTED_NITRO_TLS_PROFILE" ]] || \
    die "Signed TLS profile differs from EXPECTED_NITRO_TLS_PROFILE."
  RELEASE_SECURITY_EPOCH="$(jq -er '.release.securityEpoch' "$EIF_MANIFEST_PATH")"
  [[ "$RELEASE_SECURITY_EPOCH" =~ ^[0-9a-f]{32}$ ]] || \
    die "The signed release security epoch is invalid."
  [[ "$RELEASE_SECURITY_EPOCH" == "$EXPECTED_RELEASE_SECURITY_EPOCH" ]] || \
    die "Signed release security epoch differs from the operator-approved release."
  # The Nitro CLI starts no enclave with less than four times the size of its image. The parent would only notice
  # after the cutover.
  minimum_memory_mib="$(jq -er '.artifact.sizeBytes / 1048576 | ceil * 4' "$EIF_MANIFEST_PATH")"
  (( ENCLAVE_MEMORY_MIB >= minimum_memory_mib )) || \
    die "ENCLAVE_MEMORY_MIB must be at least ${minimum_memory_mib} for this image."

  sbom_expected="$(jq -er '.builder.sbomSha384' "$EIF_MANIFEST_PATH" | tr '[:upper:]' '[:lower:]')"
  sbom_actual="$(openssl dgst -sha384 "$EIF_SBOM_PATH" | awk '{print $NF}')"
  [[ "$sbom_expected" == "$sbom_actual" ]] || die "SBOM digest does not match the signed manifest."
}

verify_live_signing_key_policy() {
  local key_arn="$1" key_spec="$2"
  local policy_path grants_path metadata_path
  policy_path="${TMP_DIR}/artifact-signing-key-policy.json"
  grants_path="${TMP_DIR}/artifact-signing-key-grants.json"
  metadata_path="${TMP_DIR}/artifact-signing-key-metadata.json"

  aws kms describe-key \
    --region "$AWS_REGION" \
    --key-id "$key_arn" \
    --output json > "$metadata_path"
  jq -e --arg spec "$key_spec" '
    .KeyMetadata.Enabled == true and
    .KeyMetadata.KeyUsage == "SIGN_VERIFY" and
    .KeyMetadata.KeySpec == $spec and
    (.KeyMetadata.Origin == "AWS_KMS" or .KeyMetadata.Origin == "AWS_CLOUDHSM")
  ' "$metadata_path" >/dev/null || die "The artifact-signing key is not an enabled, non-exportable signing key with the expected specification."

  aws kms get-key-policy \
    --region "$AWS_REGION" \
    --key-id "$key_arn" \
    --policy-name default \
    --query Policy \
    --output text > "$policy_path"
  "$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/verify_signing_key_policy.py" \
    --policy "$policy_path" \
    --build-role-arn "$EIF_BUILD_ROLE_ARN" || \
    die "The signing key policy permits an unapproved release signer."

  aws kms list-grants \
    --region "$AWS_REGION" \
    --key-id "$key_arn" \
    --output json > "$grants_path"
  jq -e '(.Grants | type == "array" and length == 0)' "$grants_path" >/dev/null || \
    die "The artifact-signing KMS key has an unauthorized grant."
}

verify_live_kms_attestation_policy() {
  local policy_path grants_path metadata_path pcr0 pcr1 pcr2 pcr8
  policy_path="${TMP_DIR}/recipient-key-policy.json"
  metadata_path="${TMP_DIR}/recipient-key-metadata.json"
  aws kms describe-key \
    --region "$AWS_REGION" \
    --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --output json > "$metadata_path"
  jq -e '
    .KeyMetadata.Enabled == true and
    .KeyMetadata.KeyUsage == "ENCRYPT_DECRYPT" and
    .KeyMetadata.KeySpec == "SYMMETRIC_DEFAULT" and
    .KeyMetadata.MultiRegion == false and
    (.KeyMetadata.Origin == "AWS_KMS" or .KeyMetadata.Origin == "AWS_CLOUDHSM")
  ' "$metadata_path" >/dev/null || \
    die "The recipient key must be an enabled, single-region, non-exportable symmetric KMS key."
  aws kms get-key-policy \
    --region "$AWS_REGION" \
    --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --policy-name default \
    --query Policy \
    --output text > "$policy_path"
  pcr0="$(jq -er '.measurements.PCR0' "$EIF_MANIFEST_PATH" | tr '[:upper:]' '[:lower:]')"
  pcr1="$(jq -er '.measurements.PCR1' "$EIF_MANIFEST_PATH" | tr '[:upper:]' '[:lower:]')"
  pcr2="$(jq -er '.measurements.PCR2' "$EIF_MANIFEST_PATH" | tr '[:upper:]' '[:lower:]')"
  pcr8="$(jq -er '.measurements.PCR8' "$EIF_MANIFEST_PATH" | tr '[:upper:]' '[:lower:]')"
  "$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/verify_kms_key_policy.py" \
    --policy "$policy_path" \
    --enclave-role-arn "$ENCLAVE_INSTANCE_ROLE_ARN" \
    --pcr0 "$pcr0" \
    --pcr1 "$pcr1" \
    --pcr2 "$pcr2" \
    --pcr8 "$pcr8" || die "Live KMS policy is not locked to this release."

  grants_path="${TMP_DIR}/recipient-key-grants.json"
  aws kms list-grants \
    --region "$AWS_REGION" \
    --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --output json > "$grants_path"
  jq -e '(.Grants | type == "array" and length == 0)' "$grants_path" >/dev/null || \
    die "The recipient KMS key has a grant that could bypass the measured key policy."
}

verify_live_instance_role_policy() {
  local role_name inline_count attached_count attached_arn version_id policy_path
  role_name="${ENCLAVE_INSTANCE_ROLE_ARN##*/}"
  inline_count="$(aws iam list-role-policies \
    --role-name "$role_name" \
    --query 'length(PolicyNames)' \
    --output text)"
  [[ "$inline_count" == "0" ]] || die "The enclave instance role must not have inline policies."
  attached_count="$(aws iam list-attached-role-policies \
    --role-name "$role_name" \
    --query 'length(AttachedPolicies)' \
    --output text)"
  [[ "$attached_count" == "1" ]] || die "The enclave instance role must have exactly one managed policy."
  attached_arn="$(aws iam list-attached-role-policies \
    --role-name "$role_name" \
    --query 'AttachedPolicies[0].PolicyArn' \
    --output text)"
  [[ "$attached_arn" == "$ENCLAVE_INSTANCE_ROLE_POLICY_ARN" ]] || die "Unexpected managed policy on the enclave instance role."
  version_id="$(aws iam get-policy \
    --policy-arn "$ENCLAVE_INSTANCE_ROLE_POLICY_ARN" \
    --query 'Policy.DefaultVersionId' \
    --output text)"
  policy_path="${TMP_DIR}/enclave-instance-role-policy.json"
  aws iam get-policy-version \
    --policy-arn "$ENCLAVE_INSTANCE_ROLE_POLICY_ARN" \
    --version-id "$version_id" \
    --query 'PolicyVersion.Document' \
    --output json > "$policy_path"
  "$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/verify_instance_role_policy.py" \
    --policy "$policy_path" \
    --recipient-key-arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" || \
    die "The enclave instance role has broader AWS permissions than permitted."
}

create_parent_runtime_snapshot() {
  local -a runtime_paths=(
    deployment/nitro/haproxy/pryv-tls-passthrough.cfg.tmpl
    deployment/nitro/run-enclave.json.tmpl
    deployment/nitro/systemd/pryv-egress-proxy.service
    deployment/nitro/systemd/pryv-enclave.service
    deployment/nitro/systemd/pryv-kms-proxy.service
    deployment/nitro/systemd/pryv-parent-bridge.service
    scripts/nitro/bootstrap_parent.sh
    scripts/nitro/http_connect_proxy.py
    scripts/nitro/parent_ciphertext_server.py
    scripts/nitro/parent_credential_server.py
    scripts/nitro/remote_deploy.sh
    scripts/nitro/run_enclave.sh
    scripts/nitro/run_parent_bridge.sh
    scripts/nitro/terminate_enclave.sh
    scripts/nitro/verify_release_artifact.py
    scripts/nitro/vsock_forwarder.py
  )
  log "Exporting the reviewed parent-runtime allowlist from ${SOURCE_COMMIT}"
  git -C "$REPO_ROOT" archive \
    --format=tar.gz \
    --output="${TMP_DIR}/parent-runtime.tgz" \
    "$SOURCE_COMMIT" \
    -- "${runtime_paths[@]}"
  if tar -tzf "${TMP_DIR}/parent-runtime.tgz" | grep -Eq '(^|/)(\.env($|\.)|[^/]*\.(pem|key|p8|p12|secret)$)'; then
    die "A forbidden secret-shaped path entered the parent runtime archive."
  fi
}

prepare_secret_envelope() {
  local secret_json_path data_key_path encrypted_key_b64_path encrypted_key_path
  secret_json_path="${TMP_DIR}/secret-bundle.json"
  data_key_path="${TMP_DIR}/data-key.bin"
  encrypted_key_b64_path="${TMP_DIR}/data-key.ciphertext.b64"
  encrypted_key_path="${TMP_DIR}/data-key.ciphertext.bin"

  log "Fetching the enclave-only secret bundle on the trusted operator"
  aws secretsmanager get-secret-value \
    --region "$AWS_REGION" \
    --secret-id "$ENCLAVE_SECRET_ID" \
    --query SecretString \
    --output text > "$secret_json_path"
  [[ -s "$secret_json_path" ]] || die "Secrets Manager returned an empty bundle."

  PRYV_SOURCE_COMMIT="$SOURCE_COMMIT" \
  PRYV_TLS_PIN="$TLS_SPKI_PIN_SHA256" \
  PRYV_SECURITY_EPOCH="$RELEASE_SECURITY_EPOCH" \
    "$DEPLOY_PYTHON" - "$secret_json_path" <<'PY'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
bundle = json.loads(path.read_text(encoding="utf-8"))
bundle["metadata"] = {
    "releaseSecurityEpoch": os.environ["PRYV_SECURITY_EPOCH"],
    "sourceCommit": os.environ["PRYV_SOURCE_COMMIT"],
    "tlsSpkiSha256": os.environ["PRYV_TLS_PIN"],
}
path.write_text(json.dumps(bundle, separators=(",", ":")) + "\n", encoding="utf-8")
PY

  "$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/validate_secret_bundle.py" \
    --require-enclave-tls \
    --expected-source-commit "$SOURCE_COMMIT" \
    --expected-tls-spki-pin "$TLS_SPKI_PIN_SHA256" \
    --expected-release-security-epoch "$RELEASE_SECURITY_EPOCH" \
    "$secret_json_path" >/dev/null || die "The enclave secret bundle failed strict validation."

  openssl rand 32 > "$data_key_path"
  aws kms encrypt \
    --region "$AWS_REGION" \
    --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --plaintext "fileb://${data_key_path}" \
    --query CiphertextBlob \
    --output text > "$encrypted_key_b64_path"
  openssl base64 -d -A -in "$encrypted_key_b64_path" -out "$encrypted_key_path"

  "$DEPLOY_PYTHON" "$REPO_ROOT/scripts/nitro/secret_envelope.py" \
    --plaintext "$secret_json_path" \
    --data-key "$data_key_path" \
    --encrypted-data-key "$encrypted_key_path" \
    --source-commit "$SOURCE_COMMIT" \
    --tls-spki-pin "$TLS_SPKI_PIN_SHA256" \
    --release-security-epoch "$RELEASE_SECURITY_EPOCH" \
    --output "${TMP_DIR}/enclave-secrets.envelope.json"

  secure_delete_local_file "$secret_json_path"
  secure_delete_local_file "$data_key_path"
  secure_delete_local_file "$encrypted_key_b64_path"
  rm -f -- "$encrypted_key_path"
}

write_deployment_json() {
  jq -n \
    --arg aws_region "$AWS_REGION" \
    --arg domain_name "$DOMAIN_NAME" \
    --arg enclave_name "$ENCLAVE_NAME" \
    --arg remote_base_dir "$REMOTE_BASE_DIR" \
    --arg release_name "$REMOTE_RELEASE_NAME" \
    --arg source_commit "$SOURCE_COMMIT" \
    --arg release_security_epoch "$RELEASE_SECURITY_EPOCH" \
    --arg eif_output_name "$EIF_OUTPUT_NAME" \
    --arg enclave_cid "$ENCLAVE_CID" \
    --arg app_port "$APP_PORT" \
    --arg parent_proxy_port "$PARENT_PROXY_PORT" \
    --arg parent_egress_proxy_port "$PARENT_EGRESS_PROXY_PORT" \
    --arg parent_credentials_vsock_port "$PARENT_CREDENTIALS_VSOCK_PORT" \
    --arg parent_secret_bundle_vsock_port "$PARENT_SECRET_BUNDLE_VSOCK_PORT" \
    --arg kms_proxy_port "$KMS_PROXY_PORT" \
    --arg enclave_cpu_count "$ENCLAVE_CPU_COUNT" \
    --arg enclave_memory_mib "$ENCLAVE_MEMORY_MIB" \
    --arg recipient_key_arn "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --arg enclave_instance_role_arn "$ENCLAVE_INSTANCE_ROLE_ARN" \
    --arg signing_key_arn "$EIF_SIGNING_KMS_KEY_ARN" \
    --arg build_role_arn "$EIF_BUILD_ROLE_ARN" \
    --arg tls_pin "$TLS_SPKI_PIN_SHA256" \
    '{
      schemaVersion: 1,
      dedicatedHost: true,
      awsRegion: $aws_region,
      domainName: $domain_name,
      enclaveName: $enclave_name,
      remoteBaseDir: $remote_base_dir,
      releaseName: $release_name,
      sourceCommit: $source_commit,
      releaseSecurityEpoch: $release_security_epoch,
      eifOutputName: $eif_output_name,
      enclaveCid: ($enclave_cid | tonumber),
      appPort: ($app_port | tonumber),
      parentProxyPort: ($parent_proxy_port | tonumber),
      parentEgressProxyPort: ($parent_egress_proxy_port | tonumber),
      parentCredentialsVsockPort: ($parent_credentials_vsock_port | tonumber),
      parentSecretBundleVsockPort: ($parent_secret_bundle_vsock_port | tonumber),
      kmsProxyPort: ($kms_proxy_port | tonumber),
      enclaveCpuCount: ($enclave_cpu_count | tonumber),
      enclaveMemoryMib: ($enclave_memory_mib | tonumber),
      recipientKeyArn: $recipient_key_arn,
      enclaveInstanceRoleArn: $enclave_instance_role_arn,
      artifactSigningKeyArn: $signing_key_arn,
      artifactBuildRoleArn: $build_role_arn,
      tlsSpkiSha256: $tls_pin
    }' > "${TMP_DIR}/deployment.json"
}

build_parent_probe() {
  local machine target_arch
  machine="$(ssh "${SSH_ARGS[@]}" "$SSH_TARGET" uname -m)"
  case "$machine" in
    x86_64) target_arch=amd64 ;;
    aarch64) target_arch=arm64 ;;
    *) die "Unsupported Nitro parent architecture." ;;
  esac
  (cd "$REPO_ROOT/scripts/pqtls" && CGO_ENABLED=0 GOOS=linux GOARCH="$target_arch" \
    go build -trimpath -o "$TMP_DIR/parent-tlscheck" .)
}

upload_release_bundle() {
  local signatures=("${TMP_DIR}/release-manifest.sig")
  install -m 0444 "$(dirname "$EIF_MANIFEST_PATH")/release-manifest.mldsa.sig" "${TMP_DIR}/release-manifest.mldsa.sig"
  signatures+=("${TMP_DIR}/release-manifest.mldsa.sig")
  install -m 0444 "$EIF_ARTIFACT_PATH" "${TMP_DIR}/${EIF_OUTPUT_NAME}"
  install -m 0444 "$EIF_MANIFEST_PATH" "${TMP_DIR}/release-manifest.json"
  install -m 0444 "$EIF_MANIFEST_SIGNATURE_PATH" "${TMP_DIR}/release-manifest.sig"
  install -m 0444 "$EIF_DESCRIBE_PATH" "${TMP_DIR}/describe-eif.builder.json"
  install -m 0444 "$EIF_SBOM_PATH" "${TMP_DIR}/sbom.cdx.json"

  log "Uploading opaque and public release materials to ${EC2_HOST}"
  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" \
    "umask 077; install -d -m 0700 '$REMOTE_STAGING_DIR' '$REMOTE_STAGING_DIR/runtime'"
  scp "${SSH_ARGS[@]}" \
    "${TMP_DIR}/parent-runtime.tgz" \
    "${TMP_DIR}/parent-tlscheck" \
    "${TMP_DIR}/deployment.json" \
    "${TMP_DIR}/enclave-secrets.envelope.json" \
    "${TMP_DIR}/${EIF_OUTPUT_NAME}" \
    "${TMP_DIR}/release-manifest.json" \
    "${signatures[@]}" \
    "${TMP_DIR}/describe-eif.builder.json" \
    "${TMP_DIR}/sbom.cdx.json" \
    "$SSH_TARGET:$REMOTE_STAGING_DIR/"
  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" \
    "tar -xzf '$REMOTE_STAGING_DIR/parent-runtime.tgz' -C '$REMOTE_STAGING_DIR/runtime' && chmod -R go-rwx '$REMOTE_STAGING_DIR'"
}

run_remote_deploy() {
  log "Installing the prebuilt EIF and cutting over to enclave TLS"
  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" \
    "sudo PRYV_DEPLOY_PARENT=1 bash '$REMOTE_STAGING_DIR/runtime/scripts/nitro/remote_deploy.sh' --staging-dir '$REMOTE_STAGING_DIR'"
}

run_live_health_check() {
  local healthcheck_url
  healthcheck_url="${LIVE_HEALTHCHECK_URL:-https://${DOMAIN_NAME}/health/presidio}"
  log "Verifying the signed enclave pin and measured TLS profile from the operator"
  for _attempt in $(seq 1 20); do
    if "$TMP_DIR/tlscheck" -url "$healthcheck_url" -pin "$TLS_SPKI_PIN_SHA256" -profile "$EXPECTED_NITRO_TLS_PROFILE"; then
      return 0
    fi
    sleep 3
  done
  die "Pinned live health check failed for ${healthcheck_url}."
}

main() {
  load_operator_env_from_local_dotenv
  validate_inputs
  prepare_ssh_args
  resolve_ec2_host
  SSH_TARGET="${SSH_USER}@${EC2_HOST}"
  verify_release_artifacts
  verify_live_signing_key_policy "$EIF_SIGNING_KMS_KEY_ARN" ECC_NIST_P384
  verify_live_signing_key_policy "$PQ_MANIFEST_SIGNING_KMS_KEY_ARN" ML_DSA_65
  verify_live_kms_attestation_policy
  verify_live_instance_role_policy
  create_parent_runtime_snapshot
  build_parent_probe
  prepare_secret_envelope
  write_deployment_json
  upload_release_bundle
  run_remote_deploy
  run_live_health_check
  log "Deployment completed with enclave TLS and attested KMS enforcement."
}

main "$@"
