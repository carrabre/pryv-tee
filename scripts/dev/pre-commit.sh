#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "python3 not found; skipping pre-commit checks." >&2
  exit 0
fi

echo "Running bytecode/syntax check..."
"$PYTHON_BIN" -m compileall -q -x 'venv|\.venv|test_outputs|docs|scripts' "$REPO_ROOT"

if command -v pytest >/dev/null 2>&1; then
  echo "Running targeted pytest suite..."
  "$PYTHON_BIN" -m pytest tests/test_basic_redaction.py tests/test_pii_validation.py -q
else
  echo "pytest not installed; skipping tests." >&2
fi
