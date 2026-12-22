#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${PRYV_NITRO_ENV_FILE:-/etc/pryv-tee/nitro.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

required_vars=(
  ENCLAVE_NAME
  EIF_PATH
  RUN_ENCLAVE_CONFIG_PATH
  ENCLAVE_ID_FILE
)
for var_name in "${required_vars[@]}"; do
  if [[ -z "${!var_name:-}" ]]; then
    echo "$var_name is missing in $ENV_FILE." >&2
    exit 1
  fi
done

mkdir -p "$(dirname "$ENCLAVE_ID_FILE")"
rm -f "$ENCLAVE_ID_FILE"

output="$(nitro-cli run-enclave --config "${RUN_ENCLAVE_CONFIG_PATH}")"

enclave_id="$(printf '%s' "$output" | jq -r '.EnclaveID // .EnclaveId // .enclave_id // empty')"
if [[ -z "$enclave_id" ]]; then
  echo "nitro-cli started no enclave." >&2
  exit 1
fi

printf '%s\n' "$enclave_id" > "$ENCLAVE_ID_FILE"
printf '%s\n' "$output" > "${ENCLAVE_ID_FILE}.json"
[[ -z "${NOTIFY_SOCKET:-}" ]] || systemd-notify --ready || true

# The enclave ends when the app in it stops. This script then ends too, and systemd starts a new one. Only
# three answers in a row without the enclave count, so that a failing nitro-cli does not stop a healthy one.
missed=0
while (( missed < 3 )); do
  sleep 10
  if nitro-cli describe-enclaves | jq -e --arg id "$enclave_id" 'any(.[]; .EnclaveID == $id)' >/dev/null; then
    missed=0
  else
    missed=$((missed + 1))
  fi
done
echo "Enclave $enclave_id has stopped." >&2
exit 1
