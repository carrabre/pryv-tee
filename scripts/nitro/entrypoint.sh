#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${NITRO_ENCLAVE_MODE:-0}" == "1" ]]; then
  exec python3 /app/scripts/nitro/enclave_bootstrap.py "$@"
fi

exec "$@"
