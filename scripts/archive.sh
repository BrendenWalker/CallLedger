#!/bin/bash
# Incremental archive ingest. Review src/callledger/archive.py first.
# An authorized agent session may run this.
# Reads a completed M2 bulk export and writes a private archive outside this repository.
# Writes only a sanitized aggregate result JSON for review. No default path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.archive "$@"
