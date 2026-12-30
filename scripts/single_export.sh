#!/bin/bash
# Read-only single-record export. Review src/callledger/single_export.py first.
# Run in authorized standalone Terminal, not an IDE agent.
# Copies original bytes to a private directory outside this repository.
# Writes only a sanitized result JSON for review. No default store path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.single_export "$@"
