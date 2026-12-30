"""Incremental private archive ingest from a completed M2 bulk export.

Review this file before running it. An authorized agent session may run it.
Pass every path yourself; there is no default export or archive location.

    python -m callledger.archive --export DIR --archive DIR --result PATH

The export, archive, and result paths must stay outside this repository.
The result JSON is aggregate counts. It does not contain UUIDs, paths,
hashes, sender values, or transcript text. Original bytes are copied only
into the private archive.

Events are identified by record UUID, message type, and raw created time.
Identical audio stays as distinct events. Shared record UUIDs stay as two
events over one object set. ZMESSAGEFILE is not decoded. Call history is
not read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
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
    _outside_repo,
    _repo_root,
    _sha256_file,
)

_CORE_DATA_EPOCH = 978_307_200
_SCHEMA_VERSION = "1"
_MAX_INVENTORY_BYTES = 16_777_216
_READ_FAILED = "Archive failed. Export could not be read."
_SCHEMA_FAILED = "Unsupported archive or export."
_WRITE_FAILED = "Archive failed. Output could not be written outside the repository."
_IDENTITY_SEP = "\n"
# Test-only crash injection. Production runs leave this unset.
_crash_at: str | None = None


class ArchiveReadError(Exception):
    """The M2 export could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class ArchiveSchemaError(Exception):
    """The export or archive schema is unsupported."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class ArchiveWriteError(Exception):
    """The private archive could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


class ArchiveCrash(Exception):
    """Simulated interruption used by synthetic recovery tests."""


def ingest_export(export_dir: Path, archive_dir: Path) -> dict[str, object]:
    """Ingest one M2 export into a private archive and return a sanitized result."""
    export_root = _existing_dir(export_dir, ArchiveReadError)
    inventory = _load_inventory(export_root)
    _verify_export(export_root, inventory)
    destination = _open_archive(archive_dir)
    recovered = _recover(destination)
    ingest_id = str(uuid.uuid4())
    started_at = datetime.now(UTC).isoformat()
    _write_staging(destination, ingest_id, started_at)
    connection = _connect_archive(destination / "archive.sqlite")
    try:
        _insert_staging_ingest(connection, ingest_id, started_at, inventory)
        connection.commit()
        objects_new, objects_reused = _stage_objects(export_root, destination, inventory)
        _maybe_crash("after_objects")
        counts = _commit_events(
            connection,
            destination,
            export_root,
            inventory,
            ingest_id,
            started_at,
        )
        _maybe_crash("after_commit")
        _write_event_files(connection, destination)
        _write_receipt(destination, ingest_id, started_at, inventory, counts)
        _clear_staging(destination)
        counts.update(
            {
                "objects_new": objects_new,
                "objects_reused": objects_reused,
                "recovered": recovered,
                "status": "ok",
                "tool_version": __version__,
            }
        )
        return counts
    except ArchiveCrash:
        raise
    except ArchiveSchemaError:
        raise
    except ArchiveReadError:
        raise
    except sqlite3.Error:
        raise ArchiveWriteError from None
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest an M2 export into a private archive.")
    parser.add_argument("--export", required=True, help="Completed M2 bulk-export directory")
    parser.add_argument("--archive", required=True, help="Private archive directory")
    parser.add_argument(
        "--result", required=True, help="Sanitized result JSON outside the repository"
    )
    args = parser.parse_args(argv)
    try:
        result = ingest_export(Path(args.export), Path(args.archive))
        _write_result(Path(args.result), result)
    except ArchiveSchemaError:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except ArchiveReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except (ArchiveWriteError, ExportWriteError):
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    print("Wrote result.")
    return 0 if result["status"] == "ok" else 1


def identity_key(
    record_uuid: object, message: object, created: object
) -> tuple[str, int, str] | None:
    """Return the validated identity triple, or None when the row must be rejected."""
    record_text = _uuid_text(record_uuid)
    created_key = _created_key(created)
    if record_text is None or created_key is None:
        return None
    if isinstance(message, bool) or not isinstance(message, int):
        return None
    return (record_text, message, created_key)


def identity_dirname(record_uuid: str, message: int, created_key: str) -> str:
    """Filesystem-safe directory name derived from the identity triple."""
    payload = _IDENTITY_SEP.join((record_uuid, str(message), created_key)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _load_inventory(export_root: Path) -> dict[str, object]:
    path = export_root / "inventory.json"
    try:
        if path.is_symlink() or not path.is_file():
            raise ArchiveReadError
        if path.stat().st_size > _MAX_INVENTORY_BYTES:
            raise ArchiveReadError
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ArchiveReadError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ArchiveReadError from None
    if not isinstance(payload, dict):
        raise ArchiveSchemaError
    rows = payload.get("rows")
    file_sets = payload.get("copied_file_sets")
    if not isinstance(rows, list) or not isinstance(file_sets, list):
        raise ArchiveSchemaError
    return payload


def _verify_export(export_root: Path, inventory: dict[str, object]) -> None:
    file_sets = inventory["copied_file_sets"]
    rows = inventory["rows"]
    if not isinstance(file_sets, list) or not isinstance(rows, list):
        raise ArchiveSchemaError
    for item in file_sets:
        if not isinstance(item, dict):
            raise ArchiveSchemaError
        record_text = _uuid_text(item.get("record_uuid"))
        files = item.get("files")
        if record_text is None or not isinstance(files, list):
            raise ArchiveSchemaError
        set_dir = _confined(export_root, "files", record_text)
        if set_dir.is_symlink() or not set_dir.is_dir():
            raise ArchiveReadError
        for entry in files:
            if not isinstance(entry, dict):
                raise ArchiveSchemaError
            suffix = entry.get("suffix")
            digest = entry.get("sha256")
            if not isinstance(suffix, str) or not isinstance(digest, str):
                raise ArchiveSchemaError
            path = _confined(set_dir, f"{record_text}.{suffix}")
            if path.is_symlink() or not path.is_file():
                raise ArchiveReadError
            if _file_digest(path) != digest:
                raise ArchiveReadError
    for row in rows:
        if not isinstance(row, dict):
            raise ArchiveSchemaError
        if row.get("kind") != "live_referenced":
            continue
        index = row.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 1:
            raise ArchiveSchemaError
        row_dir = _confined(export_root, "rows", str(index))
        if row_dir.is_symlink() or not row_dir.is_dir():
            raise ArchiveReadError
        row_json = _confined(row_dir, "row.json")
        if row_json.is_symlink() or not row_json.is_file():
            raise ArchiveReadError


def _open_archive(archive_dir: Path) -> Path:
    try:
        expanded = archive_dir.expanduser()
        if expanded.exists() and expanded.is_symlink():
            raise ArchiveWriteError
        resolved = _outside_repo(archive_dir)
    except ExportWriteError:
        raise ArchiveWriteError from None
    if resolved.exists():
        if resolved.is_symlink() or not resolved.is_dir():
            raise ArchiveWriteError
        sqlite_path = resolved / "archive.sqlite"
        if sqlite_path.exists():
            _require_archive_schema(sqlite_path)
            for name in ("objects", "events", "runs", "staging"):
                _mkdir_private(resolved / name)
            return resolved
        if any(resolved.iterdir()):
            raise ArchiveWriteError
    else:
        try:
            resolved.mkdir(mode=0o700, parents=False)
            os.chmod(resolved, 0o700)
        except OSError:
            raise ArchiveWriteError from None
    for name in ("objects", "events", "runs", "staging"):
        _mkdir_private(resolved / name)
    _init_archive(resolved / "archive.sqlite")
    return resolved


def _init_archive(sqlite_path: Path) -> None:
    connection = sqlite3.connect(sqlite_path)
    try:
        connection.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE ingests (
                ingest_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                source_kind TEXT NOT NULL,
                export_acquired_at TEXT,
                export_tool_version TEXT,
                tool_version TEXT NOT NULL,
                status TEXT NOT NULL,
                rows_seen INTEGER,
                events_new INTEGER,
                events_updated INTEGER,
                events_unchanged INTEGER,
                identity_rejected INTEGER,
                conflicts INTEGER
            );
            CREATE TABLE events (
                record_uuid TEXT NOT NULL,
                message INTEGER NOT NULL,
                created_key TEXT NOT NULL,
                created_raw REAL NOT NULL,
                created_utc TEXT,
                call_uuid TEXT,
                sender TEXT,
                mailbox INTEGER,
                duration REAL,
                filetype TEXT,
                transcript_type TEXT,
                modified_raw REAL,
                deleted_raw REAL,
                kind TEXT NOT NULL,
                transcript_status TEXT,
                file_set TEXT,
                identity_dir TEXT NOT NULL,
                first_ingest_id TEXT NOT NULL,
                last_ingest_id TEXT NOT NULL,
                PRIMARY KEY (record_uuid, message, created_key)
            );
            CREATE TABLE event_objects (
                record_uuid TEXT NOT NULL,
                message INTEGER NOT NULL,
                created_key TEXT NOT NULL,
                role TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                bytes INTEGER NOT NULL,
                PRIMARY KEY (record_uuid, message, created_key, role)
            );
            CREATE TABLE observations (
                observation_id INTEGER PRIMARY KEY,
                record_uuid TEXT NOT NULL,
                message INTEGER NOT NULL,
                created_key TEXT NOT NULL,
                ingest_id TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                mailbox INTEGER,
                deleted_raw REAL,
                missing_assets TEXT,
                conflict_role TEXT
            );
            CREATE TABLE objects (
                sha256 TEXT PRIMARY KEY,
                bytes INTEGER NOT NULL,
                first_ingest_id TEXT NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
            (_SCHEMA_VERSION,),
        )
        connection.commit()
    except sqlite3.Error:
        raise ArchiveWriteError from None
    finally:
        connection.close()
    try:
        os.chmod(sqlite_path, 0o600)
    except OSError:
        raise ArchiveWriteError from None


def _require_archive_schema(sqlite_path: Path) -> None:
    if sqlite_path.is_symlink() or not sqlite_path.is_file():
        raise ArchiveWriteError
    connection = sqlite3.connect(f"{sqlite_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error:
        raise ArchiveSchemaError from None
    finally:
        connection.close()
    if row is None or row[0] != _SCHEMA_VERSION:
        raise ArchiveSchemaError


def _connect_archive(sqlite_path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(sqlite_path)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.row_factory = sqlite3.Row
        return connection
    except sqlite3.Error:
        raise ArchiveWriteError from None


def _recover(archive_root: Path) -> bool:
    staging = archive_root / "staging" / "current.json"
    if not staging.exists():
        return False
    if staging.is_symlink() or not staging.is_file():
        raise ArchiveWriteError
    try:
        marker = json.loads(staging.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ArchiveWriteError from None
    ingest_id = marker.get("ingest_id") if isinstance(marker, dict) else None
    started_at = marker.get("started_at") if isinstance(marker, dict) else None
    if not isinstance(ingest_id, str) or not isinstance(started_at, str):
        raise ArchiveWriteError
    connection = _connect_archive(archive_root / "archive.sqlite")
    try:
        row = connection.execute(
            "SELECT status FROM ingests WHERE ingest_id = ?",
            (ingest_id,),
        ).fetchone()
        if row is not None and row["status"] == "committed":
            _write_event_files(connection, archive_root)
            receipt = archive_root / "runs" / f"{ingest_id}.json"
            if not receipt.exists():
                counts = _counts_from_ingest(connection, ingest_id)
                inventory = {
                    "acquired_at": marker.get("export_acquired_at"),
                    "tool_version": marker.get("export_tool_version"),
                }
                _write_receipt(archive_root, ingest_id, started_at, inventory, counts)
        elif row is not None and row["status"] == "staging":
            connection.execute(
                "UPDATE ingests SET status = 'rolled_back', finished_at = ? WHERE ingest_id = ?",
                (datetime.now(UTC).isoformat(), ingest_id),
            )
            connection.commit()
        _clear_staging(archive_root)
        return True
    except sqlite3.Error:
        raise ArchiveWriteError from None
    finally:
        connection.close()


def _write_staging(archive_root: Path, ingest_id: str, started_at: str) -> None:
    payload = {"ingest_id": ingest_id, "started_at": started_at}
    _write_json(archive_root / "staging" / "current.json", payload, exclusive=True)


def _clear_staging(archive_root: Path) -> None:
    staging = archive_root / "staging" / "current.json"
    try:
        if staging.exists() and not staging.is_symlink():
            staging.unlink()
    except OSError:
        raise ArchiveWriteError from None


def _insert_staging_ingest(
    connection: sqlite3.Connection,
    ingest_id: str,
    started_at: str,
    inventory: dict[str, object],
) -> None:
    acquired = inventory.get("acquired_at")
    export_version = inventory.get("tool_version")
    connection.execute(
        """
        INSERT INTO ingests(
            ingest_id, started_at, source_kind, export_acquired_at,
            export_tool_version, tool_version, status
        ) VALUES (?, ?, 'm2_export', ?, ?, ?, 'staging')
        """,
        (
            ingest_id,
            started_at,
            acquired if isinstance(acquired, str) else None,
            export_version if isinstance(export_version, str) else None,
            __version__,
        ),
    )


def _stage_objects(
    export_root: Path,
    archive_root: Path,
    inventory: dict[str, object],
) -> tuple[int, int]:
    objects_new = 0
    objects_reused = 0
    seen: set[str] = set()
    file_sets = inventory["copied_file_sets"]
    rows = inventory["rows"]
    if not isinstance(file_sets, list) or not isinstance(rows, list):
        raise ArchiveSchemaError
    for item in file_sets:
        if not isinstance(item, dict):
            raise ArchiveSchemaError
        record_text = _uuid_text(item.get("record_uuid"))
        files = item.get("files")
        if record_text is None or not isinstance(files, list):
            raise ArchiveSchemaError
        for entry in files:
            if not isinstance(entry, dict):
                raise ArchiveSchemaError
            suffix = entry.get("suffix")
            digest = entry.get("sha256")
            if not isinstance(suffix, str) or not isinstance(digest, str):
                raise ArchiveSchemaError
            path = _confined(export_root / "files" / record_text, f"{record_text}.{suffix}")
            created = _store_object(archive_root, path, digest)
            if digest in seen:
                objects_reused += 1
            elif created:
                objects_new += 1
            else:
                objects_reused += 1
            seen.add(digest)
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") != "live_referenced":
            continue
        index = row.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ArchiveSchemaError
        row_dir = export_root / "rows" / str(index)
        for name in ("transcript.bplist", "transcript_data.bin"):
            path = row_dir / name
            if not path.exists():
                continue
            if path.is_symlink() or not path.is_file():
                raise ArchiveReadError
            digest = _file_digest(path)
            created = _store_object(archive_root, path, digest)
            if digest in seen:
                objects_reused += 1
            elif created:
                objects_new += 1
            else:
                objects_reused += 1
            seen.add(digest)
    return objects_new, objects_reused


def _store_object(archive_root: Path, source: Path, digest: str) -> bool:
    target = archive_root / "objects" / digest
    if target.exists():
        if target.is_symlink() or not target.is_file():
            raise ArchiveWriteError
        if _file_digest(target) != digest:
            raise ArchiveWriteError
        return False
    _copy_private(source, target)
    if _file_digest(target) != digest:
        raise ArchiveWriteError
    return True


def _commit_events(
    connection: sqlite3.Connection,
    archive_root: Path,
    export_root: Path,
    inventory: dict[str, object],
    ingest_id: str,
    started_at: str,
) -> dict[str, object]:
    rows = inventory["rows"]
    if not isinstance(rows, list):
        raise ArchiveSchemaError
    grouped: dict[tuple[str, int, str], list[dict[str, object]]] = {}
    rejected = 0
    for row in rows:
        if not isinstance(row, dict):
            rejected += 1
            continue
        key = identity_key(row.get("record_uuid"), row.get("message"), row.get("created"))
        if key is None:
            rejected += 1
            continue
        grouped.setdefault(key, []).append(row)
    events_new = 0
    events_updated = 0
    events_unchanged = 0
    conflicts = 0
    tombstones = 0
    try:
        connection.execute("BEGIN")
        for key, members in grouped.items():
            if len(members) != 1:
                rejected += len(members)
                continue
            row = members[0]
            outcome = _upsert_event(
                connection,
                archive_root,
                export_root,
                inventory,
                row,
                key,
                ingest_id,
                started_at,
            )
            if row.get("kind") == "tombstone":
                tombstones += 1
            if outcome == "new":
                events_new += 1
            elif outcome == "updated":
                events_updated += 1
            elif outcome == "conflict":
                events_updated += 1
                conflicts += 1
            else:
                events_unchanged += 1
        events_total = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        connection.execute(
            """
            UPDATE ingests SET
                finished_at = ?, status = 'committed', rows_seen = ?,
                events_new = ?, events_updated = ?, events_unchanged = ?,
                identity_rejected = ?, conflicts = ?
            WHERE ingest_id = ?
            """,
            (
                datetime.now(UTC).isoformat(),
                len(rows),
                events_new,
                events_updated,
                events_unchanged,
                rejected,
                conflicts,
                ingest_id,
            ),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise ArchiveWriteError from None
    return {
        "conflicts": conflicts,
        "events_new": events_new,
        "events_total": events_total,
        "events_unchanged": events_unchanged,
        "events_updated": events_updated,
        "identity_rejected": rejected,
        "rows_seen": len(rows),
        "tombstones": tombstones,
    }


def _upsert_event(
    connection: sqlite3.Connection,
    archive_root: Path,
    export_root: Path,
    inventory: dict[str, object],
    row: dict[str, object],
    key: tuple[str, int, str],
    ingest_id: str,
    started_at: str,
) -> str:
    record_uuid, message, created_key = key
    existing = connection.execute(
        """
        SELECT * FROM events
        WHERE record_uuid = ? AND message = ? AND created_key = ?
        """,
        key,
    ).fetchone()
    created_raw = float(row["created"]) if isinstance(row.get("created"), (int, float)) else 0.0
    dirname = identity_dirname(record_uuid, message, created_key)
    kind = row.get("kind") if isinstance(row.get("kind"), str) else "unknown"
    deleted_raw = _optional_float(row.get("deleted"))
    mailbox = row.get("mailbox") if isinstance(row.get("mailbox"), int) else None
    missing = row.get("missing_assets") if isinstance(row.get("missing_assets"), list) else []
    objects = _row_objects(export_root, inventory, row)
    conflict = False
    if existing is None:
        connection.execute(
            """
            INSERT INTO events(
                record_uuid, message, created_key, created_raw, created_utc,
                call_uuid, sender, mailbox, duration, filetype, transcript_type,
                modified_raw, deleted_raw, kind, transcript_status, file_set,
                identity_dir, first_ingest_id, last_ingest_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_uuid,
                message,
                created_key,
                created_raw,
                _created_utc(row.get("created")),
                _uuid_text(row.get("call_uuid")),
                row.get("sender") if isinstance(row.get("sender"), str) else None,
                mailbox,
                _optional_float(row.get("duration")),
                row.get("filetype") if isinstance(row.get("filetype"), str) else None,
                row.get("transcript_type") if isinstance(row.get("transcript_type"), str) else None,
                _optional_float(row.get("modified")),
                deleted_raw,
                kind,
                row.get("transcript") if isinstance(row.get("transcript"), str) else None,
                _uuid_text(row.get("file_set")) or record_uuid,
                dirname,
                ingest_id,
                ingest_id,
            ),
        )
        _attach_objects(connection, archive_root, key, objects, ingest_id, keep_existing=False)
        _observe(connection, key, ingest_id, started_at, "created", mailbox, deleted_raw, missing)
        return "new"
    changed = False
    if existing["kind"] != kind or existing["mailbox"] != mailbox:
        changed = True
    became_tombstone = kind == "tombstone" and existing["kind"] != "tombstone"
    if became_tombstone or (existing["deleted_raw"] != deleted_raw and deleted_raw is not None):
        changed = True
        _observe(connection, key, ingest_id, started_at, "deletion", mailbox, deleted_raw, missing)
    elif existing["mailbox"] != mailbox:
        _observe(connection, key, ingest_id, started_at, "mailbox", mailbox, deleted_raw, missing)
    conflict = _attach_objects(
        connection, archive_root, key, objects, ingest_id, keep_existing=True
    )
    if conflict:
        _observe(
            connection, key, ingest_id, started_at, "hash_conflict", mailbox, deleted_raw, missing
        )
        changed = True
    connection.execute(
        """
        UPDATE events SET
            mailbox = ?, deleted_raw = COALESCE(?, deleted_raw), kind = ?,
            transcript_status = COALESCE(?, transcript_status),
            last_ingest_id = ?
        WHERE record_uuid = ? AND message = ? AND created_key = ?
        """,
        (
            mailbox if mailbox is not None else existing["mailbox"],
            deleted_raw,
            "tombstone" if deleted_raw is not None or kind == "tombstone" else existing["kind"],
            row.get("transcript") if isinstance(row.get("transcript"), str) else None,
            ingest_id,
            record_uuid,
            message,
            created_key,
        ),
    )
    if conflict:
        return "conflict"
    if changed:
        _observe(connection, key, ingest_id, started_at, "updated", mailbox, deleted_raw, missing)
        return "updated"
    return "unchanged"


def _row_objects(
    export_root: Path,
    inventory: dict[str, object],
    row: dict[str, object],
) -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    if row.get("kind") != "live_referenced":
        return found
    file_set = _uuid_text(row.get("file_set")) or _uuid_text(row.get("record_uuid"))
    file_sets = inventory.get("copied_file_sets")
    if file_set is not None and isinstance(file_sets, list):
        for item in file_sets:
            if not isinstance(item, dict) or _uuid_text(item.get("record_uuid")) != file_set:
                continue
            files = item.get("files")
            if not isinstance(files, list):
                continue
            for entry in files:
                if not isinstance(entry, dict):
                    continue
                suffix = entry.get("suffix")
                digest = entry.get("sha256")
                size = entry.get("bytes")
                if not isinstance(suffix, str) or not isinstance(digest, str):
                    continue
                role = f"media_{suffix}" if suffix in {"mov", "amr"} else f"sidecar_{suffix}"
                found.append((role, digest, int(size) if isinstance(size, int) else 0))
    index = row.get("index")
    if isinstance(index, int) and not isinstance(index, bool):
        row_dir = export_root / "rows" / str(index)
        for name, role in (
            ("transcript.bplist", "transcript"),
            ("transcript_data.bin", "transcript_data"),
        ):
            path = row_dir / name
            if path.is_file() and not path.is_symlink():
                found.append((role, _file_digest(path), path.stat().st_size))
    return found


def _attach_objects(
    connection: sqlite3.Connection,
    archive_root: Path,
    key: tuple[str, int, str],
    objects: list[tuple[str, str, int]],
    ingest_id: str,
    keep_existing: bool,
) -> bool:
    conflict = False
    record_uuid, message, created_key = key
    for role, digest, size in objects:
        current = connection.execute(
            """
            SELECT sha256 FROM event_objects
            WHERE record_uuid = ? AND message = ? AND created_key = ? AND role = ?
            """,
            (record_uuid, message, created_key, role),
        ).fetchone()
        object_path = archive_root / "objects" / digest
        if not object_path.is_file():
            raise ArchiveWriteError
        connection.execute(
            """
            INSERT OR IGNORE INTO objects(sha256, bytes, first_ingest_id)
            VALUES (?, ?, ?)
            """,
            (digest, size, ingest_id),
        )
        if current is None:
            connection.execute(
                """
                INSERT INTO event_objects(
                    record_uuid, message, created_key, role, sha256, bytes
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (record_uuid, message, created_key, role, digest, size),
            )
            continue
        if current["sha256"] != digest:
            if keep_existing:
                conflict = True
                continue
            raise ArchiveWriteError
    return conflict


def _observe(
    connection: sqlite3.Connection,
    key: tuple[str, int, str],
    ingest_id: str,
    observed_at: str,
    kind: str,
    mailbox: int | None,
    deleted_raw: float | None,
    missing: list[object],
) -> None:
    connection.execute(
        """
        INSERT INTO observations(
            record_uuid, message, created_key, ingest_id, observed_at,
            kind, mailbox, deleted_raw, missing_assets
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            key[0],
            key[1],
            key[2],
            ingest_id,
            observed_at,
            kind,
            mailbox,
            deleted_raw,
            json.dumps(missing, sort_keys=True),
        ),
    )


def _write_event_files(connection: sqlite3.Connection, archive_root: Path) -> None:
    events = connection.execute("SELECT * FROM events").fetchall()
    for event in events:
        event_dir = archive_root / "events" / event["identity_dir"]
        if not event_dir.exists():
            _mkdir_private(event_dir)
        objects = connection.execute(
            """
            SELECT role, sha256, bytes FROM event_objects
            WHERE record_uuid = ? AND message = ? AND created_key = ?
            ORDER BY role
            """,
            (event["record_uuid"], event["message"], event["created_key"]),
        ).fetchall()
        payload = {
            "call_uuid": event["call_uuid"],
            "created_raw": event["created_raw"],
            "created_utc": event["created_utc"],
            "deleted_raw": event["deleted_raw"],
            "duration": event["duration"],
            "file_set": event["file_set"],
            "filetype": event["filetype"],
            "kind": event["kind"],
            "mailbox": event["mailbox"],
            "message": event["message"],
            "modified_raw": event["modified_raw"],
            "objects": [
                {"bytes": item["bytes"], "role": item["role"], "sha256": item["sha256"]}
                for item in objects
            ],
            "record_uuid": event["record_uuid"],
            "sender": event["sender"],
            "transcript": event["transcript_status"],
            "transcript_type": event["transcript_type"],
        }
        _write_json(event_dir / "event.json", payload, exclusive=False)
        transcript = next((item for item in objects if item["role"] == "transcript"), None)
        target = event_dir / "transcript.txt"
        if transcript is None or target.exists():
            continue
        source = archive_root / "objects" / transcript["sha256"]
        try:
            text, _summary = decode_transcript(source)
        except (DecodeUnsupported, DecodeReadError):
            continue
        payload_text = text if text.endswith("\n") else text + "\n"
        _write_bytes(target, payload_text.encode("utf-8"), exclusive=True)


def _write_receipt(
    archive_root: Path,
    ingest_id: str,
    started_at: str,
    inventory: dict[str, object],
    counts: dict[str, object],
) -> None:
    acquired = inventory.get("acquired_at")
    export_version = inventory.get("tool_version")
    payload = {
        "conflicts": counts.get("conflicts"),
        "events_new": counts.get("events_new"),
        "events_total": counts.get("events_total"),
        "events_unchanged": counts.get("events_unchanged"),
        "events_updated": counts.get("events_updated"),
        "export_acquired_at": acquired if isinstance(acquired, str) else None,
        "export_tool_version": export_version if isinstance(export_version, str) else None,
        "identity_rejected": counts.get("identity_rejected"),
        "ingest_id": ingest_id,
        "rows_seen": counts.get("rows_seen"),
        "source_kind": "m2_export",
        "started_at": started_at,
        "tool_version": __version__,
    }
    path = archive_root / "runs" / f"{ingest_id}.json"
    if path.exists():
        return
    _write_json(path, payload, exclusive=True)


def _counts_from_ingest(connection: sqlite3.Connection, ingest_id: str) -> dict[str, object]:
    row = connection.execute("SELECT * FROM ingests WHERE ingest_id = ?", (ingest_id,)).fetchone()
    events_total = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if row is None:
        return {"events_total": events_total}
    return {
        "conflicts": row["conflicts"],
        "events_new": row["events_new"],
        "events_total": events_total,
        "events_unchanged": row["events_unchanged"],
        "events_updated": row["events_updated"],
        "identity_rejected": row["identity_rejected"],
        "rows_seen": row["rows_seen"],
    }


def _write_result(path: Path, payload: dict[str, object]) -> None:
    try:
        expanded = path.expanduser()
        if expanded.exists() and expanded.is_symlink():
            raise ArchiveWriteError
        resolved = _outside_repo(path)
    except ExportWriteError:
        raise ArchiveWriteError from None
    if resolved.exists():
        raise ArchiveWriteError
    _write_json(resolved, payload, exclusive=True)


def _existing_dir(path: Path, error: type[Exception]) -> Path:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        raise error() from None
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise ArchiveWriteError
    if resolved.is_symlink() or not resolved.is_dir():
        raise error()
    return resolved


def _confined(root: Path, *parts: str) -> Path:
    try:
        base = root.resolve()
        candidate = base.joinpath(*parts)
        if candidate.is_symlink():
            raise ArchiveReadError
        resolved = candidate.resolve()
    except ArchiveReadError:
        raise
    except OSError:
        raise ArchiveReadError from None
    if resolved != base and base not in resolved.parents:
        raise ArchiveReadError
    return resolved


def _created_key(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if math.isnan(number):
        return None
    return repr(number)


def _created_utc(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value) + _CORE_DATA_EPOCH, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _uuid_text(value: object) -> str | None:
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _mkdir_private(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, parents=False, exist_ok=True)
        os.chmod(path, 0o700)
    except OSError:
        raise ArchiveWriteError from None


def _file_digest(path: Path) -> str:
    try:
        return _sha256_file(path)
    except ExportReadError:
        raise ArchiveReadError from None


def _copy_private(source: Path, target: Path) -> None:
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with source.open("rb") as incoming, os.fdopen(descriptor, "wb") as outgoing:
            while True:
                chunk = incoming.read(1024 * 1024)
                if not chunk:
                    break
                outgoing.write(chunk)
        os.chmod(target, 0o600)
    except OSError:
        raise ArchiveWriteError from None


def _write_bytes(path: Path, payload: bytes, exclusive: bool) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
        os.chmod(path, 0o600)
    except OSError:
        raise ArchiveWriteError from None


def _write_json(path: Path, payload: dict[str, object], exclusive: bool) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    _write_bytes(path, encoded.encode("utf-8"), exclusive=exclusive)


def _maybe_crash(point: str) -> None:
    if _crash_at == point:
        raise ArchiveCrash(point)


if __name__ == "__main__":
    raise SystemExit(main())
