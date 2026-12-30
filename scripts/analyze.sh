#!/bin/bash
# Private archive analysis. Review src/callledger/analyze.py first.
# An authorized agent session may run this.
# Reads a completed M3 archive and writes a private analysis outside this repository.
# Writes only a sanitized aggregate result JSON for review. No default path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.analyze "$@"
