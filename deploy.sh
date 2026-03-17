#!/usr/bin/env bash
set -Eeuo pipefail

# Operator-facing defaults. Override any of these via exported env vars before running.
AWS_REGION="${AWS_REGION:-us-east-1}"
EC2_INSTANCE_ID="${EC2_INSTANCE_ID:-}"
EC2_HOST="${EC2_HOST:-}"
SSH_USER="${SSH_USER:-ec2-user}"
SSH_IDENTITY_FILE="${SSH_IDENTITY_FILE:-}"
DOMAIN_NAME="${DOMAIN_NAME:-api.pryv.ai}"
ENCLAVE_NAME="${ENCLAVE_NAME:-pryv-tee-prod}"
ENCLAVE_SECRET_ID="${ENCLAVE_SECRET_ID:-}"
ENCLAVE_CONFIG_KMS_KEY_ARN="${ENCLAVE_CONFIG_KMS_KEY_ARN:-}"
SIGNING_CERT_PATH="${SIGNING_CERT_PATH:-}"
SIGNING_PRIVATE_KEY_PATH="${SIGNING_PRIVATE_KEY_PATH:-}"
SIGNING_PRIVATE_KEY_KMS_ARN="${SIGNING_PRIVATE_KEY_KMS_ARN:-}"
KMSTOOL_ENCLAVE_CLI_PATH="${KMSTOOL_ENCLAVE_CLI_PATH:-}"
REMOTE_BASE_DIR="${REMOTE_BASE_DIR:-/opt/pryv}"
DOCKER_IMAGE_NAME="${DOCKER_IMAGE_NAME:-pryv-tee-nitro}"
EIF_OUTPUT_NAME="${EIF_OUTPUT_NAME:-pryv-tee.eif}"
SKIP_LIVE_HEALTHCHECK="${SKIP_LIVE_HEALTHCHECK:-0}"
LIVE_HEALTHCHECK_URL="${LIVE_HEALTHCHECK_URL:-}"
ENCLAVE_CID="${ENCLAVE_CID:-16}"
APP_PORT="${APP_PORT:-5000}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT:-5000}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT:-3128}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT:-7000}"
KMS_PROXY_PORT="${KMS_PROXY_PORT:-8000}"
ENCLAVE_CPU_COUNT="${ENCLAVE_CPU_COUNT:-4}"
ENCLAVE_MEMORY_MIB="${ENCLAVE_MEMORY_MIB:-4096}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
REMOTE_RELEASE_NAME="${REMOTE_RELEASE_NAME:-$(date -u +%Y%m%d%H%M%S)-$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo working)}"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pryv-nitro-deploy.XXXXXX")"
REMOTE_STAGING_DIR="/tmp/pryv-nitro-${REMOTE_RELEASE_NAME}"
SSH_TARGET=""
KEEP_REMOTE_STAGING_ON_FAILURE=1
SSH_ARGS=()

log() {
  printf '[deploy] %s\n' "$*"
}

die() {
  printf '[deploy] error: %s\n' "$*" >&2
  exit 1
}

cleanup() {
  local exit_code=$?
  if [[ $exit_code -eq 0 ]]; then
    if [[ -n "$SSH_TARGET" ]]; then
      ssh "${SSH_ARGS[@]}" "$SSH_TARGET" "rm -rf '$REMOTE_STAGING_DIR'" >/dev/null 2>&1 || true
    fi
  elif [[ $KEEP_REMOTE_STAGING_ON_FAILURE -eq 1 ]]; then
    log "remote staging kept at ${REMOTE_STAGING_DIR} for inspection"
  fi
  rm -rf "$TMP_DIR"
  exit "$exit_code"
}
trap cleanup EXIT

require_tool() {
  local tool_name=$1
  command -v "$tool_name" >/dev/null 2>&1 || die "Missing required tool: ${tool_name}"
}

require_file() {
  local file_path=$1
  [[ -f "$file_path" ]] || die "Required file does not exist: ${file_path}"
}

validate_aws_session() {
  aws sts get-caller-identity --output json >/dev/null 2>&1 || die "AWS CLI is not authenticated. Run aws sso login or export credentials before deploying."
}

resolve_ec2_host() {
  if [[ -n "$EC2_HOST" ]]; then
    return
  fi
  [[ -n "$EC2_INSTANCE_ID" ]] || die "Set EC2_HOST or EC2_INSTANCE_ID."

  log "Resolving public host for ${EC2_INSTANCE_ID}"
  EC2_HOST="$(
    aws ec2 describe-instances \
      --region "$AWS_REGION" \
      --instance-ids "$EC2_INSTANCE_ID" \
      --query 'Reservations[0].Instances[0].PublicDnsName' \
      --output text
  )"
  if [[ -z "$EC2_HOST" || "$EC2_HOST" == "None" ]]; then
    EC2_HOST="$(
      aws ec2 describe-instances \
        --region "$AWS_REGION" \
        --instance-ids "$EC2_INSTANCE_ID" \
        --query 'Reservations[0].Instances[0].PublicIpAddress' \
        --output text
    )"
  fi
  [[ -n "$EC2_HOST" && "$EC2_HOST" != "None" ]] || die "Unable to resolve an SSH host for ${EC2_INSTANCE_ID}."
}

validate_inputs() {
  local tools=(aws ssh scp tar jq openssl curl python3)
  for tool in "${tools[@]}"; do
    require_tool "$tool"
  done

  [[ -n "$AWS_REGION" ]] || die "AWS_REGION is required."
  [[ -n "$SSH_USER" ]] || die "SSH_USER is required."
  [[ -n "$DOMAIN_NAME" ]] || die "DOMAIN_NAME is required."
  [[ -n "$ENCLAVE_SECRET_ID" ]] || die "ENCLAVE_SECRET_ID is required."
  [[ -n "$ENCLAVE_CONFIG_KMS_KEY_ARN" ]] || die "ENCLAVE_CONFIG_KMS_KEY_ARN is required."
  [[ -n "$SIGNING_CERT_PATH" ]] || die "SIGNING_CERT_PATH is required."
  [[ -n "$KMSTOOL_ENCLAVE_CLI_PATH" ]] || die "KMSTOOL_ENCLAVE_CLI_PATH is required."

  if [[ -n "$SIGNING_PRIVATE_KEY_KMS_ARN" && -z "$SIGNING_PRIVATE_KEY_PATH" ]]; then
    die "KMS-backed EIF signing is not implemented in this script. Set SIGNING_PRIVATE_KEY_PATH."
  fi
  [[ -n "$SIGNING_PRIVATE_KEY_PATH" ]] || die "SIGNING_PRIVATE_KEY_PATH is required."

  require_file "$SIGNING_CERT_PATH"
  require_file "$SIGNING_PRIVATE_KEY_PATH"
  require_file "$KMSTOOL_ENCLAVE_CLI_PATH"
  if [[ -n "$SSH_IDENTITY_FILE" ]]; then
    require_file "$SSH_IDENTITY_FILE"
  fi

  validate_aws_session
}

prepare_ssh_args() {
  SSH_ARGS=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new)
  if [[ -n "$SSH_IDENTITY_FILE" ]]; then
    SSH_ARGS+=(-i "$SSH_IDENTITY_FILE")
  fi
}

fetch_and_encrypt_secret_bundle() {
  local secret_json_path ciphertext_b64_path
  secret_json_path="${TMP_DIR}/secret-bundle.json"
  ciphertext_b64_path="${TMP_DIR}/secret-bundle.ciphertext.b64"

  log "Fetching encrypted runtime config from Secrets Manager"
  aws secretsmanager get-secret-value \
    --region "$AWS_REGION" \
    --secret-id "$ENCLAVE_SECRET_ID" \
    --query 'SecretString' \
    --output text > "$secret_json_path"

  [[ -s "$secret_json_path" ]] || die "Secrets Manager returned an empty SecretString for ${ENCLAVE_SECRET_ID}."
  python3 "$REPO_ROOT/scripts/nitro/validate_secret_bundle.py" "$secret_json_path" >/dev/null

  log "Encrypting runtime config with KMS for in-enclave decrypt"
  aws kms encrypt \
    --region "$AWS_REGION" \
    --key-id "$ENCLAVE_CONFIG_KMS_KEY_ARN" \
    --plaintext "fileb://${secret_json_path}" \
    --query 'CiphertextBlob' \
    --output text > "$ciphertext_b64_path"

  openssl base64 -d -A -in "$ciphertext_b64_path" -out "${TMP_DIR}/enclave-secrets.bin"
}

create_source_snapshot() {
  log "Packing the current workspace snapshot"
  COPYFILE_DISABLE=1 COPY_EXTENDED_ATTRIBUTES_DISABLE=1 tar \
    --exclude='.git' \
    --exclude='venv' \
    --exclude='.venv' \
    --exclude='__pycache__' \
    --exclude='.pytest_cache' \
    --exclude='.mypy_cache' \
    --exclude='.DS_Store' \
    --exclude='docs' \
    --exclude='tests' \
    --exclude='test_data' \
    --exclude='test_outputs' \
    --exclude='AWSCLIV2.pkg' \
    --exclude='.env' \
    --exclude='.env.example' \
    --exclude='README.md' \
    --exclude='Caddyfile' \
    --exclude='subscription_status.log' \
    -czf "${TMP_DIR}/source.tgz" \
    -C "$REPO_ROOT" .
}

write_deploy_env() {
  cat > "${TMP_DIR}/deploy.env" <<EOF
AWS_REGION="${AWS_REGION}"
DOMAIN_NAME="${DOMAIN_NAME}"
ENCLAVE_NAME="${ENCLAVE_NAME}"
REMOTE_BASE_DIR="${REMOTE_BASE_DIR}"
REMOTE_RELEASE_NAME="${REMOTE_RELEASE_NAME}"
PRYV_DEPLOY_USER="${USER:-codex}"
DOCKER_IMAGE_NAME="${DOCKER_IMAGE_NAME}"
EIF_OUTPUT_NAME="${EIF_OUTPUT_NAME}"
ENCLAVE_CID="${ENCLAVE_CID}"
APP_PORT="${APP_PORT}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT}"
KMS_PROXY_PORT="${KMS_PROXY_PORT}"
ENCLAVE_CPU_COUNT="${ENCLAVE_CPU_COUNT}"
ENCLAVE_MEMORY_MIB="${ENCLAVE_MEMORY_MIB}"
SIGNING_PRIVATE_KEY_PATH="${SIGNING_PRIVATE_KEY_PATH}"
SIGNING_PRIVATE_KEY_KMS_ARN="${SIGNING_PRIVATE_KEY_KMS_ARN}"
EOF
}

upload_release_bundle() {
  log "Uploading source bundle and deployment materials to ${EC2_HOST}"
  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" "mkdir -p '$REMOTE_STAGING_DIR' '$REMOTE_STAGING_DIR/src'"
  scp \
    "${SSH_ARGS[@]}" \
    "${TMP_DIR}/source.tgz" \
    "${TMP_DIR}/deploy.env" \
    "${TMP_DIR}/enclave-secrets.bin" \
    "$SIGNING_CERT_PATH" \
    "$SIGNING_PRIVATE_KEY_PATH" \
    "$KMSTOOL_ENCLAVE_CLI_PATH" \
    "$SSH_TARGET:$REMOTE_STAGING_DIR/"

  local cert_base key_base kmstool_base
  cert_base="$(basename "$SIGNING_CERT_PATH")"
  key_base="$(basename "$SIGNING_PRIVATE_KEY_PATH")"
  kmstool_base="$(basename "$KMSTOOL_ENCLAVE_CLI_PATH")"

  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" \
    "if [[ '$cert_base' != 'signing-cert.pem' ]]; then mv '$REMOTE_STAGING_DIR/$cert_base' '$REMOTE_STAGING_DIR/signing-cert.pem'; fi && \
     if [[ '$key_base' != 'signing-key.pem' ]]; then mv '$REMOTE_STAGING_DIR/$key_base' '$REMOTE_STAGING_DIR/signing-key.pem'; fi && \
     if [[ '$kmstool_base' != 'kmstool_enclave_cli' ]]; then mv '$REMOTE_STAGING_DIR/$kmstool_base' '$REMOTE_STAGING_DIR/kmstool_enclave_cli'; fi && \
     tar -xzf '$REMOTE_STAGING_DIR/source.tgz' -C '$REMOTE_STAGING_DIR/src'"
}

run_remote_deploy() {
  log "Running parent-host bootstrap, EIF build, verification, and cutover"
  ssh "${SSH_ARGS[@]}" "$SSH_TARGET" \
    "sudo bash '$REMOTE_STAGING_DIR/src/scripts/nitro/remote_deploy.sh' --staging-dir '$REMOTE_STAGING_DIR'"
}

run_live_health_check() {
  local attempt status
  local healthcheck_url
  if [[ "$SKIP_LIVE_HEALTHCHECK" == "1" ]]; then
    log "Skipping live health check because SKIP_LIVE_HEALTHCHECK=1"
    return
  fi
  healthcheck_url="${LIVE_HEALTHCHECK_URL:-https://${DOMAIN_NAME}/health/presidio}"
  log "Running live health check against ${healthcheck_url}"
  for attempt in $(seq 1 20); do
    status="$(curl -sS -o "${TMP_DIR}/live-health.json" -w '%{http_code}' "${healthcheck_url}" || true)"
    if [[ "$status" == "200" ]]; then
      log "Live health check succeeded."
      return
    fi
    sleep 3
  done
  die "Live health check failed for ${healthcheck_url}"
}

main() {
  validate_inputs
  prepare_ssh_args
  resolve_ec2_host
  SSH_TARGET="${SSH_USER}@${EC2_HOST}"

  fetch_and_encrypt_secret_bundle
  create_source_snapshot
  write_deploy_env
  upload_release_bundle
  run_remote_deploy
  run_live_health_check
  log "Deployment completed successfully."
}

main "$@"
