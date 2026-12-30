"""Read-only bulk export for authorized voicemail rows.

Review this file before running it. An authorized agent session may run it.
Pass every path yourself; there is no default store location.

    python -m callledger.bulk_export --db PATH --assets PATH \\
        --output-dir DIR --result PATH

The output directory and result file must stay outside this repository.
The result JSON is aggregate counts and hash-match flags. It does not
contain UUIDs, paths, hashes, sender values, or transcript text. Original
bytes are copied only into the private output directory.

Live referenced rows are copied, including Phone Deleted items. Deletion-
dated tombstones are inventoried as missing-asset rows. Nothing is moved
or undeleted. Files are located from ZRECORDUUID. ZMESSAGEFILE is not
decoded. ZTRANSCRIPTDATA is copied as unused opaque bytes.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from callledger import __version__
from callledger.decode_transcript import DecodeReadError, DecodeUnsupported, decode_transcript
from callledger.single_export import (
    ExportReadError,
    ExportWriteError,
    _as_bytes,
    _copy_blob,
    _copy_file,
    _prepare_output_dir,
    _sha256_file,
    _write_private_bytes,
    _write_private_json,
)
from callledger.structural_probe import (
    ASSET_SUFFIXES,
    MAX_PLIST_BYTES,
    ProbeReadError,
    classify_magic,
    connect_readonly,
    inspect_plist,
)

_MEDIA_SUFFIXES = frozenset({"mov", "amr"})
_READ_FAILED = "Export failed. Database or assets could not be read."
_SCHEMA_FAILED = "Unsupported schema."
_WRITE_FAILED = "Export failed. Output could not be written outside the repository."
REQUIRED_COLUMNS = frozenset(
    {
        "ZDATECREATED",
        "ZDATEDELETED",
        "ZDURATION",
        "ZFILETYPE",
        "ZMAILBOXTYPE",
        "ZMESSAGEFILE",
        "ZMESSAGETYPE",
        "ZRECORDUUID",
        "ZTRANSCRIPT",
        "ZTRANSCRIPTDATA",
    }
)
OPTIONAL_COLUMNS = ("ZCALLUUID", "ZDATEMODIFIED", "ZFROM", "ZTRANSCRIPTTYPE")


class BulkReadError(Exception):
    """The database or asset directory could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class BulkSchemaError(Exception):
    """The store does not have the columns required for a bulk export."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class BulkWriteError(Exception):
    """The private output could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


def export_all(db_path: Path, assets_path: Path, output_dir: Path) -> dict[str, object]:
    """Copy live referenced rows and return a sanitized aggregate result."""
    assets_root = _assets_root(assets_path)
    try:
        connection = connect_readonly(db_path)
    except ProbeReadError:
        raise BulkReadError from None
    try:
        rows = _load_rows(connection)
    except sqlite3.Error:
        raise BulkReadError from None
    finally:
        connection.close()

    destination = _prepare_bulk_output(output_dir)
    files_root = destination / "files"
    rows_root = destination / "rows"
    _mkdir_private(files_root)
    _mkdir_private(rows_root)

    live_rows = [row for row in rows if row["kind"] == "live_referenced"]
    groups = _group_live_rows(live_rows)
    file_sets: dict[object, dict[str, object]] = {}
    hash_ok = True
    copied_files = 0
    for group_key, members in groups.items():
        record_id = members[0]["record_uuid"]
        copied = _copy_file_set(assets_root, files_root, record_id, group_key)
        file_sets[group_key] = copied
        copied_files += len(copied["files"])
        hash_ok = hash_ok and bool(copied["hash_match"])

    inventory_rows: list[dict[str, object]] = []
    transcript_counts = {"absent": 0, "decoded": 0, "failed": 0}
    missing_asset_rows = 0
    live_index = 0
    mailbox_counts: dict[str, int] = {}
    for row in rows:
        mailbox_counts[_mailbox_key(row["mailbox"])] = (
            mailbox_counts.get(_mailbox_key(row["mailbox"]), 0) + 1
        )
        if row["kind"] != "live_referenced":
            entry = _inventory_skipped(row)
            if row["kind"] == "tombstone":
                missing_asset_rows += 1
            inventory_rows.append(entry)
            continue
        live_index += 1
        group_key = row["group_key"]
        file_set = file_sets[group_key]
        row_dir = rows_root / str(live_index)
        _mkdir_private(row_dir)
        exported = _export_live_row(row, row_dir, file_set, live_index, len(groups[group_key]))
        hash_ok = hash_ok and bool(exported["hash_match"])
        transcript_counts[str(exported["transcript_bucket"])] += 1
        if exported["missing_assets"]:
            missing_asset_rows += 1
        inventory_rows.append(exported["inventory"])

    shared_groups = sum(1 for members in groups.values() if len(members) > 1)
    inventory = {
        "acquired_at": datetime.now(UTC).isoformat(),
        "copied_file_sets": [
            {
                "files": item["files"],
                "record_uuid": item["record_uuid"],
                "row_count": len(groups[key]),
            }
            for key, item in file_sets.items()
        ],
        "rows": inventory_rows,
        "tool_version": __version__,
    }
    try:
        _write_private_json(destination / "inventory.json", inventory)
    except ExportWriteError:
        raise BulkWriteError from None

    status = "ok" if hash_ok else "failed"
    return {
        "copied_file_sets": len(file_sets),
        "copied_files": copied_files,
        "hash_match": hash_ok,
        "live_referenced": len(live_rows),
        "live_unreferenced": sum(1 for row in rows if row["kind"] == "live_unreferenced"),
        "mailbox": dict(sorted(mailbox_counts.items())),
        "missing_asset_rows": missing_asset_rows,
        "rows_total": len(rows),
        "shared_record_uuid_groups": shared_groups,
        "status": status,
        "tombstones": sum(1 for row in rows if row["kind"] == "tombstone"),
        "tool_version": __version__,
        "transcripts": transcript_counts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only bulk export.")
    parser.add_argument("--db", required=True, help="Path to the message-store SQLite file")
    parser.add_argument("--assets", required=True, help="Path to the Assets directory")
    parser.add_argument(
        "--output-dir", required=True, help="Private directory outside the repository"
    )
    parser.add_argument(
        "--result", required=True, help="Sanitized result JSON outside the repository"
    )
    args = parser.parse_args(argv)
    try:
        result = export_all(Path(args.db), Path(args.assets), Path(args.output_dir))
        _write_private_json(Path(args.result), result)
    except BulkSchemaError:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except BulkReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except (BulkWriteError, ExportWriteError):
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    print("Wrote result.")
    return 0 if result["status"] == "ok" else 1


def _assets_root(assets_path: Path) -> Path:
    try:
        root = assets_path.expanduser().resolve()
        if root.is_symlink() or not root.is_dir():
            raise BulkReadError
    except OSError:
        raise BulkReadError from None
    return root


def _prepare_bulk_output(output_dir: Path) -> Path:
    try:
        return _prepare_output_dir(output_dir)
    except ExportWriteError:
        raise BulkWriteError from None


def _load_rows(connection: sqlite3.Connection) -> list[dict[str, object]]:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    if not REQUIRED_COLUMNS <= columns:
        raise BulkSchemaError
    optional = [name for name in OPTIONAL_COLUMNS if name in columns]
    selected = [
        "ZMAILBOXTYPE",
        "ZMESSAGETYPE",
        "ZDATECREATED",
        "ZDATEDELETED",
        "ZDATEMODIFIED" if "ZDATEMODIFIED" in optional else "NULL",
        "ZDURATION",
        "ZFILETYPE",
        "ZTRANSCRIPTTYPE" if "ZTRANSCRIPTTYPE" in optional else "NULL",
        "ZFROM" if "ZFROM" in optional else "NULL",
        "ZCALLUUID" if "ZCALLUUID" in optional else "NULL",
        "ZMESSAGEFILE",
        "ZTRANSCRIPT",
        "ZTRANSCRIPTDATA",
        "ZRECORDUUID",
        "rowid",
    ]
    query = "SELECT " + ", ".join(selected) + " FROM ZSTOREDMESSAGE ORDER BY rowid"
    loaded: list[dict[str, object]] = []
    for raw in connection.execute(query).fetchall():
        (
            mailbox,
            message,
            created,
            deleted,
            modified,
            duration,
            filetype,
            transcript_type,
            sender,
            call_uuid,
            media,
            transcript,
            data,
            record_uuid,
            rowid,
        ) = raw
        record_bytes = _as_bytes(record_uuid)
        media_bytes = _as_bytes(media)
        if deleted is not None:
            kind = "tombstone"
        elif media_bytes is not None:
            kind = "live_referenced"
        else:
            kind = "live_unreferenced"
        loaded.append(
            {
                "call_uuid": _as_bytes(call_uuid),
                "created": created,
                "deleted": deleted,
                "duration": duration,
                "filetype": filetype if isinstance(filetype, str) else None,
                "group_key": _group_key(record_bytes, rowid),
                "kind": kind,
                "mailbox": mailbox if isinstance(mailbox, int) else None,
                "message": message if isinstance(message, int) else None,
                "modified": modified,
                "record_uuid": record_bytes,
                "rowid": rowid,
                "sender": sender if isinstance(sender, str) else None,
                "transcript": _as_bytes(transcript) if transcript is not None else None,
                "transcript_data": _as_bytes(data) if data is not None else None,
                "transcript_type": transcript_type if isinstance(transcript_type, str) else None,
            }
        )
    return loaded


def _group_key(record_id: bytes | None, rowid: object) -> object:
    if isinstance(record_id, bytes) and len(record_id) == 16:
        return record_id
    return ("unresolved", rowid)


def _group_live_rows(rows: list[dict[str, object]]) -> dict[object, list[dict[str, object]]]:
    groups: dict[object, list[dict[str, object]]] = {}
    for row in rows:
        groups.setdefault(row["group_key"], []).append(row)
    return groups


def _copy_file_set(
    assets_root: Path,
    files_root: Path,
    record_id: object,
    group_key: object,
) -> dict[str, object]:
    record_text = _record_text(record_id)
    set_name = record_text if record_text is not None else f"unresolved-{group_key[1]}"
    set_dir = files_root / set_name
    _mkdir_private(set_dir)
    found = (
        []
        if record_text is None or not isinstance(record_id, bytes)
        else _record_files(assets_root, record_id)
    )
    copied: list[dict[str, object]] = []
    hash_ok = True
    suffixes: set[str] = set()
    for item in found:
        suffix = str(item["suffix"])
        source = item["path"]
        if not isinstance(source, Path):
            raise BulkReadError
        target = set_dir / f"{set_name}.{suffix}"
        try:
            digest, size, header = _copy_file(source, target)
            matched = digest == _sha256_file(source)
        except ExportWriteError:
            raise BulkWriteError from None
        except ExportReadError:
            raise BulkReadError from None
        hash_ok = hash_ok and matched
        suffixes.add(suffix)
        kind = "media" if suffix in _MEDIA_SUFFIXES else "sidecar"
        inspected = {"kind": None}
        if suffix == "plist" and size <= MAX_PLIST_BYTES:
            inspected = inspect_plist(target.read_bytes())
        copied.append(
            {
                "bytes": size,
                "hash_match": matched,
                "kind": inspected.get("kind") if suffix == "plist" else kind,
                "magic": classify_magic(header),
                "sha256": digest,
                "suffix": suffix,
            }
        )
    return {
        "files": copied,
        "hash_match": hash_ok,
        "record_uuid": record_text,
        "suffixes": suffixes,
    }


def _export_live_row(
    row: dict[str, object],
    row_dir: Path,
    file_set: dict[str, object],
    index: int,
    sharing: int,
) -> dict[str, object]:
    try:
        transcript = _copy_blob(row["transcript"], row_dir / "transcript.bplist", "transcript")
        decoded = _decode_row_transcript(
            row_dir / "transcript.bplist",
            row_dir / "transcript.txt",
            bool(transcript["present"]),
        )
        transcript_data = _copy_blob(
            row["transcript_data"], row_dir / "transcript_data.bin", "transcript_data"
        )
    except ExportWriteError:
        raise BulkWriteError from None
    suffixes = file_set["suffixes"]
    if not isinstance(suffixes, set):
        suffixes = set()
    missing = _missing_assets(row.get("filetype"), suffixes)
    if transcript["present"] and decoded.get("present"):
        bucket = "decoded"
        transcript_status = "decoded"
    elif transcript["present"]:
        bucket = "failed"
        transcript_status = "failed"
    else:
        bucket = "absent"
        transcript_status = "no_transcript"
    hash_ok = (
        bool(file_set["hash_match"])
        and bool(transcript["hash_match"])
        and bool(transcript_data["hash_match"])
    )
    inventory = {
        "call_uuid": _uuid_text(row.get("call_uuid")),
        "created": row["created"],
        "duration": row["duration"],
        "file_set": file_set["record_uuid"],
        "filetype": row["filetype"],
        "index": index,
        "kind": "live_referenced",
        "mailbox": row["mailbox"],
        "message": row["message"],
        "missing_assets": missing,
        "modified": row["modified"],
        "record_uuid": _uuid_text(row.get("record_uuid")),
        "rows_sharing_record_uuid": sharing,
        "sender": row["sender"],
        "transcript": transcript_status,
        "transcript_data_present": transcript_data["present"],
        "transcript_type": row["transcript_type"],
    }
    _write_row_json(row_dir / "row.json", inventory)
    return {
        "hash_match": hash_ok,
        "inventory": inventory,
        "missing_assets": missing,
        "transcript_bucket": bucket,
    }


def _inventory_skipped(row: dict[str, object]) -> dict[str, object]:
    missing = ["assets"] if row["kind"] == "tombstone" else ["reference"]
    return {
        "call_uuid": _uuid_text(row.get("call_uuid")),
        "created": row["created"],
        "duration": row["duration"],
        "filetype": row["filetype"],
        "kind": row["kind"],
        "mailbox": row["mailbox"],
        "message": row["message"],
        "missing_assets": missing,
        "modified": row["modified"],
        "record_uuid": _uuid_text(row.get("record_uuid")),
        "sender": row["sender"],
        "transcript": "absent",
        "transcript_type": row["transcript_type"],
    }


def _decode_row_transcript(source: Path, target: Path, present: bool) -> dict[str, object]:
    if not present:
        return {"present": False}
    try:
        text, _summary = decode_transcript(source)
    except (DecodeUnsupported, DecodeReadError):
        return {"present": False}
    payload = text if text.endswith("\n") else text + "\n"
    try:
        _write_private_bytes(target, payload.encode("utf-8"))
    except ExportWriteError:
        raise BulkWriteError from None
    return {"present": True}


def _missing_assets(filetype: object, suffixes: set[str]) -> list[str]:
    missing: list[str] = []
    expected = _expected_media_suffix(filetype)
    if expected is not None and expected not in suffixes:
        missing.append(expected)
    elif not (suffixes & _MEDIA_SUFFIXES):
        missing.append("media")
    return missing


def _expected_media_suffix(filetype: object) -> str | None:
    if not isinstance(filetype, str):
        return None
    lowered = filetype.strip().lower()
    if lowered in _MEDIA_SUFFIXES:
        return lowered
    return None


def _record_files(assets_root: Path, record_id: bytes) -> list[dict[str, object]]:
    if len(record_id) != 16:
        return []
    try:
        parsed = uuid.UUID(bytes=record_id)
    except ValueError:
        return []
    folder = _prefix_dir(assets_root, parsed.hex[:2])
    if folder is None:
        return []
    found: list[dict[str, object]] = []
    try:
        if folder.is_symlink() or not folder.is_dir():
            return []
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                suffix = Path(entry.name).suffix.lower().lstrip(".")
                stem = Path(entry.name).stem.lower()
                if suffix not in ASSET_SUFFIXES or stem != str(parsed):
                    continue
                path = Path(entry.path).resolve()
                if assets_root not in path.parents:
                    raise BulkReadError
                found.append({"path": path, "suffix": suffix})
    except BulkReadError:
        raise
    except OSError:
        raise BulkReadError from None
    return found


def _prefix_dir(assets_root: Path, prefix: str) -> Path | None:
    try:
        with os.scandir(assets_root) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                if entry.name.lower() == prefix:
                    return Path(entry.path)
    except OSError:
        raise BulkReadError from None
    return None


def _mkdir_private(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, parents=False)
        os.chmod(path, 0o700)
    except OSError:
        raise BulkWriteError from None


def _write_row_json(path: Path, payload: dict[str, object]) -> None:
    try:
        _write_private_json(path, payload)
    except ExportWriteError:
        raise BulkWriteError from None


def _record_text(record_id: object) -> str | None:
    if not isinstance(record_id, bytes) or len(record_id) != 16:
        return None
    try:
        return str(uuid.UUID(bytes=record_id))
    except ValueError:
        return None


def _uuid_text(value: object) -> str | None:
    if not isinstance(value, bytes) or len(value) != 16:
        return None
    try:
        return str(uuid.UUID(bytes=value))
    except ValueError:
        return None


def _mailbox_key(mailbox: object) -> str:
    if isinstance(mailbox, int):
        return str(mailbox)
    return "other"


if __name__ == "__main__":
    raise SystemExit(main())
