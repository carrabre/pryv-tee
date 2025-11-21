#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "Pointing git to custom hooks path (.githooks)..."
git -C "$REPO_ROOT" config core.hooksPath .githooks

chmod +x "$REPO_ROOT/.githooks/"*
chmod +x "$REPO_ROOT/scripts/dev/"*.sh

echo "Hooks installed. Pre-commit will run scripts/dev/pre-commit.sh on each commit."
