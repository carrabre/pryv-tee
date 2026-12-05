#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${PRYV_NITRO_ENV_FILE:-/etc/pryv-tee/nitro.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

required_vars=(
  ENCLAVE_CID
  ENCLAVE_INSTANCE_ROLE_NAME
  APP_VSOCK_PORT
  PARENT_PROXY_PORT
  PARENT_EGRESS_PROXY_PORT
  PARENT_EGRESS_VSOCK_PORT
  PARENT_CREDENTIALS_VSOCK_PORT
  PARENT_SECRET_BUNDLE_VSOCK_PORT
  ENCLAVE_SECRET_CIPHERTEXT_PATH
  AWS_REGION
)
for var_name in "${required_vars[@]}"; do
  if [[ -z "${!var_name:-}" ]]; then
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
  if [[ -n "${CIPHERTEXT_PID:-}" ]]; then
    kill "$CIPHERTEXT_PID" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
  exit "$exit_code"
}
trap cleanup EXIT INT TERM

echo "[pryv-parent-bridge] ingress 127.0.0.1:${PARENT_PROXY_PORT} -> vsock:${ENCLAVE_CID}:${APP_VSOCK_PORT}" >&2
socat \
  "TCP-LISTEN:${PARENT_PROXY_PORT},bind=127.0.0.1,reuseaddr,fork" \
  "VSOCK-CONNECT:${ENCLAVE_CID}:${APP_VSOCK_PORT}" &
INGRESS_PID=$!

echo "[pryv-parent-bridge] egress vsock:${PARENT_EGRESS_VSOCK_PORT} -> 127.0.0.1:${PARENT_EGRESS_PROXY_PORT}" >&2
socat \
  "VSOCK-LISTEN:${PARENT_EGRESS_VSOCK_PORT},fork,reuseaddr" \
  "TCP:127.0.0.1:${PARENT_EGRESS_PROXY_PORT}" &
EGRESS_PID=$!

echo "[pryv-parent-bridge] credentials vsock:${PARENT_CREDENTIALS_VSOCK_PORT} -> IMDS ${AWS_REGION}" >&2
AWS_REGION="$AWS_REGION" \
ENCLAVE_CID="$ENCLAVE_CID" \
ENCLAVE_INSTANCE_ROLE_NAME="$ENCLAVE_INSTANCE_ROLE_NAME" \
PARENT_CREDENTIALS_VSOCK_PORT="$PARENT_CREDENTIALS_VSOCK_PORT" \
python3 /opt/pryv-tee/current/scripts/nitro/parent_credential_server.py &
CREDENTIALS_PID=$!

echo "[pryv-parent-bridge] opaque ciphertext vsock:${PARENT_SECRET_BUNDLE_VSOCK_PORT}" >&2
PARENT_SECRET_BUNDLE_VSOCK_PORT="$PARENT_SECRET_BUNDLE_VSOCK_PORT" \
ENCLAVE_CID="$ENCLAVE_CID" \
ENCLAVE_SECRET_CIPHERTEXT_PATH="$ENCLAVE_SECRET_CIPHERTEXT_PATH" \
python3 /opt/pryv-tee/current/scripts/nitro/parent_ciphertext_server.py &
CIPHERTEXT_PID=$!

wait -n "$INGRESS_PID" "$EGRESS_PID" "$CREDENTIALS_PID" "$CIPHERTEXT_PID"
