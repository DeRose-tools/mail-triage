#!/usr/bin/env bash
# One implementation: shell and MCP use the same validated Python archive API.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$DIR/triage.py" "$@"
