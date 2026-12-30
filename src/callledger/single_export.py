"""Read-only single-record export for one authorized voicemail.

Review this file before running it. Run it in a standalone Terminal, not an
IDE agent. Pass every path yourself; there is no default store location.

    python -m callledger.single_export --db PATH --assets PATH \\
        --ui-time 'YYYY-MM-DD HH:MM' --output-dir DIR --result PATH

Optional --ui-duration and --asset tighten the same selection.

The output directory and result file must stay outside this repository.
The result JSON is pass/fail, sizes, kinds, and hash-match flags. It does
not contain UUIDs, paths, hashes, or transcript text. Original bytes are
copied only into the private output directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from callledger import __version__
from callledger.decode_transcript import DecodeUnsupported, decode_transcript
from callledger.structural_probe import (
    ASSET_SUFFIXES,
    MAX_PLIST_BYTES,
    UUID_TEXT,
    ProbeReadError,
    classify_magic,
    connect_readonly,
    inspect_plist,
)

_CORE_DATA_EPOCH = 978_307_200
_UI_TIME_FORMAT = "%Y-%m-%d %H:%M"
_DURATION_SLACK = 1.0
_MEDIA_SUFFIXES = frozenset({"mov", "amr"})
_READ_FAILED = "Export failed. Database or assets could not be read."
_SCHEMA_FAILED = "Unsupported schema."
_WRITE_FAILED = "Export failed. Output could not be written outside the repository."
_SELECT_FAILED = "Export failed. The selected record could not be resolved uniquely."
REQUIRED_COLUMNS = frozenset(
    {
        "ZDATECREATED",
        "ZDATEDELETED",
        "ZDURATION",
        "ZMAILBOXTYPE",
        "ZMESSAGEFILE",
        "ZMESSAGETYPE",
        "ZRECORDUUID",
        "ZTRANSCRIPT",
        "ZTRANSCRIPTDATA",
    }
)


class ExportReadError(Exception):
    """The database or asset directory could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class ExportSchemaError(Exception):
    """The store does not have the columns required for a single-record export."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class ExportWriteError(Exception):
    """The private output could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


class ExportSelectError(Exception):
    """The selected row or asset was not unique."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(_SELECT_FAILED)


def export_selected(
    db_path: Path,
    assets_path: Path,
    asset_path: Path | None,
    ui_time: str,
    ui_duration: float | None,
    output_dir: Path,
) -> dict[str, object]:
    """Copy one selected record's original bytes and return a sanitized result."""
    target_minute = _parse_ui_minute(ui_time)
    selected = None if asset_path is None else _selected_asset(assets_path, asset_path)
    try:
        connection = connect_readonly(db_path)
    except ProbeReadError:
        raise ExportReadError from None
    try:
        row = _unique_row(
            connection,
            None if selected is None else selected["uuid_bytes"],
            target_minute,
            ui_duration,
        )
        files = _record_files(assets_path, row["record_uuid"])
    except sqlite3.Error:
        raise ExportReadError from None
    finally:
        connection.close()
    if selected is not None and not any(
        _same_file(selected["path"], item["path"]) for item in files
    ):
        raise ExportSelectError("asset_not_in_record_files")
    destination = _prepare_output_dir(output_dir)
    copied = [_copy_asset(item, destination) for item in files]
    transcript = _copy_blob(row["transcript"], destination / "transcript.bplist", "transcript")
    transcript_text = _write_decoded_transcript(
        destination / "transcript.bplist", destination / "transcript.txt", transcript["present"]
    )
    transcript_data = _copy_blob(
        row["transcript_data"], destination / "transcript_data.bin", "transcript_data"
    )
    media = [item for item in copied if item["suffix"] in _MEDIA_SUFFIXES]
    missing = []
    if not media:
        missing.append("media")
    if not transcript["present"]:
        missing.append("transcript")
    hash_ok = all(item["hash_match"] for item in copied) and transcript["hash_match"]
    hash_ok = hash_ok and transcript_data["hash_match"]
    status = "ok" if not missing and hash_ok else "failed"
    manifest = {
        "acquired_at": datetime.now(UTC).isoformat(),
        "files": [
            {
                "bytes": item["bytes"],
                "sha256": item["sha256"],
                "suffix": item["suffix"],
            }
            for item in copied
        ],
        "mailbox": row["mailbox"],
        "message": row["message"],
        "tool_version": __version__,
        "transcript_sha256": transcript.get("sha256"),
        "transcript_data_sha256": transcript_data.get("sha256"),
    }
    _write_private_json(destination / "manifest.json", manifest)
    return {
        "copied_files": [
            {
                "bytes": item["bytes"],
                "hash_match": item["hash_match"],
                "kind": item["kind"],
                "magic": item["magic"],
                "suffix": item["suffix"],
            }
            for item in copied
        ],
        "hash_match": hash_ok,
        "mailbox": row["mailbox"],
        "message": row["message"],
        "missing": missing,
        "row_matches": 1,
        "rows_sharing_record_uuid": row["sharing"],
        "status": status,
        "transcript": {
            "bytes": transcript["bytes"],
            "caption_count": transcript_text.get("caption_count"),
            "chars": transcript_text.get("chars"),
            "decoded": transcript_text["present"],
            "hash_match": transcript["hash_match"],
            "kind": transcript["kind"],
            "present": transcript["present"],
        },
        "transcript_data": {
            "bytes": transcript_data["bytes"],
            "hash_match": transcript_data["hash_match"],
            "kind": transcript_data["kind"],
            "present": transcript_data["present"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only single-record export.")
    parser.add_argument("--db", required=True, help="Path to the message-store SQLite file")
    parser.add_argument("--assets", required=True, help="Path to the Assets directory")
    parser.add_argument("--asset", help="Optional selected media file inside --assets")
    parser.add_argument("--ui-time", required=True, help="Phone local time as YYYY-MM-DD HH:MM")
    parser.add_argument("--ui-duration", type=float, help="Optional Phone duration in seconds")
    parser.add_argument(
        "--output-dir", required=True, help="Private directory outside the repository"
    )
    parser.add_argument(
        "--result", required=True, help="Sanitized result JSON outside the repository"
    )
    args = parser.parse_args(argv)
    try:
        result = export_selected(
            Path(args.db),
            Path(args.assets),
            None if args.asset is None else Path(args.asset),
            args.ui_time,
            args.ui_duration,
            Path(args.output_dir),
        )
        _write_private_json(Path(args.result), result)
    except ExportSchemaError:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except ExportSelectError as error:
        try:
            _write_private_json(
                Path(args.result),
                {"reason": error.reason, "status": "failed"},
            )
        except ExportWriteError:
            print(_WRITE_FAILED, file=sys.stderr)
            return 1
        print(_SELECT_FAILED, file=sys.stderr)
        return 1
    except ExportReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except ExportWriteError:
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    print("Wrote result.")
    return 0 if result["status"] == "ok" else 1


def _parse_ui_minute(ui_time: str) -> tuple[int, int, int, int, int]:
    try:
        parsed = datetime.strptime(ui_time, _UI_TIME_FORMAT)
    except ValueError:
        raise ExportReadError from None
    return (parsed.year, parsed.month, parsed.day, parsed.hour, parsed.minute)


def _selected_asset(assets_path: Path, asset_path: Path) -> dict[str, object]:
    try:
        if asset_path.is_symlink() or not asset_path.is_file():
            raise ExportReadError
        assets_root = assets_path.expanduser().resolve()
        resolved = asset_path.expanduser().resolve()
        if assets_root not in resolved.parents:
            raise ExportReadError
        suffix = resolved.suffix.lower().lstrip(".")
        stem = resolved.stem
        if suffix not in ASSET_SUFFIXES or UUID_TEXT.fullmatch(stem.lower()) is None:
            raise ExportReadError
        parsed = uuid.UUID(stem)
    except ExportReadError:
        raise
    except (OSError, ValueError):
        raise ExportReadError from None
    return {"path": resolved, "uuid_bytes": parsed.bytes}


def _unique_row(
    connection: sqlite3.Connection,
    asset_id: bytes | None,
    target_minute: tuple[int, int, int, int, int],
    ui_duration: float | None,
) -> dict[str, object]:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    if not REQUIRED_COLUMNS <= columns:
        raise ExportSchemaError
    rows = connection.execute(
        """
        SELECT ZMAILBOXTYPE, ZMESSAGETYPE, ZDATECREATED, ZDATEDELETED, ZDURATION,
               ZMESSAGEFILE, ZTRANSCRIPT, ZTRANSCRIPTDATA, ZRECORDUUID
        FROM ZSTOREDMESSAGE
        """
    ).fetchall()
    matches = []
    record_ids: list[bytes] = []
    for mailbox, message, created, deleted, duration, media, transcript, data, record_uuid in rows:
        record_bytes = _as_bytes(record_uuid)
        media_bytes = _as_bytes(media)
        if record_bytes is not None:
            record_ids.append(record_bytes)
        duration_ok = ui_duration is None or _duration_matches(duration, ui_duration)
        if _minute_matches(created, target_minute) and duration_ok and deleted is None:
            matches.append(
                {
                    "mailbox": mailbox if isinstance(mailbox, int) else None,
                    "message": message if isinstance(message, int) else None,
                    "media": media_bytes,
                    "record_uuid": record_bytes,
                    "transcript": _as_bytes(transcript) if transcript is not None else None,
                    "transcript_data": _as_bytes(data) if data is not None else None,
                }
            )
    if len(matches) != 1:
        raise ExportSelectError("row_match_count")
    row = matches[0]
    record_id = row["record_uuid"]
    if not isinstance(record_id, bytes):
        raise ExportSelectError("missing_record_uuid")
    if asset_id is not None and record_id != asset_id:
        raise ExportSelectError("record_uuid_mismatch")
    if not isinstance(row["media"], bytes):
        raise ExportSelectError("missing_reference")
    row["sharing"] = sum(1 for value in record_ids if value == record_id)
    return row


def _record_files(assets_path: Path, record_id: object) -> list[dict[str, object]]:
    if not isinstance(record_id, bytes):
        raise ExportSelectError("missing_record_uuid")
    parsed = uuid.UUID(bytes=record_id)
    folder = _prefix_dir(assets_path, parsed.hex[:2])
    found: list[dict[str, object]] = []
    try:
        if folder.is_symlink() or not folder.is_dir():
            raise ExportReadError
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                suffix = Path(entry.name).suffix.lower().lstrip(".")
                stem = Path(entry.name).stem.lower()
                if suffix not in ASSET_SUFFIXES or stem != str(parsed):
                    continue
                path = Path(entry.path).resolve()
                if assets_path.expanduser().resolve() not in path.parents:
                    raise ExportReadError
                found.append({"path": path, "suffix": suffix})
    except ExportReadError:
        raise
    except OSError:
        raise ExportReadError from None
    return found


def _as_bytes(value: object) -> bytes | None:
    if isinstance(value, bytes):
        return value
    if isinstance(value, memoryview):
        return value.tobytes()
    return None


def _same_file(left: object, right: object) -> bool:
    if not isinstance(left, Path) or not isinstance(right, Path):
        return False
    try:
        return left.samefile(right)
    except OSError:
        return False


def _prefix_dir(assets_path: Path, prefix: str) -> Path:
    root = assets_path.expanduser().resolve()
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                if entry.name.lower() == prefix:
                    return Path(entry.path)
    except OSError:
        raise ExportReadError from None
    raise ExportReadError


def _copy_asset(item: dict[str, object], destination: Path) -> dict[str, object]:
    source = item["path"]
    suffix = str(item["suffix"])
    target = destination / f"asset.{suffix}"
    digest, size, header = _copy_file(source, target)
    kind = "media" if suffix in _MEDIA_SUFFIXES else "sidecar"
    inspected = {"kind": None}
    if suffix == "plist" and size <= MAX_PLIST_BYTES:
        inspected = inspect_plist(target.read_bytes())
    return {
        "bytes": size,
        "hash_match": digest == _sha256_file(source),
        "kind": inspected.get("kind") if suffix == "plist" else kind,
        "magic": classify_magic(header),
        "sha256": digest,
        "suffix": suffix,
    }


def _write_decoded_transcript(source: Path, target: Path, present: bool) -> dict[str, object]:
    if not present:
        return {"present": False}
    try:
        text, summary = decode_transcript(source)
    except DecodeUnsupported as error:
        return {"present": False, "reason": error.summary.get("reason")}
    payload = text if text.endswith("\n") else text + "\n"
    _write_private_bytes(target, payload.encode("utf-8"))
    return {
        "caption_count": summary["caption_count"],
        "chars": summary["chars"],
        "present": True,
    }


def _copy_blob(value: object, target: Path, role: str) -> dict[str, object]:
    if value is None:
        return {"bytes": 0, "hash_match": True, "kind": "null", "present": False, "sha256": None}
    if not isinstance(value, bytes):
        return {
            "bytes": 0,
            "hash_match": False,
            "kind": "unexpected_storage",
            "present": False,
            "sha256": None,
        }
    digest = hashlib.sha256(value).hexdigest()
    _write_private_bytes(target, value)
    copied = target.read_bytes()
    kind = inspect_plist(value)["kind"] if role == "transcript" else classify_magic(value)
    if role == "transcript_data":
        kind = inspect_plist(value)["kind"] if value.startswith(b"bplist00") else "non_plist"
    return {
        "bytes": len(value),
        "hash_match": hashlib.sha256(copied).hexdigest() == digest,
        "kind": kind,
        "present": True,
        "sha256": digest,
    }


def _copy_file(source: Path, target: Path) -> tuple[str, int, bytes]:
    digest = hashlib.sha256()
    size = 0
    header = b""
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with source.open("rb") as incoming, os.fdopen(descriptor, "wb") as outgoing:
            while True:
                chunk = incoming.read(1024 * 1024)
                if not chunk:
                    break
                if not header:
                    header = chunk[:16]
                digest.update(chunk)
                outgoing.write(chunk)
                size += len(chunk)
        os.chmod(target, 0o600)
    except OSError:
        raise ExportWriteError from None
    return digest.hexdigest(), size, header


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        raise ExportReadError from None
    return digest.hexdigest()


def _minute_matches(value: object, target: tuple[int, int, int, int, int]) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        local = datetime.fromtimestamp(float(value) + _CORE_DATA_EPOCH).astimezone()
    except (OverflowError, OSError, ValueError):
        return False
    return (local.year, local.month, local.day, local.hour, local.minute) == target


def _duration_matches(value: object, expected: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return abs(float(value) - expected) <= _DURATION_SLACK


def _prepare_output_dir(path: Path) -> Path:
    resolved = _outside_repo(path)
    if resolved.exists():
        raise ExportWriteError
    try:
        resolved.mkdir(mode=0o700, parents=False)
        os.chmod(resolved, 0o700)
    except OSError:
        raise ExportWriteError from None
    return resolved


def _write_private_json(path: Path, payload: dict[str, object]) -> None:
    resolved = _outside_repo(path)
    if resolved.exists():
        raise ExportWriteError
    try:
        descriptor = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(resolved, 0o600)
    except OSError:
        raise ExportWriteError from None


def _write_private_bytes(path: Path, payload: bytes) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
        os.chmod(path, 0o600)
    except OSError:
        raise ExportWriteError from None


def _outside_repo(path: Path) -> Path:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        raise ExportWriteError from None
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise ExportWriteError
    if resolved.exists() and resolved.is_symlink():
        raise ExportWriteError
    return resolved


def _repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").is_file() and (parent / "pyproject.toml").is_file():
            return parent
    return None


if __name__ == "__main__":
    raise SystemExit(main())
