#!/bin/bash
# Local transcript decode. Review src/callledger/decode_transcript.py first.
# Run in authorized standalone Terminal, not an IDE agent.
# Prints decoded text in that Terminal only. Do not paste the text into an agent.
# Writes a sanitized summary with --summary. No default path.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
export PYTHONPATH="${root}/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m callledger.decode_transcript "$@"
