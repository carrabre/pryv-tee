#!/usr/bin/env bash
set -Eeuo pipefail
umask 027

usage() {
  cat <<'EOF'
Usage: bootstrap_parent.sh [--configure-only] [env-file]
EOF
}

CONFIGURE_ONLY=0
ENV_FILE="/etc/pryv-tee/nitro.env"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --configure-only) CONFIGURE_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) ENV_FILE="$1"; shift ;;
  esac
done

if [[ -f "$ENV_FILE" ]]; then
  # Generated locally from a fixed non-secret allowlist.
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

[[ "${EUID}" -eq 0 ]] || { echo "bootstrap_parent.sh must run as root." >&2; exit 1; }

detect_distro() {
  [[ -f /etc/os-release ]] || { echo "Unsupported Linux distribution." >&2; exit 1; }
  # shellcheck disable=SC1091
  source /etc/os-release
  if [[ "${ID:-}" == "amzn" && "${VERSION_ID:-}" == "2023" ]]; then
    DISTRO_FAMILY="amzn2023"
  elif [[ "${ID:-}" == "ubuntu" && ( "${VERSION_ID:-}" == "22.04" || "${VERSION_ID:-}" == "24.04" ) ]]; then
    DISTRO_FAMILY="ubuntu"
  else
    echo "Unsupported Linux distribution: ${PRETTY_NAME:-unknown}" >&2
    exit 1
  fi
}

install_packages() {
  [[ "$CONFIGURE_ONLY" -eq 0 ]] || return
  case "$DISTRO_FAMILY" in
    amzn2023)
      dnf install -y \
        aws-nitro-enclaves-cli \
        aws-nitro-enclaves-cli-devel \
        curl \
        haproxy \
        jq \
        openssl \
        python3 \
        socat
      ;;
    ubuntu)
      apt-get update
      DEBIAN_FRONTEND=noninteractive apt-get install -y \
        aws-nitro-enclaves-cli \
        aws-nitro-enclaves-cli-devel \
        ca-certificates \
        curl \
        haproxy \
        jq \
        openssl \
        python3 \
        socat
      ;;
  esac
}

write_allocator_config() {
  install -d -m 0755 /etc/nitro_enclaves
  cat > /etc/nitro_enclaves/allocator.yaml <<EOF
---
memory_mib: ${ALLOCATOR_MEMORY_MIB:-${ENCLAVE_MEMORY_MIB:-2048}}
cpu_count: ${ALLOCATOR_CPU_COUNT:-${ENCLAVE_CPU_COUNT:-4}}
EOF
  chmod 0644 /etc/nitro_enclaves/allocator.yaml
  systemctl enable nitro-enclaves-allocator.service >/dev/null 2>&1 || true
  if [[ -e /dev/nitro_enclaves ]] && ! systemctl is-active --quiet pryv-enclave.service; then
    systemctl restart nitro-enclaves-allocator.service
  fi
}

ensure_runtime_dirs() {
  install -d -m 0755 /opt/pryv-tee /opt/pryv-tee/releases /opt/pryv-tee/artifacts /run/pryv-tee
  install -d -m 0700 /etc/pryv-tee
}

ensure_group_membership() {
  local user_name="${SUDO_USER:-${PRYV_DEPLOY_USER:-${SSH_USER:-}}}"
  if [[ -n "$user_name" ]] && id "$user_name" >/dev/null 2>&1; then
    usermod -aG ne "$user_name" || true
  fi
}

require_binaries() {
  local binaries=(curl haproxy jq nitro-cli python3 socat)
  for binary in "${binaries[@]}"; do
    command -v "$binary" >/dev/null 2>&1 || {
      echo "Required binary is missing after bootstrap: ${binary}" >&2
      exit 1
    }
  done
  command -v vsock-proxy >/dev/null 2>&1 || {
    echo "Required binary is missing after bootstrap: vsock-proxy" >&2
    exit 1
  }
}

detect_distro
install_packages
ensure_runtime_dirs
write_allocator_config
ensure_group_membership
require_binaries
