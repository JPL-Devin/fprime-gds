#!/usr/bin/env bash
# `fgds run --deployment`: one command starts the GDS and the flight application, and Ctrl-C stops
# both. Run by scripts/check.sh, from the repository root, with FGDS, REF_BIN and OUT set.
set -euo pipefail
: "${FGDS:?}" "${REF_BIN:?}" "${OUT:?}"
python3 "$(dirname "$0")/check.py" "$FGDS" "$REF_BIN" "$OUT"
