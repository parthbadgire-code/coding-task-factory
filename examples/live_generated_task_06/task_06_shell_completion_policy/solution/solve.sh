#!/usr/bin/env bash
set -euo pipefail

cd /workspace/click
git apply --check /solution/fix.patch
git apply /solution/fix.patch
