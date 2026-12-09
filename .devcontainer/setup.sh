#!/usr/bin/env bash
# Runs once when the codespace is created.
#
# Uses plain venv + pip rather than uv: inside Codespaces uv tries IPv6 for
# PyPI, which isn't routed there, and times out instead of falling back.
set -euo pipefail

retry() {
  for attempt in 1 2 3; do
    "$@" && return 0
    echo "attempt $attempt failed: $*" >&2
    sleep 10
  done
  return 1
}

[ -x .venv/bin/python ] || python3.12 -m venv .venv
retry .venv/bin/pip install --quiet --disable-pip-version-check -e ".[dev]"

# Clones Click into .cache/ (unit tests and audits need it).
retry .venv/bin/factory profile

grep -q "coding-task-factory/.venv/bin/activate" "$HOME/.bashrc" 2>/dev/null \
  || echo 'source /workspaces/coding-task-factory/.venv/bin/activate 2>/dev/null || true' >> "$HOME/.bashrc"
