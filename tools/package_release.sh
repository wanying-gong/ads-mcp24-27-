#!/usr/bin/env bash
# Build and verify a standalone bundle without installed ADS materials.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$ROOT/tools/package_release.py" "$@"
