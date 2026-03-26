#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${PRYV_NITRO_ENV_FILE:-/etc/pryv/nitro.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

required_vars=(
  ENCLAVE_CID
  APP_VSOCK_PORT
  PARENT_PROXY_PORT
  PARENT_EGRESS_PROXY_PORT
  PARENT_EGRESS_VSOCK_PORT
  PARENT_CREDENTIALS_VSOCK_PORT
  PARENT_ENCLAVE_LOG_PORT
  PARENT_ENCLAVE_LOG_VSOCK_PORT
  PARENT_ENCLAVE_LOG_PATH
  AWS_REGION
)
for var_name in "${required_vars[@]}"; do
  if [[ -z "${!var_name:-}" ]]; then
    echo "Missing required bridge env var: ${var_name}" >&2
    exit 1
  fi
done

cleanup() {
  local exit_code=$?
  if [[ -n "${INGRESS_PID:-}" ]]; then
    kill "$INGRESS_PID" 2>/dev/null || true
  fi
  if [[ -n "${EGRESS_PID:-}" ]]; then
    kill "$EGRESS_PID" 2>/dev/null || true
  fi
  if [[ -n "${CREDENTIALS_PID:-}" ]]; then
    kill "$CREDENTIALS_PID" 2>/dev/null || true
  fi
  if [[ -n "${LOG_BRIDGE_PID:-}" ]]; then
    kill "$LOG_BRIDGE_PID" 2>/dev/null || true
  fi
  if [[ -n "${LOG_SINK_PID:-}" ]]; then
    kill "$LOG_SINK_PID" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
  exit "$exit_code"
}
trap cleanup EXIT INT TERM

socat \
  "TCP-LISTEN:${PARENT_PROXY_PORT},bind=127.0.0.1,reuseaddr,fork" \
  "VSOCK-CONNECT:${ENCLAVE_CID}:${APP_VSOCK_PORT}" &
INGRESS_PID=$!

socat \
  "VSOCK-LISTEN:${PARENT_EGRESS_VSOCK_PORT},fork,reuseaddr" \
  "TCP:127.0.0.1:${PARENT_EGRESS_PROXY_PORT}" &
EGRESS_PID=$!

AWS_REGION="$AWS_REGION" \
PARENT_CREDENTIALS_VSOCK_PORT="$PARENT_CREDENTIALS_VSOCK_PORT" \
python3 /opt/pryv/current/scripts/nitro/parent_credential_server.py &
CREDENTIALS_PID=$!

mkdir -p "$(dirname "$PARENT_ENCLAVE_LOG_PATH")"
python3 /opt/pryv/current/scripts/nitro/host_log_sink.py \
  --listen-host 127.0.0.1 \
  --listen-port "$PARENT_ENCLAVE_LOG_PORT" \
  --output-path "$PARENT_ENCLAVE_LOG_PATH" \
  --stdout-prefix "[ENCLAVE]" &
LOG_SINK_PID=$!

socat \
  "VSOCK-LISTEN:${PARENT_ENCLAVE_LOG_VSOCK_PORT},fork,reuseaddr" \
  "TCP:127.0.0.1:${PARENT_ENCLAVE_LOG_PORT}" &
LOG_BRIDGE_PID=$!

wait -n "$INGRESS_PID" "$EGRESS_PID" "$CREDENTIALS_PID" "$LOG_BRIDGE_PID" "$LOG_SINK_PID"
