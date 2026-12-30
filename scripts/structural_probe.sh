#!/bin/bash
# Read-only structural probe. Review src/callledger/structural_probe.py first.
# Run in authorized standalone Terminal, not an IDE agent.
# Prints aggregate JSON, or writes it with --output to a path outside this repository.
# Pass --db and --assets yourself. No default path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.structural_probe "$@"
