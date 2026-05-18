#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
  cat <<'EOF'
Usage: remote_deploy.sh --staging-dir <dir>
EOF
}

STAGING_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --staging-dir)
      STAGING_DIR="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ -z "$STAGING_DIR" ]]; then
  echo "--staging-dir is required." >&2
  exit 1
fi
if [[ "${EUID}" -ne 0 ]]; then
  echo "remote_deploy.sh must run as root." >&2
  exit 1
fi

DEPLOY_ENV_PATH="${STAGING_DIR}/deploy.env"
if [[ ! -f "$DEPLOY_ENV_PATH" ]]; then
  echo "Missing deploy env file: ${DEPLOY_ENV_PATH}" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$DEPLOY_ENV_PATH"
if [[ -f "${STAGING_DIR}/local-dotenv.env" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${STAGING_DIR}/local-dotenv.env"
  set +a
fi

SRC_DIR="${STAGING_DIR}/src"
SECRET_BLOB_PATH="${STAGING_DIR}/enclave-secrets.bin"
SIGNING_CERT_REMOTE_PATH="${STAGING_DIR}/signing-cert.pem"
SIGNING_KEY_REMOTE_PATH="${STAGING_DIR}/signing-key.pem"
KMSTOOL_REMOTE_PATH="${STAGING_DIR}/kmstool_enclave_cli"

REMOTE_BASE_DIR="${REMOTE_BASE_DIR:-/opt/pryv}"
REMOTE_RELEASES_DIR="${REMOTE_BASE_DIR}/releases"
CURRENT_LINK="${REMOTE_BASE_DIR}/current"
SHARED_DIR="${REMOTE_BASE_DIR}/shared"
REMOTE_RELEASE_NAME="${REMOTE_RELEASE_NAME:?REMOTE_RELEASE_NAME is required}"
RELEASE_DIR="${REMOTE_RELEASES_DIR}/${REMOTE_RELEASE_NAME}"
MCP_VENV_DIR="${RELEASE_DIR}/.mcp-venv"
ARTIFACTS_STORAGE_ROOT="${ARTIFACTS_STORAGE_ROOT:-}"
ARTIFACTS_DIR=""
RENDERED_DIR="${RELEASE_DIR}/deployment/nitro/rendered"
RUN_ENCLAVE_CONFIG_PATH="${CURRENT_LINK}/deployment/nitro/rendered/run-enclave.json"
EIF_PATH="${CURRENT_LINK}/artifacts/${EIF_OUTPUT_NAME}"
ENCLAVE_ID_FILE="/run/pryv/enclave-id"
NITRO_ENV_FILE="/etc/pryv/nitro.env"
MPP_GATEWAY_ENV_FILE="/etc/pryv/mpp-gateway.env"
MCP_ENV_FILE="/etc/pryv/mcp.env"
LOCAL_DOTENV_REMOTE_PATH="${STAGING_DIR}/local-dotenv.env"
LOCAL_DOTENV_ENV_FILE="/etc/pryv/local-dotenv.env"
TMP_BUILD_ROOT=""
PREVIOUS_CURRENT="$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)"
if [[ "$PREVIOUS_CURRENT" == "$CURRENT_LINK" ]]; then
  PREVIOUS_CURRENT=""
fi
ROLLED_FORWARD=0
CADDY_RELOAD_NEEDED=0

cleanup() {
  local exit_code=$?
  if [[ -f "$SIGNING_KEY_REMOTE_PATH" ]]; then
    shred -u "$SIGNING_KEY_REMOTE_PATH" 2>/dev/null || rm -f "$SIGNING_KEY_REMOTE_PATH"
  fi
  if [[ -f "${RELEASE_DIR}/.signing-key.pem" ]]; then
    shred -u "${RELEASE_DIR}/.signing-key.pem" 2>/dev/null || rm -f "${RELEASE_DIR}/.signing-key.pem"
  fi
  rm -f "${RELEASE_DIR}/.signing-cert.pem"
  rm -rf "$TMP_BUILD_ROOT"
  if [[ $exit_code -ne 0 && $ROLLED_FORWARD -eq 1 && -n "$PREVIOUS_CURRENT" ]]; then
    ln -sfn "$PREVIOUS_CURRENT" "$CURRENT_LINK"
    systemctl stop pryv-mcp.service 2>/dev/null || true
    systemctl stop pryv-mpp-gateway.service 2>/dev/null || true
    systemctl stop pryv-enclave.service 2>/dev/null || true
    systemctl stop pryv-parent-bridge.service 2>/dev/null || true
    systemctl stop pryv-egress-proxy.service 2>/dev/null || true
    restore_previous_runtime_resources 2>/dev/null || true
    systemctl start pryv-kms-proxy.service 2>/dev/null || true
    systemctl start pryv-egress-proxy.service 2>/dev/null || true
    systemctl start pryv-parent-bridge.service 2>/dev/null || true
    systemctl start pryv-enclave.service 2>/dev/null || true
    if [[ -x "${PREVIOUS_CURRENT}/.mcp-venv/bin/python" ]]; then
      systemctl start pryv-mcp.service 2>/dev/null || true
    else
      systemctl reset-failed pryv-mcp.service 2>/dev/null || true
    fi
    systemctl start pryv-mpp-gateway.service 2>/dev/null || true
  fi
  exit "$exit_code"
}
trap cleanup EXIT

mkdir -p "$REMOTE_RELEASES_DIR" /etc/pryv /run/pryv

choose_artifacts_storage_root() {
  if [[ -n "$ARTIFACTS_STORAGE_ROOT" ]]; then
    return
  fi

  local root_size_kib
  root_size_kib="$(df -Pk / | awk 'NR==2 {print $2}')"
  if [[ -n "$root_size_kib" && "$root_size_kib" -lt $((16 * 1024 * 1024)) ]]; then
    ARTIFACTS_STORAGE_ROOT="/tmp/pryv-artifacts"
  else
    ARTIFACTS_STORAGE_ROOT="${REMOTE_BASE_DIR}/artifacts"
  fi
}

choose_tmp_build_root() {
  if [[ -n "$TMP_BUILD_ROOT" ]]; then
    return
  fi

  local tmp_avail_kib root_avail_kib
  tmp_avail_kib="$(df -Pk /tmp | awk 'NR==2 {print $4}')"
  root_avail_kib="$(df -Pk / | awk 'NR==2 {print $4}')"

  if [[ -n "$root_avail_kib" && -n "$tmp_avail_kib" && "$root_avail_kib" -gt "$tmp_avail_kib" ]]; then
    TMP_BUILD_ROOT="${REMOTE_BASE_DIR}/build-work/${REMOTE_RELEASE_NAME}"
  else
    TMP_BUILD_ROOT="/tmp/pryv-nitro-build-${REMOTE_RELEASE_NAME}"
  fi
}

write_nitro_env_file() {
  local vsock_proxy_bin
  vsock_proxy_bin="$(command -v vsock-proxy 2>/dev/null || true)"
  cat > "$NITRO_ENV_FILE" <<EOF
AWS_REGION="${AWS_REGION}"
DOMAIN_NAME="${DOMAIN_NAME}"
SANDBOX_DOMAIN_NAMES="${SANDBOX_DOMAIN_NAMES:-}"
ENCLAVE_NAME="${ENCLAVE_NAME}"
ENCLAVE_CID="${ENCLAVE_CID}"
ENCLAVE_CPU_COUNT="${ENCLAVE_CPU_COUNT}"
ENCLAVE_MEMORY_MIB="${ENCLAVE_MEMORY_MIB}"
ALLOCATOR_CPU_COUNT="${ENCLAVE_CPU_COUNT}"
ALLOCATOR_MEMORY_MIB="${ENCLAVE_MEMORY_MIB}"
APP_PORT="${APP_PORT}"
APP_VSOCK_PORT="${APP_PORT}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT}"
MPP_GATEWAY_PORT="${MPP_GATEWAY_PORT:-3001}"
PARENT_EGRESS_PROXY_PORT="${PARENT_EGRESS_PROXY_PORT}"
PARENT_EGRESS_VSOCK_PORT="${PARENT_EGRESS_PROXY_PORT}"
PARENT_CREDENTIALS_VSOCK_PORT="${PARENT_CREDENTIALS_VSOCK_PORT}"
KMS_PROXY_PORT="${KMS_PROXY_PORT}"
PARENT_VSOCK_CID="3"
PRYV_DEPLOY_USER="${PRYV_DEPLOY_USER}"
DOCKER_IMAGE_NAME="${DOCKER_IMAGE_NAME}"
EIF_OUTPUT_NAME="${EIF_OUTPUT_NAME}"
EIF_PATH="${EIF_PATH}"
RUN_ENCLAVE_CONFIG_PATH="${RUN_ENCLAVE_CONFIG_PATH}"
ENCLAVE_ID_FILE="${ENCLAVE_ID_FILE}"
PRYV_NITRO_ENV_FILE="${NITRO_ENV_FILE}"
VSOCK_PROXY_BIN="${vsock_proxy_bin}"
EOF
}

sync_nitro_env_resources() {
  local cpu_count="$1"
  local memory_mib="$2"
  python3 - "$NITRO_ENV_FILE" "$cpu_count" "$memory_mib" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
cpu_count = sys.argv[2]
memory_mib = sys.argv[3]
replacements = {
    "ENCLAVE_CPU_COUNT": cpu_count,
    "ALLOCATOR_CPU_COUNT": cpu_count,
    "ENCLAVE_MEMORY_MIB": memory_mib,
    "ALLOCATOR_MEMORY_MIB": memory_mib,
}
lines = []
seen = set()
if path.exists():
    for line in path.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0] if "=" in line else None
        if key in replacements:
            lines.append(f'{key}="{replacements[key]}"')
            seen.add(key)
        else:
            lines.append(line)
for key, value in replacements.items():
    if key not in seen:
        lines.append(f'{key}="{value}"')
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
}

restore_previous_runtime_resources() {
  local previous_run_config previous_cpu_count previous_memory_mib
  if [[ -z "$PREVIOUS_CURRENT" ]]; then
    return 0
  fi

  previous_run_config="${PREVIOUS_CURRENT}/deployment/nitro/rendered/run-enclave.json"
  if [[ ! -f "$previous_run_config" ]]; then
    return 0
  fi

  read -r previous_cpu_count previous_memory_mib < <(
    python3 - "$previous_run_config" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
config = json.loads(path.read_text(encoding="utf-8"))
print(f"{config['cpu_count']} {config['memory_mib']}")
PY
  )

  if [[ -z "$previous_cpu_count" || -z "$previous_memory_mib" ]]; then
    return 0
  fi

  sync_nitro_env_resources "$previous_cpu_count" "$previous_memory_mib"
  PRYV_SKIP_PACKAGE_INSTALL=1 bash "${PREVIOUS_CURRENT}/scripts/nitro/bootstrap_parent.sh" --configure-only "$NITRO_ENV_FILE"
}

write_mpp_gateway_env_file() {
  cat > "$MPP_GATEWAY_ENV_FILE" <<EOF
MPP_GATEWAY_PORT="${MPP_GATEWAY_PORT:-3001}"
MPP_REALM="${MPP_REALM:-${DOMAIN_NAME}}"
MPP_SECRET_KEY="${MPP_SECRET_KEY:-}"
MPP_INTERNAL_SHARED_SECRET="${MPP_INTERNAL_SHARED_SECRET:-}"
MPP_SQLITE_PATH="${MPP_SQLITE_PATH:-/var/lib/pryv/mpp/mpp.db}"
MPP_TEMPO_RECIPIENT="${MPP_TEMPO_RECIPIENT:-}"
MPP_TEMPO_CURRENCY="${MPP_TEMPO_CURRENCY:-}"
MPP_TEMPO_RPC_URL="${MPP_TEMPO_RPC_URL:-}"
MPP_TEMPO_SETTLER_PRIVATE_KEY="${MPP_TEMPO_SETTLER_PRIVATE_KEY:-}"
MPP_STRIPE_NETWORK_ID="${MPP_STRIPE_NETWORK_ID:-}"
MPP_DEFAULT_RPM="${MPP_DEFAULT_RPM:-60}"
MPP_DEFAULT_TPM="${MPP_DEFAULT_TPM:-100000}"
STRIPE_SECRET_KEY="${STRIPE_SECRET_KEY:-}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT}"
EOF
  chmod 0600 "$MPP_GATEWAY_ENV_FILE"
}

write_mcp_env_file() {
  cat > "$MCP_ENV_FILE" <<EOF
MCP_HOST="127.0.0.1"
MCP_PORT="${MCP_PORT:-3002}"
MCP_DOMAIN_NAME="${MCP_DOMAIN_NAME:-}"
MCP_PUBLIC_BASE_URL="${MCP_PUBLIC_BASE_URL:-}"
MCP_ISSUER_URL="${MCP_ISSUER_URL:-}"
MCP_RESOURCE_SERVER_URL="${MCP_RESOURCE_SERVER_URL:-}"
MCP_WEB_APP_BASE_URL="${MCP_WEB_APP_BASE_URL:-}"
MCP_SQLITE_PATH="${MCP_SQLITE_PATH:-/var/lib/pryv/mcp/oauth.db}"
MCP_INTERNAL_SHARED_SECRET="${MCP_INTERNAL_SHARED_SECRET:-}"
PRYV_AUTH_SHARED_SECRET="${PRYV_AUTH_SHARED_SECRET:-}"
MCP_JWT_PRIVATE_KEY_PATH="${MCP_JWT_PRIVATE_KEY_PATH:-/var/lib/pryv/mcp/es256-private-key.pem}"
MCP_COOKIE_SECRET="${MCP_COOKIE_SECRET:-}"
MCP_ENABLE_WALLET_LOGIN_FALLBACK="${MCP_ENABLE_WALLET_LOGIN_FALLBACK:-}"
MCP_SERVICE_DOCUMENTATION_URL="${MCP_SERVICE_DOCUMENTATION_URL:-}"
MCP_SUBSCRIPTION_URL="${MCP_SUBSCRIPTION_URL:-}"
PARENT_PROXY_PORT="${PARENT_PROXY_PORT}"
EOF
  chmod 0600 "$MCP_ENV_FILE"
}

install_local_dotenv_env_file() {
  if [[ -f "$LOCAL_DOTENV_REMOTE_PATH" ]]; then
    install -m 0600 "$LOCAL_DOTENV_REMOTE_PATH" "$LOCAL_DOTENV_ENV_FILE"
  else
    rm -f "$LOCAL_DOTENV_ENV_FILE"
  fi
}

fetch_instance_profile_credentials_json() {
  local token role_name payload
  token="$(fetch_imds_token)"
  role_name="$(
    curl -fsS "http://169.254.169.254/latest/meta-data/iam/security-credentials/" \
      -H "X-aws-ec2-metadata-token: ${token}"
  )"
  [[ -n "$role_name" ]] || return 1

  payload="$(
    curl -fsS "http://169.254.169.254/latest/meta-data/iam/security-credentials/${role_name}" \
      -H "X-aws-ec2-metadata-token: ${token}"
  )"
  printf '%s' "$payload" | jq --arg role_name "$role_name" '. + {RoleName: $role_name}'
}

write_enclave_runtime_config() {
  jq -n \
    --arg aws_region "$AWS_REGION" \
    --arg domain_name "$DOMAIN_NAME" \
    --arg app_port "$APP_PORT" \
    --arg app_vsock_port "$APP_PORT" \
    --arg parent_egress_proxy_port "$PARENT_EGRESS_PROXY_PORT" \
    --arg parent_credentials_vsock_port "$PARENT_CREDENTIALS_VSOCK_PORT" \
    --arg kms_proxy_port "$KMS_PROXY_PORT" \
    --arg parent_vsock_cid "3" \
    '{
      env: {
        AWS_REGION: $aws_region,
        DOMAIN_NAME: $domain_name,
        APP_PORT: $app_port,
        APP_VSOCK_PORT: $app_vsock_port,
        PARENT_EGRESS_PROXY_PORT: $parent_egress_proxy_port,
        PARENT_CREDENTIALS_VSOCK_PORT: $parent_credentials_vsock_port,
        KMS_PROXY_PORT: $kms_proxy_port,
        PARENT_VSOCK_CID: $parent_vsock_cid
      }
    }' > "${RELEASE_DIR}/deployment/nitro/release/enclave-runtime.json"
}

fetch_imds_token() {
  curl -fsS -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 21600"
}

ensure_instance_profile() {
  local token role_name
  token="$(fetch_imds_token)"
  role_name="$(
    curl -fsS "http://169.254.169.254/latest/meta-data/iam/security-credentials/" \
      -H "X-aws-ec2-metadata-token: ${token}" 2>/dev/null || true
  )"
  if [[ -z "$role_name" ]]; then
    echo "This EC2 instance does not have an IAM instance profile. Attach a role that allows kms:Decrypt and kms:DescribeKey on ${ENCLAVE_CONFIG_KMS_KEY_ARN}." >&2
    exit 1
  fi
}

ensure_nitro_ready() {
  if [[ ! -e /dev/nitro_enclaves ]]; then
    echo "Nitro Enclaves is not enabled on this EC2 instance. Enable the enclave option on the instance and reboot before deploying." >&2
    exit 1
  fi
}

write_nitro_env_file
write_mpp_gateway_env_file
write_mcp_env_file
install_local_dotenv_env_file
bash "${SRC_DIR}/scripts/nitro/bootstrap_parent.sh" "$NITRO_ENV_FILE"
write_nitro_env_file
write_mpp_gateway_env_file
write_mcp_env_file
install_local_dotenv_env_file
ensure_instance_profile
ensure_nitro_ready
choose_artifacts_storage_root
choose_tmp_build_root
ARTIFACTS_DIR="${ARTIFACTS_STORAGE_ROOT}/${REMOTE_RELEASE_NAME}"

rm -rf "$RELEASE_DIR"
mkdir -p "$RELEASE_DIR"
cp -R "$SRC_DIR"/. "$RELEASE_DIR"/
chmod +x "$RELEASE_DIR"/scripts/nitro/*.sh "$RELEASE_DIR"/scripts/nitro/*.py
mkdir -p "$ARTIFACTS_DIR" "$RENDERED_DIR" "${RELEASE_DIR}/deployment/nitro/release"
ln -sfn "$ARTIFACTS_DIR" "${RELEASE_DIR}/artifacts"
cp "$SECRET_BLOB_PATH" "${RELEASE_DIR}/deployment/nitro/release/enclave-secrets.bin"
write_enclave_runtime_config
if [[ -f "$KMSTOOL_REMOTE_PATH" ]]; then
  install -m 0755 "$KMSTOOL_REMOTE_PATH" "${RELEASE_DIR}/deployment/nitro/release/kmstool_enclave_cli"
fi

if [[ -f "$SIGNING_KEY_REMOTE_PATH" ]]; then
  install -m 0600 "$SIGNING_KEY_REMOTE_PATH" "${RELEASE_DIR}/.signing-key.pem"
  SIGNING_KEY_BUILD_PATH="${RELEASE_DIR}/.signing-key.pem"
elif [[ -n "${SIGNING_PRIVATE_KEY_PATH:-}" && -f "${SIGNING_PRIVATE_KEY_PATH}" ]]; then
  install -m 0600 "${SIGNING_PRIVATE_KEY_PATH}" "${RELEASE_DIR}/.signing-key.pem"
  SIGNING_KEY_BUILD_PATH="${RELEASE_DIR}/.signing-key.pem"
else
  echo "A signing private key is required for this implementation." >&2
  exit 1
fi

install -m 0644 "$SIGNING_CERT_REMOTE_PATH" "${RELEASE_DIR}/.signing-cert.pem"
SIGNING_CERT_BUILD_PATH="${RELEASE_DIR}/.signing-cert.pem"

render_run_enclave_config() {
  sed \
    -e "s|__ENCLAVE_NAME__|${ENCLAVE_NAME}|g" \
    -e "s|__EIF_PATH__|${EIF_PATH}|g" \
    -e "s|__ENCLAVE_CPU_COUNT__|${ENCLAVE_CPU_COUNT}|g" \
    -e "s|__ENCLAVE_MEMORY_MIB__|${ENCLAVE_MEMORY_MIB}|g" \
    -e "s|__ENCLAVE_CID__|${ENCLAVE_CID}|g" \
    "${RELEASE_DIR}/deployment/nitro/run-enclave.json.tmpl" > \
    "${RENDERED_DIR}/run-enclave.json"
}

install_units() {
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-enclave.service" \
    /etc/systemd/system/pryv-enclave.service
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-egress-proxy.service" \
    /etc/systemd/system/pryv-egress-proxy.service
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-parent-bridge.service" \
    /etc/systemd/system/pryv-parent-bridge.service
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-kms-proxy.service" \
    /etc/systemd/system/pryv-kms-proxy.service
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-mpp-gateway.service" \
    /etc/systemd/system/pryv-mpp-gateway.service
  install -m 0644 \
    "${RELEASE_DIR}/deployment/nitro/systemd/pryv-mcp.service" \
    /etc/systemd/system/pryv-mcp.service
  systemctl disable --now pryv-runtime-log-bridge.service 2>/dev/null || true
  rm -f /etc/systemd/system/pryv-runtime-log-bridge.service
  systemctl daemon-reload
  systemctl enable \
    pryv-enclave.service \
    pryv-egress-proxy.service \
    pryv-parent-bridge.service \
    pryv-kms-proxy.service \
    pryv-mcp.service \
    pryv-mpp-gateway.service
}

verify_eif() {
  local eif_description_path cert_pcr_path measured_pcr8 cert_pcr8
  eif_description_path="${ARTIFACTS_DIR}/describe-eif.json"
  cert_pcr_path="${ARTIFACTS_DIR}/cert-pcrs.json"

  nitro-cli describe-eif --eif-path "${ARTIFACTS_DIR}/${EIF_OUTPUT_NAME}" > "$eif_description_path"
  nitro-cli pcr --signing-certificate "$SIGNING_CERT_BUILD_PATH" > "$cert_pcr_path"

  measured_pcr8="$(jq -r '.. | .PCR8? // empty' "$eif_description_path" | head -n1)"
  cert_pcr8="$(jq -r '.. | .PCR8? // empty' "$cert_pcr_path" | head -n1)"
  if [[ -z "$measured_pcr8" || -z "$cert_pcr8" ]]; then
    echo "Unable to extract PCR8 from EIF verification output." >&2
    exit 1
  fi
  if [[ "$measured_pcr8" != "$cert_pcr8" ]]; then
    echo "EIF signing certificate PCR8 does not match the measured EIF PCR8." >&2
    exit 1
  fi

  jq -n \
    --arg release "$REMOTE_RELEASE_NAME" \
    --arg eif_path "${ARTIFACTS_DIR}/${EIF_OUTPUT_NAME}" \
    --arg pcr8 "$measured_pcr8" \
    --arg aws_region "$AWS_REGION" \
    --arg domain "$DOMAIN_NAME" \
    '{
      release: $release,
      eifPath: $eif_path,
      pcr8: $pcr8,
      awsRegion: $aws_region,
      domainName: $domain
    }' > "${ARTIFACTS_DIR}/release-manifest.json"
}

build_release() {
  local tmp_eif_path final_eif_path nitro_cli_home
  cd "$RELEASE_DIR"
  docker image rm "${DOCKER_IMAGE_NAME}:${REMOTE_RELEASE_NAME}" >/dev/null 2>&1 || true
  docker builder prune -af >/dev/null 2>&1 || true
  docker build --pull -t "${DOCKER_IMAGE_NAME}:${REMOTE_RELEASE_NAME}" .

  nitro_cli_home="${TMP_BUILD_ROOT}/home"
  final_eif_path="${ARTIFACTS_DIR}/${EIF_OUTPUT_NAME}"
  tmp_eif_path="${ARTIFACTS_DIR}/${EIF_OUTPUT_NAME}.tmp"
  rm -rf "$TMP_BUILD_ROOT"
  rm -f "$tmp_eif_path" "$final_eif_path"
  mkdir -p "$nitro_cli_home"

  HOME="$nitro_cli_home" nitro-cli build-enclave \
    --docker-uri "${DOCKER_IMAGE_NAME}:${REMOTE_RELEASE_NAME}" \
    --output-file "$tmp_eif_path" \
    --private-key "$SIGNING_KEY_BUILD_PATH" \
    --signing-certificate "$SIGNING_CERT_BUILD_PATH"

  local eif_size_mib minimum_memory
  docker image rm "${DOCKER_IMAGE_NAME}:${REMOTE_RELEASE_NAME}" >/dev/null 2>&1 || true
  docker builder prune -af >/dev/null 2>&1 || true

  eif_size_mib="$(( ( $(stat -c%s "$tmp_eif_path") + 1048575 ) / 1048576 ))"
  minimum_memory="$(( eif_size_mib * 4 ))"
  if (( ENCLAVE_MEMORY_MIB < minimum_memory )); then
    ENCLAVE_MEMORY_MIB="$minimum_memory"
    write_nitro_env_file
    PRYV_SKIP_PACKAGE_INSTALL=1 bash "${RELEASE_DIR}/scripts/nitro/bootstrap_parent.sh" --configure-only "$NITRO_ENV_FILE"
  fi

  mv "$tmp_eif_path" "$final_eif_path"
  render_run_enclave_config
  verify_eif
  shred -u "$SIGNING_KEY_BUILD_PATH" 2>/dev/null || rm -f "$SIGNING_KEY_BUILD_PATH"
  rm -f "$SIGNING_CERT_BUILD_PATH"
}

install_mpp_gateway_dependencies() {
  if [[ ! -f "${RELEASE_DIR}/mpp-gateway/package.json" ]]; then
    return
  fi
  cd "${RELEASE_DIR}/mpp-gateway"
  npm install --omit=dev
}

install_parent_python_dependencies() {
  local requirements_file="${RELEASE_DIR}/requirements-mcp.txt"
  if [[ ! -f "$requirements_file" ]]; then
    requirements_file="${RELEASE_DIR}/requirements.txt"
  fi
  if [[ ! -f "$requirements_file" ]]; then
    return
  fi
  local mcp_python=""
  local candidate
  for candidate in python3.12 python3.11 python3.10 python3; do
    if ! command -v "$candidate" >/dev/null 2>&1; then
      continue
    fi
    if "$candidate" - <<'PY' >/dev/null 2>&1
import sys
raise SystemExit(0 if sys.version_info >= (3, 11) else 1)
PY
    then
      mcp_python="$candidate"
      break
    fi
  done

  if [[ -z "$mcp_python" ]]; then
    echo "A Python 3.11+ interpreter is required for the MCP sidecar." >&2
    exit 1
  fi

  rm -rf "$MCP_VENV_DIR"
  "$mcp_python" -m venv "$MCP_VENV_DIR"
  "$MCP_VENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel
  "$MCP_VENV_DIR/bin/python" -m pip install --no-cache-dir -r "$requirements_file"
}

configure_caddy_if_needed() {
  local caddyfile managed_dir managed_snippet_path snippet_rendered public_domain_names sandbox_domain_names
  if ! command -v caddy >/dev/null 2>&1; then
    echo "Caddy is not installed; skipping Caddy integration."
    return
  fi
  caddyfile="/etc/caddy/Caddyfile"
  managed_dir="/etc/caddy/conf.d"
  managed_snippet_path="${managed_dir}/pryv-nitro-proxy.caddy"
  mkdir -p "$managed_dir"

  if [[ ! -f "$caddyfile" ]]; then
    return
  fi

  public_domain_names="$DOMAIN_NAME"
  if [[ -n "${SANDBOX_DOMAIN_NAMES:-}" ]]; then
    sandbox_domain_names="$(printf '%s' "$SANDBOX_DOMAIN_NAMES" | sed 's/, */, /g')"
    public_domain_names="${DOMAIN_NAME}, ${sandbox_domain_names}"
  fi

  caddyfile_has_public_domains() {
    local raw_host host
    local -a raw_hosts
    IFS=',' read -ra raw_hosts <<< "$public_domain_names"
    for raw_host in "${raw_hosts[@]}"; do
      host="$(printf '%s' "$raw_host" | xargs)"
      if [[ -n "$host" ]]; then
        if ! grep -Fq "$host" "$caddyfile"; then
          return 1
        fi
      fi
    done
    return 0
  }

  snippet_rendered="$(sed \
    -e "s|__PUBLIC_DOMAIN_NAMES__|${public_domain_names}|g" \
    -e "s|__DOMAIN_NAME__|${DOMAIN_NAME}|g" \
    -e "s|__MCP_DOMAIN_NAME__|${MCP_DOMAIN_NAME}|g" \
    -e "s|__PARENT_PROXY_PORT__|${PARENT_PROXY_PORT}|g" \
    -e "s|__MPP_GATEWAY_PORT__|${MPP_GATEWAY_PORT:-3001}|g" \
    -e "s|__MCP_PORT__|${MCP_PORT:-3002}|g" \
    "${RELEASE_DIR}/deployment/nitro/caddy/pryv-nitro-proxy.caddy.tmpl")"

  if grep -Fq "$DOMAIN_NAME" "$caddyfile"; then
    if caddyfile_has_public_domains && grep -Fq "127.0.0.1:${PARENT_PROXY_PORT}" "$caddyfile" && grep -Fq "127.0.0.1:${MPP_GATEWAY_PORT:-3001}" "$caddyfile" && grep -Fq "${MCP_DOMAIN_NAME}" "$caddyfile" && grep -Fq "127.0.0.1:${MCP_PORT:-3002}" "$caddyfile"; then
      return
    fi
    if grep -Fq "reverse_proxy 127.0.0.1:${PARENT_PROXY_PORT}" "$caddyfile" && ! grep -Fq "import /etc/caddy/conf.d/*.caddy" "$caddyfile"; then
      cp "$caddyfile" "${caddyfile}.pre-nitro-mpp.bak"
      printf '%s\n' "$snippet_rendered" > "$caddyfile"
      CADDY_RELOAD_NEEDED=1
      return
    fi
    echo "Existing Caddyfile already manages ${DOMAIN_NAME}; leaving it unchanged."
    return
  fi

  if [[ ! -f "$managed_snippet_path" ]] || [[ "$(cat "$managed_snippet_path")" != "$snippet_rendered" ]]; then
    printf '%s\n' "$snippet_rendered" > "$managed_snippet_path"
    CADDY_RELOAD_NEEDED=1
  fi

  if ! grep -Fq "import /etc/caddy/conf.d/*.caddy" "$caddyfile"; then
    printf '\nimport /etc/caddy/conf.d/*.caddy\n' >> "$caddyfile"
    CADDY_RELOAD_NEEDED=1
  fi
}

ensure_caddy_running() {
  if ! command -v caddy >/dev/null 2>&1; then
    return
  fi

  if [[ "$CADDY_RELOAD_NEEDED" -eq 1 ]]; then
    systemctl reload caddy.service 2>/dev/null || systemctl restart caddy.service
    return
  fi

  if ! systemctl is-active --quiet caddy.service; then
    systemctl start caddy.service
  fi
}

wait_for_local_health() {
  local attempt status
  for attempt in $(seq 1 30); do
    status="$(curl -sS -o /tmp/pryv-health.json -w '%{http_code}' "http://127.0.0.1:${PARENT_PROXY_PORT}/health/presidio" || true)"
    if [[ "$status" == "200" ]]; then
      break
    fi
    sleep 2
  done
  if [[ "$status" != "200" ]]; then
    echo "Local parent-side health check failed after deployment." >&2
    exit 1
  fi

  for attempt in $(seq 1 20); do
    status="$(curl -sS -o /tmp/pryv-mpp-health.json -w '%{http_code}' "http://127.0.0.1:${MPP_GATEWAY_PORT:-3001}/health" || true)"
    if [[ "$status" == "200" ]]; then
      break
    fi
    sleep 1
  done
  if [[ "$status" != "200" ]]; then
    echo "Local MPP gateway health check failed after deployment." >&2
    exit 1
  fi

  for attempt in $(seq 1 20); do
    status="$(curl -sS -o /tmp/pryv-mcp-health.json -w '%{http_code}' "http://127.0.0.1:${MCP_PORT:-3002}/health" || true)"
    if [[ "$status" == "200" ]]; then
      return
    fi
    sleep 1
  done
  echo "Local MCP sidecar health check failed after deployment." >&2
  exit 1
}

install_units
build_release
install_parent_python_dependencies
install_mpp_gateway_dependencies

ln -sfn "$RELEASE_DIR" "$CURRENT_LINK"
ROLLED_FORWARD=1

systemctl stop pryv-enclave.service 2>/dev/null || true
systemctl stop pryv-mcp.service 2>/dev/null || true
systemctl stop pryv-mpp-gateway.service 2>/dev/null || true
systemctl stop pryv-parent-bridge.service 2>/dev/null || true
systemctl stop pryv-egress-proxy.service 2>/dev/null || true
systemctl disable --now pryv-runtime-log-bridge.service 2>/dev/null || true
systemctl restart nitro-enclaves-allocator.service
systemctl restart pryv-kms-proxy.service
systemctl restart pryv-egress-proxy.service
systemctl restart pryv-parent-bridge.service
systemctl restart pryv-mcp.service
systemctl restart pryv-mpp-gateway.service
systemctl start pryv-enclave.service

wait_for_local_health
configure_caddy_if_needed
ensure_caddy_running

rm -f "$SIGNING_CERT_REMOTE_PATH"
