#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${PRYV_NITRO_ENV_FILE:-/etc/pryv/nitro.env}"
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
    echo "Missing required enclave env var: ${var_name}" >&2
    exit 1
  fi
done

mkdir -p "$(dirname "$ENCLAVE_ID_FILE")"
rm -f "$ENCLAVE_ID_FILE"

output="$(nitro-cli run-enclave --config "${RUN_ENCLAVE_CONFIG_PATH}")"
echo "$output"

enclave_id="$(printf '%s' "$output" | jq -r '.EnclaveID // .EnclaveId // .enclave_id // empty')"
if [[ -z "$enclave_id" ]]; then
  echo "nitro-cli run-enclave did not return an enclave id." >&2
  exit 1
fi

printf '%s\n' "$enclave_id" > "$ENCLAVE_ID_FILE"
printf '%s\n' "$output" > "${ENCLAVE_ID_FILE}.json"
