#!/usr/bin/env bash
# Runs once when the codespace is created.
set -euo pipefail

pip install --quiet --user uv
export PATH="$HOME/.local/bin:$PATH"

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"

# Clones Click into .cache/ (unit tests and audits need it).
.venv/bin/factory profile

echo 'source /workspaces/coding-task-factory/.venv/bin/activate 2>/dev/null || true' >> "$HOME/.bashrc"
