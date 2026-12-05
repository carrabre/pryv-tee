#!/usr/bin/env bash
set -Eeuo pipefail

ENV_FILE="${PRYV_NITRO_ENV_FILE:-/etc/pryv-tee/nitro.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

ENCLAVE_ID=""
if [[ -n "${ENCLAVE_ID_FILE:-}" && -f "${ENCLAVE_ID_FILE}" ]]; then
  ENCLAVE_ID="$(tr -d '[:space:]' < "${ENCLAVE_ID_FILE}")"
fi

if [[ -z "$ENCLAVE_ID" && -n "${ENCLAVE_CID:-}" ]]; then
  ENCLAVE_ID="$(
    nitro-cli describe-enclaves | \
      jq -r --argjson cid "${ENCLAVE_CID}" '.[] | select(.EnclaveCID == $cid) | .EnclaveID' | \
      head -n1
  )"
fi

if [[ -z "$ENCLAVE_ID" ]]; then
  echo "No running enclave found for termination."
  exit 0
fi

nitro-cli terminate-enclave --enclave-id "$ENCLAVE_ID"
rm -f "${ENCLAVE_ID_FILE:-}" "${ENCLAVE_ID_FILE:-}.json"
