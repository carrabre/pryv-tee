#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
  cat <<'EOF'
Usage: benchmark_live_preview.sh --ssh-host <user@host> [options]

Options:
  --ssh-host <user@host>         Required Nitro parent host SSH target.
  --ssh-identity-file <path>     Optional SSH identity file.
  --base-url <url>               Preview URL to benchmark. Default: https://api.pryv.ai
  --python-bin <path>            Python binary for benchmark_pii_preview.py.
  --cold-runs <n>                Cold run count after enclave restart. Default: 1
  --warm-runs <n>                Warm run count. Default: 5
  --timeout-seconds <n>          Per-request timeout. Default: 90
  --no-restart                   Skip the remote enclave restart before the cold run.
EOF
}

SSH_HOST=""
SSH_IDENTITY_FILE=""
BASE_URL="https://api.pryv.ai"
PYTHON_BIN="${PRYV_BENCHMARK_PYTHON:-}"
COLD_RUNS=1
WARM_RUNS=5
TIMEOUT_SECONDS=90
RESTART_ENCLAVE=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ssh-host)
      SSH_HOST="${2:-}"
      shift 2
      ;;
    --ssh-identity-file)
      SSH_IDENTITY_FILE="${2:-}"
      shift 2
      ;;
    --base-url)
      BASE_URL="${2:-}"
      shift 2
      ;;
    --python-bin)
      PYTHON_BIN="${2:-}"
      shift 2
      ;;
    --cold-runs)
      COLD_RUNS="${2:-}"
      shift 2
      ;;
    --warm-runs)
      WARM_RUNS="${2:-}"
      shift 2
      ;;
    --timeout-seconds)
      TIMEOUT_SECONDS="${2:-}"
      shift 2
      ;;
    --no-restart)
      RESTART_ENCLAVE=0
      shift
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

if [[ -z "$SSH_HOST" ]]; then
  echo "--ssh-host is required." >&2
  exit 1
fi

if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "./.venv/bin/python" ]]; then
    PYTHON_BIN="./.venv/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi

BENCHMARK_SCRIPT="$(cd "$(dirname "$0")"/../dev && pwd)/benchmark_pii_preview.py"
if [[ ! -f "$BENCHMARK_SCRIPT" ]]; then
  echo "Benchmark script not found: $BENCHMARK_SCRIPT" >&2
  exit 1
fi

SSH_CMD=(ssh)
if [[ -n "$SSH_IDENTITY_FILE" ]]; then
  SSH_CMD+=(-i "$SSH_IDENTITY_FILE")
fi
SSH_CMD+=("$SSH_HOST")

if [[ "$RESTART_ENCLAVE" -eq 1 ]]; then
  echo "[INFO] restarting pryv-enclave.service on $SSH_HOST"
  "${SSH_CMD[@]}" "sudo systemctl restart pryv-enclave.service"
fi

echo "[INFO] waiting for local Nitro health on $SSH_HOST"
"${SSH_CMD[@]}" "sh -lc 'source /etc/pryv/nitro.env; port=\${PARENT_PROXY_PORT:-5000}; for _ in \$(seq 1 60); do code=\$(curl -sS -o /tmp/pryv-health.json -w \"%{http_code}\" http://127.0.0.1:\${port}/health/presidio || true); if [ \"\$code\" = \"200\" ]; then exit 0; fi; sleep 2; done; exit 1'"

echo "[COLD] base_url=${BASE_URL} runs=${COLD_RUNS}"
"$PYTHON_BIN" "$BENCHMARK_SCRIPT" \
  --base-url "$BASE_URL" \
  --runs "$COLD_RUNS" \
  --timeout-seconds "$TIMEOUT_SECONDS"

echo "[WARM] base_url=${BASE_URL} runs=${WARM_RUNS}"
"$PYTHON_BIN" "$BENCHMARK_SCRIPT" \
  --base-url "$BASE_URL" \
  --runs "$WARM_RUNS" \
  --timeout-seconds "$TIMEOUT_SECONDS"
