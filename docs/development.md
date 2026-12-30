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

CI uses synthetic tests only and does not require macOS protected data. Dependency installation requires network access; runtime does not. Review `scripts/structural_probe.sh`, `scripts/single_export.sh`, `scripts/bulk_export.sh`, `scripts/decode_transcript.sh`, `scripts/list_match.sh`, `scripts/archive.sh`, and `scripts/analyze.sh` before execution. An authorized agent session may inspect the private export as needed. Keep real records out of Git, CI, and public issues. See [roadmap.md](roadmap.md) for the next task. Do not publish to PyPI until name availability and packaging are reviewed.
