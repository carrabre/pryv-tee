#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
  cat <<'EOF'
Usage: bootstrap_parent.sh [--configure-only] [env-file]
EOF
}

CONFIGURE_ONLY=0
ENV_FILE="/etc/pryv/nitro.env"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --configure-only)
      CONFIGURE_ONLY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      ENV_FILE="$1"
      shift
      ;;
  esac
done

if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "bootstrap_parent.sh must run as root." >&2
    exit 1
  fi
}

detect_distro() {
  if [[ ! -f /etc/os-release ]]; then
    echo "Unsupported Linux distribution: /etc/os-release is missing." >&2
    exit 1
  fi
  # shellcheck disable=SC1091
  source /etc/os-release

  if [[ "${ID:-}" == "amzn" && "${VERSION_ID:-}" == "2023" ]]; then
    DISTRO_FAMILY="amzn2023"
    return
  fi
  if [[ "${ID:-}" == "ubuntu" && ( "${VERSION_ID:-}" == "22.04" || "${VERSION_ID:-}" == "24.04" ) ]]; then
    DISTRO_FAMILY="ubuntu"
    return
  fi

  echo "Unsupported Linux distribution: ${PRETTY_NAME:-unknown}" >&2
  exit 1
}

install_packages() {
  if [[ "$CONFIGURE_ONLY" -eq 1 ]]; then
    return
  fi

  case "$DISTRO_FAMILY" in
    amzn2023)
      dnf install -y \
        gcc-c++ \
        make \
        nodejs \
        npm \
        docker \
        jq \
        python3 \
        python3-pip \
        python3.11 \
        python3.11-pip \
        socat \
        aws-nitro-enclaves-cli \
        aws-nitro-enclaves-cli-devel
      ;;
    ubuntu)
      apt-get update
      DEBIAN_FRONTEND=noninteractive apt-get install -y \
        awscli \
        build-essential \
        ca-certificates \
        curl \
        docker.io \
        jq \
        nodejs \
        npm \
        python3 \
        python3-pip \
        socat \
        tar \
        aws-nitro-enclaves-cli \
        aws-nitro-enclaves-cli-devel
      ;;
  esac
}

choose_docker_data_root() {
  if [[ -n "${DOCKER_DATA_ROOT:-}" ]]; then
    EFFECTIVE_DOCKER_DATA_ROOT="$DOCKER_DATA_ROOT"
    return
  fi

  local configured_root tmp_fs_type root_free_kib tmp_free_kib
  configured_root="$(
    python3 - <<'PY' 2>/dev/null
import json
from pathlib import Path
path = Path("/etc/docker/daemon.json")
if not path.exists():
    raise SystemExit(0)
try:
    data = json.loads(path.read_text())
except Exception:
    raise SystemExit(0)
value = data.get("data-root")
if isinstance(value, str):
    print(value)
PY
  )"
  tmp_fs_type="$(df -PT /tmp | awk 'NR==2 {print $2}')"
  root_free_kib="$(df -Pk / | awk 'NR==2 {print $4}')"
  tmp_free_kib="$(df -Pk /tmp | awk 'NR==2 {print $4}')"

  if [[ -n "$configured_root" && "$configured_root" != "/var/lib/docker" && ! ( "$configured_root" == /tmp/* && "$tmp_fs_type" == "tmpfs" ) ]]; then
    EFFECTIVE_DOCKER_DATA_ROOT="$configured_root"
    return
  fi

  if [[ "$tmp_fs_type" == "tmpfs" && -n "$root_free_kib" && -n "$tmp_free_kib" ]]; then
    if (( root_free_kib < 2 * 1024 * 1024 )) && (( tmp_free_kib > 6 * 1024 * 1024 )); then
      EFFECTIVE_DOCKER_DATA_ROOT="/tmp/pryv-docker-data"
      return
    fi
  fi

  EFFECTIVE_DOCKER_DATA_ROOT="/var/lib/docker"
}

configure_docker() {
  local daemon_json="/etc/docker/daemon.json"
  local docker_restart_needed=0
  local existing_data_root=""

  choose_docker_data_root
  mkdir -p /etc/docker "$EFFECTIVE_DOCKER_DATA_ROOT"

  if [[ -f "$daemon_json" ]]; then
    existing_data_root="$(
      python3 - <<'PY' 2>/dev/null
import json
from pathlib import Path
path = Path("/etc/docker/daemon.json")
try:
    data = json.loads(path.read_text())
except Exception:
    raise SystemExit(0)
value = data.get("data-root")
if isinstance(value, str):
    print(value)
PY
    )"
  fi

  DOCKER_DAEMON_JSON_PATH="$daemon_json" DOCKER_DATA_ROOT_VALUE="$EFFECTIVE_DOCKER_DATA_ROOT" python3 - <<'PY'
import json
import os
from pathlib import Path

path = Path(os.environ["DOCKER_DAEMON_JSON_PATH"])
desired = os.environ["DOCKER_DATA_ROOT_VALUE"]
data = {}
if path.exists():
    try:
        data = json.loads(path.read_text())
    except Exception:
        data = {}
if data.get("data-root") != desired:
    data["data-root"] = desired
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
PY

  if [[ "${existing_data_root:-}" != "$EFFECTIVE_DOCKER_DATA_ROOT" ]]; then
    docker_restart_needed=1
  fi

  systemctl enable docker.service >/dev/null 2>&1 || true
  if [[ "$docker_restart_needed" -eq 1 ]] && systemctl is-active --quiet docker.service; then
    systemctl restart docker.service
  else
    systemctl start docker.service
  fi

  if [[ -n "${existing_data_root:-}" && "$existing_data_root" != "$EFFECTIVE_DOCKER_DATA_ROOT" && "$existing_data_root" == /tmp/pryv-docker-data* ]]; then
    rm -rf "$existing_data_root"
  fi
  if [[ "$EFFECTIVE_DOCKER_DATA_ROOT" != "/var/lib/docker" ]]; then
    rm -rf /var/lib/docker
  fi
}

write_allocator_config() {
  mkdir -p /etc/nitro_enclaves
  cat > /etc/nitro_enclaves/allocator.yaml <<EOF
---
# Enclave configuration file.
#
# How much memory to allocate for enclaves (in MiB).
memory_mib: ${ALLOCATOR_MEMORY_MIB:-${ENCLAVE_MEMORY_MIB:-2048}}
#
# How many CPUs to reserve for enclaves.
cpu_count: ${ALLOCATOR_CPU_COUNT:-${ENCLAVE_CPU_COUNT:-4}}
EOF
  systemctl enable nitro-enclaves-allocator.service >/dev/null 2>&1 || true
  if [[ -e /dev/nitro_enclaves ]]; then
    if systemctl is-active --quiet pryv-enclave.service; then
      echo "Allocator config updated; nitro-enclaves-allocator restart deferred until the running enclave is stopped." >&2
    else
      systemctl restart nitro-enclaves-allocator.service
    fi
  else
    echo "Nitro Enclaves device is not present yet; allocator config has been written and will apply after enclaves are enabled." >&2
  fi
}

ensure_group_membership() {
  local user_name="${SUDO_USER:-${PRYV_DEPLOY_USER:-${SSH_USER:-}}}"
  if [[ -n "$user_name" ]] && id "$user_name" >/dev/null 2>&1; then
    usermod -aG docker "$user_name" || true
    usermod -aG ne "$user_name" || true
  fi
}

ensure_pryv_runtime_dirs() {
  if ! id pryv >/dev/null 2>&1; then
    useradd --system --home /opt/pryv --shell /usr/sbin/nologin pryv || true
  fi
  mkdir -p /var/lib/pryv/mpp /var/lib/pryv/mcp /etc/pryv
  chown -R pryv:pryv /var/lib/pryv
}

require_binaries() {
  local binaries=(docker jq nitro-cli node npm socat python3 pip3)
  for binary in "${binaries[@]}"; do
    if ! command -v "$binary" >/dev/null 2>&1; then
      echo "Required binary is missing after bootstrap: ${binary}" >&2
      exit 1
    fi
  done
  if ! command -v vsock-proxy >/dev/null 2>&1; then
    echo "Required binary is missing after bootstrap: vsock-proxy" >&2
    exit 1
  fi
}

require_root
detect_distro
install_packages
configure_docker
write_allocator_config
ensure_group_membership
ensure_pryv_runtime_dirs
require_binaries
