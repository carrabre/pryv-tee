#!/usr/bin/env bash
set -euo pipefail

# Delete transient build/run artifacts without touching virtualenvs.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

prune_dirs=(
  "$REPO_ROOT/.git"
  "$REPO_ROOT/venv"
  "$REPO_ROOT/.venv"
)

should_prune() {
  local path="$1"
  for prune in "${prune_dirs[@]}"; do
    if [[ "$path" == "$prune" ]]; then
      return 0
    fi
  done
  return 1
}

echo "Removing cache directories..."
while IFS= read -r -d '' dir; do
  should_prune "$dir" && continue
  rm -rf "$dir"
done < <(find "$REPO_ROOT" \( -path "$REPO_ROOT/.git" -o -path "$REPO_ROOT/venv" -o -path "$REPO_ROOT/.venv" \) -prune -false -o -type d \( -name "__pycache__" -o -name ".pytest_cache" -o -name ".ruff_cache" -o -name ".mypy_cache" -o -name "htmlcov" \) -print0)

echo "Removing stray cache/log files..."
while IFS= read -r -d '' file; do
  rm -f "$file"
done < <(find "$REPO_ROOT" \( -path "$REPO_ROOT/.git" -o -path "$REPO_ROOT/venv" -o -path "$REPO_ROOT/.venv" \) -prune -false -o -type f \( -name "*.pyc" -o -name "*.pyo" -o -name "*.log" -o -name "*.tmp" -o -name ".DS_Store" \) -print0)

if [[ "${1:-}" == "--with-test-outputs" ]]; then
  echo "Clearing ignored test_outputs/ artifacts..."
  rm -rf "$REPO_ROOT/test_outputs"/*
fi

echo "Done."
