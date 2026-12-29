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

CI uses synthetic tests only and does not require macOS protected data. Dependency installation requires network access; runtime does not. Use standalone Terminal for authorized diagnostics, never an IDE agent. Review scripts before execution. Return only sanitized aggregate results. See cursor-handoff.md for the next task. Do not publish to PyPI until name availability and packaging are reviewed.
