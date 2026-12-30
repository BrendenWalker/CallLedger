#!/bin/bash
# Private Phone match list. Review src/callledger/list_match.py first.
# Run in authorized standalone Terminal, not an IDE agent.
# Writes local times and durations outside this repository. Do not paste that file.
# Stdout reports only the row count. No default store path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.list_match "$@"
