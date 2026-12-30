# Development

Python 3.11+ is the provisional minimum. From a clean repository:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
ruff check .
ruff format --check .
pytest
```

CI uses synthetic tests only and does not require macOS protected data. Dependency installation requires network access; runtime does not. Use standalone Terminal for authorized diagnostics, never an IDE agent. Review `scripts/structural_probe.sh`, `scripts/single_export.sh`, `scripts/decode_transcript.sh`, and `scripts/list_match.sh` before execution. Return only sanitized aggregate results or pass/fail. Do not paste private match lists or decoded transcripts. See cursor-handoff.md for the next task. Do not publish to PyPI until name availability and packaging are reviewed.
