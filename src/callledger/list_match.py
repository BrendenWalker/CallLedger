"""Local listing of live AMR rows that have no transcript type.

Review this file before running it. Run it in a standalone Terminal, not an
IDE agent. Pass every path yourself; there is no default store location.

    python -m callledger.list_match --db PATH --output PATH

The output path must stay outside this repository. The file contains local
times and durations for Phone matching. Do not paste that file into an
agent, issue, or repository. Stdout reports only the row count.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from callledger.structural_probe import ProbeReadError, connect_readonly

_CORE_DATA_EPOCH = 978_307_200
_SHORT_DURATION = 3.0
_READ_FAILED = "List failed. Database could not be read."
_SCHEMA_FAILED = "Unsupported schema."
_WRITE_FAILED = "List failed. Match file could not be written outside the repository."
REQUIRED_COLUMNS = frozenset(
    {
        "ZDATECREATED",
        "ZDATEDELETED",
        "ZDURATION",
        "ZFILETYPE",
        "ZMAILBOXTYPE",
        "ZMESSAGETYPE",
        "ZTRANSCRIPTTYPE",
    }
)


class ListReadError(Exception):
    """The database could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class ListSchemaError(Exception):
    """The store does not have the columns required for a match list."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class ListWriteError(Exception):
    """The match file could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


def list_live_amr_without_transcript(db_path: Path) -> list[dict[str, object]]:
    """Return local match rows. Caller must keep them off agent-visible output."""
    try:
        connection = connect_readonly(db_path)
    except ProbeReadError:
        raise ListReadError from None
    try:
        _require_schema(connection)
        rows = connection.execute(
            """
            SELECT ZMAILBOXTYPE, ZMESSAGETYPE, ZDATECREATED, ZDATEDELETED,
                   ZDURATION, ZFILETYPE, ZTRANSCRIPTTYPE
            FROM ZSTOREDMESSAGE
            """
        ).fetchall()
    except sqlite3.Error:
        raise ListReadError from None
    finally:
        connection.close()
    matched: list[dict[str, object]] = []
    for mailbox, message, created, deleted, duration, filetype, transcript_type in rows:
        if deleted is not None:
            continue
        if not _is_amr(filetype) or not _missing_transcript_type(transcript_type):
            continue
        local = _local_time(created)
        matched.append(
            {
                "duration": duration if isinstance(duration, (int, float)) else None,
                "local_time": local,
                "mailbox": mailbox if isinstance(mailbox, int) else None,
                "message": message if isinstance(message, int) else None,
                "short": _is_short(duration),
            }
        )
    matched.sort(key=lambda row: (str(row["local_time"]), str(row["mailbox"])))
    return matched


def write_match_list(path: Path, rows: list[dict[str, object]]) -> None:
    """Write the private match list outside the repository with mode 0600."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        raise ListWriteError from None
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise ListWriteError
    if resolved.exists() and resolved.is_symlink():
        raise ListWriteError
    lines = ["local_time\tduration_seconds\tmailbox\tmessage\tshort_le_3"]
    for row in rows:
        duration = row["duration"]
        duration_text = "" if duration is None else f"{float(duration):.3f}"
        lines.append(
            "\t".join(
                [
                    str(row["local_time"] or "unreadable"),
                    duration_text,
                    "" if row["mailbox"] is None else str(row["mailbox"]),
                    "" if row["message"] is None else str(row["message"]),
                    "yes" if row["short"] else "no",
                ]
            )
        )
    try:
        descriptor = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        os.chmod(resolved, 0o600)
    except OSError:
        raise ListWriteError from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a private Phone match list.")
    parser.add_argument("--db", required=True, help="Path to the message-store SQLite file")
    parser.add_argument(
        "--output",
        required=True,
        help="Write the match list to this path. The path must be outside the repository.",
    )
    args = parser.parse_args(argv)
    try:
        rows = list_live_amr_without_transcript(Path(args.db))
        write_match_list(Path(args.output), rows)
    except ListSchemaError:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except ListReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except ListWriteError:
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    print(f"Wrote {len(rows)} rows.")
    return 0


def _require_schema(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    if not REQUIRED_COLUMNS <= columns:
        raise ListSchemaError


def _is_amr(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() == "amr"


def _missing_transcript_type(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _is_short(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return 0 <= float(value) <= _SHORT_DURATION


def _local_time(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        local = datetime.fromtimestamp(float(value) + _CORE_DATA_EPOCH).astimezone()
    except (OverflowError, OSError, ValueError):
        return None
    return local.strftime("%Y-%m-%d %H:%M:%S")


def _repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").is_file() and (parent / "pyproject.toml").is_file():
            return parent
    return None


if __name__ == "__main__":
    raise SystemExit(main())
