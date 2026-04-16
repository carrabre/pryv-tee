#!/usr/bin/env bash
set -Eeuo pipefail

show_help() {
  cat <<'EOF'
Usage: view_nitro_runtime_logs.sh <ssh_host> [mode] [lines] [--follow]

Modes:
  thinking  Filter for prompt/OpenAI/proxy diagnostics (default)
  all       Show raw Nitro runtime and parent service logs
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" || -z "${1:-}" ]]; then
  show_help
  exit 0
fi

SSH_HOST="$1"
MODE="${2:-thinking}"
LINES="${3:-200}"
FOLLOW_FLAG=""
if [[ "${*:4}" == *"--follow"* || "${*:4}" == *"-f"* ]]; then
  FOLLOW_FLAG="-f"
fi

BASE_CMD="sudo journalctl -u pryv-runtime-log-bridge.service -u pryv-egress-proxy.service -u pryv-parent-bridge.service -u pryv-enclave.service ${FOLLOW_FLAG} -n ${LINES} -o cat"
if [[ "$MODE" == "thinking" ]]; then
  BASE_CMD+=" | grep -E 'prompt\.request|prompt\.job|openai\.responses|ai\.http|nitro\.http_connect_proxy|ai\.proxy'"
fi

ssh "$SSH_HOST" "$BASE_CMD"
