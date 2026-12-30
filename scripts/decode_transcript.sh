#!/bin/bash
# Local transcript decode. Review src/callledger/decode_transcript.py first.
# An authorized agent session may run this.
# Keep decoded text out of Git, issues, and the repository.
# Writes a sanitized summary with --summary. No default path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.decode_transcript "$@"
