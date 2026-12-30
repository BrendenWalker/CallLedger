#!/bin/bash
# Read-only bulk export. Review src/callledger/bulk_export.py first.
# An authorized agent session may run this.
# Copies live referenced rows to a private directory outside this repository.
# Writes only a sanitized aggregate result JSON for review. No default store path.
# Does not move or undelete Phone messages.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.bulk_export "$@"
