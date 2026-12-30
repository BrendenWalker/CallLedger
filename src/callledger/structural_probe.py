"""Read-only structural probe for one authorized message store.

Review this file before running it. Run it in a standalone Terminal, not an
IDE agent. Pass both paths yourself; there is no default location.

    python -m callledger.structural_probe --db PATH --assets PATH

Or, from a checkout:

    scripts/structural_probe.sh --db PATH --assets PATH

Stdout is aggregate JSON unless --output names a file outside this
repository. The summary contains lengths, format classes, basename match
counts, UUID-shape counts, sidecar match counts, keyed-archive key types,
epoch buckets, deletion crosses, media-presence groups, opaque
transcript-data structure, and shared record-UUID pair stats. Duration is
bucketed. File type and transcript type are short codes or null. The
process does not decode media references or emit transcript-data bytes.

Optional --asset, --ui-time, and --ui-duration add a selected-file check.
That check reports size, sibling suffixes, cache and reference hits, and
whether any row matches the Phone minute and duration. It does not print
the UUID, path, or transcript text. The summary also counts asset filenames
that equal ZRECORDUUID.

Afterward, compare one message in Phone on your own. Check whether a Core
Data timestamp matches the on-screen time, and whether a playable deleted
message has a row with a reference. Return the JSON and those two answers.
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import json
import lzma
import math
import os
import plistlib
import re
import sqlite3
import sys
import uuid
import zlib
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

MAX_PLIST_BYTES = 1_048_576
MAX_OPAQUE_BYTES = 1_048_576
MAX_DECOMPRESSED_BYTES = 1_048_576
MAX_CACHE_BYTES = 16_777_216
CACHE_NAME = "assetFile.cache"
UUID_SCAN_BYTES = 512
REFERENCE_WIDTH = 64
RAW_UUID_AT = 12
TEXT_UUID_AT = 28
TEXT_SEPARATORS = (36, 41, 46, 51)
_UUID_VERSIONS = frozenset("12345678")
_UUID_VARIANTS = frozenset("89ab")
ASSET_SUFFIXES = frozenset({"mov", "amr", "plist", "transcript"})
REQUIRED_COLUMNS = frozenset(
    {
        "ZDATECREATED",
        "ZDATEDELETED",
        "ZDATEMODIFIED",
        "ZMAILBOXTYPE",
        "ZCALLUUID",
        "ZCONVERSATIONID",
        "ZMESSAGEFILE",
        "ZMESSAGETYPE",
        "ZRECORDUUID",
        "ZREMINDERUUID",
        "ZTRANSCRIPT",
        "ZTRANSCRIPTDATA",
    }
)
TIMESTAMP_COLUMNS = ("ZDATECREATED", "ZDATEDELETED", "ZDATEMODIFIED")
ARCHIVE_KEYS = frozenset({"$archiver", "$objects", "$top"})
SAFE_KEY = re.compile(r"^[A-Za-z0-9_.$+-]{1,64}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")
UUID_TEXT = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NIL_HEX = "0" * 32
_HEX_CHARS = frozenset(b"0123456789abcdefABCDEF")
_CORE_DATA_EPOCH = 978_307_200
_WINDOW_START = datetime(2020, 1, 1, tzinfo=UTC).timestamp()
_WINDOW_END = datetime(2031, 1, 1, tzinfo=UTC).timestamp()
_EPOCH_LABELS = ("null", "unreadable", "core_data", "unix", "both", "outside")
_PLIST_KINDS = (
    "null",
    "unexpected_storage",
    "oversize",
    "non_plist",
    "keyed_archive_inert",
    "plain_dict",
    "unsupported_toplevel",
    "plist_error",
)
_STRING_BUCKETS = ("0", "1-16", "17-64", "65-256", "257+")
_MAX_KEY_PATHS = 32
_MAX_DEPTH = 4
_MAX_ARRAY = 20

_READ_FAILED = "Probe failed. Database or assets could not be read."
_SCHEMA_FAILED = "Unsupported schema."
_WRITE_FAILED = "Probe failed. Summary file could not be written outside the repository."
_ARGS_FAILED = "Probe failed. Selected-asset arguments are incomplete."
_UI_TIME_FORMAT = "%Y-%m-%d %H:%M"
_DURATION_SLACK = 1.0
_SHORT_DURATION = 3.0
_SAFE_TYPE = re.compile(r"^[A-Za-z0-9._+-]{1,32}$")
_MEDIA_COLUMNS = ("ZDURATION", "ZFILETYPE", "ZTRANSCRIPTTYPE")


class ProbeReadError(Exception):
    """The database or asset directory could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class UnsupportedSchema(Exception):
    """The store does not have the observed message-table columns."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class UnsupportedReference(Exception):
    """A media reference cannot be resolved until its encoding is identified."""


class ProbeWriteError(Exception):
    """The summary could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


def decode_reference(blob: bytes) -> None:
    """Reject every blob. This probe classifies references and does not resolve them."""
    if not isinstance(blob, bytes):
        raise UnsupportedReference
    raise UnsupportedReference


def classify_magic(blob: bytes) -> str:
    if blob.startswith(b"bplist00"):
        return "bplist"
    if blob.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if len(blob) >= 12 and blob[4:8] == b"ftyp":
        return "quicktime"
    if blob.startswith((b"#!AMR\n", b"#!AMR-WB\n")):
        return "amr"
    if blob.startswith(b"<?xml"):
        return "xml"
    return "opaque"


def classify_opaque(blob: bytes) -> dict[str, object]:
    """Classify one opaque blob. Bytes and decoded text stay out of the result."""
    compressed = _compression_kind(blob)
    inner = None
    if compressed is not None:
        inner_magic = _decompress_magic(blob, compressed)
        inner = inner_magic
    return {
        "compression": compressed or "none",
        "entropy": _entropy_bucket(blob),
        "inner_magic": inner,
        "magic": classify_magic(blob),
        "prefix4": blob[:4].hex() if blob else "",
        "printable": _printable_bucket(blob),
        "utf8": _utf8_status(blob),
    }


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open a read-only connection that still sees a live WAL.

    ``immutable=1`` is intentionally absent. On a WAL database it can return
    an empty or stale file, which would make these counts wrong.
    """
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
        connection.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        raise ProbeReadError from None
    return connection


def index_asset_suffixes(root: Path) -> dict[bytes, set[str]]:
    """Map asset UUID bytes to file suffixes. The map is not written to the summary."""
    suffixes: dict[bytes, set[str]] = {}
    try:
        if not root.is_dir():
            raise ProbeReadError
        stack = [root]
        while stack:
            current = stack.pop()
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    suffix = Path(entry.name).suffix.lower().lstrip(".")
                    if suffix not in ASSET_SUFFIXES:
                        continue
                    stem = Path(entry.name).stem.lower()
                    if UUID_TEXT.fullmatch(stem):
                        suffixes.setdefault(uuid.UUID(stem).bytes, set()).add(suffix)
                    elif HEX32.fullmatch(stem):
                        suffixes.setdefault(uuid.UUID(hex=stem).bytes, set()).add(suffix)
        return suffixes
    except ProbeReadError:
        raise
    except OSError:
        raise ProbeReadError from None


def index_asset_names(root: Path) -> tuple[set[str], int]:
    """Collect UUID-shaped media basenames. The count is files indexed, not a name list."""
    try:
        if not root.is_dir():
            raise ProbeReadError
        names: set[str] = set()
        indexed = 0
        stack = [root]
        while stack:
            current = stack.pop()
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    suffix = Path(entry.name).suffix.lower().lstrip(".")
                    if suffix not in ASSET_SUFFIXES:
                        continue
                    stem = Path(entry.name).stem.lower()
                    compact = stem.replace("-", "")
                    if HEX32.fullmatch(stem) or UUID_TEXT.fullmatch(stem):
                        indexed += 1
                        names.add(stem)
                        names.add(compact)
        return names, indexed
    except ProbeReadError:
        raise
    except OSError:
        raise ProbeReadError from None


def basename_hit_offsets(blob: bytes, names: set[str]) -> dict[str, set[int]]:
    """Return matching offsets. Empty when the slice is nil or not a known basename."""
    scanned = blob[:UUID_SCAN_BYTES]
    hits = {"raw_be": set(), "raw_le": set(), "hex": set()}
    for offset in _uuid_offsets(scanned):
        chunk = scanned[offset : offset + 16]
        if chunk == b"\x00" * 16:
            continue
        candidates = {
            "raw_be": uuid.UUID(bytes=chunk),
            "raw_le": uuid.UUID(bytes_le=chunk),
        }
        for label, value in candidates.items():
            if value.hex == NIL_HEX:
                continue
            if value.hex in names or str(value) in names:
                hits[label].add(offset)
    hits["hex"].update(_hex_text_offsets(scanned, names))
    return hits


def row_uuid_hit_offsets(blob: bytes, target: object) -> dict[str, set[int]]:
    """Match 16-byte windows to one same-row UUID. Returns offsets only."""
    hits = {"exact": set(), "bytes_le": set()}
    if not isinstance(target, bytes) or len(target) != 16 or target == b"\x00" * 16:
        return hits
    swapped = uuid.UUID(bytes=target).bytes_le
    scanned = blob[:UUID_SCAN_BYTES]
    for offset in _uuid_offsets(scanned):
        chunk = scanned[offset : offset + 16]
        if chunk == target:
            hits["exact"].add(offset)
        if chunk == swapped:
            hits["bytes_le"].add(offset)
    return hits


def reference_pattern(
    blob: bytes,
    names: set[str],
    record_uuid: object,
    call_uuid: object,
    conversation_uuid: object = None,
    reminder_uuid: object = None,
) -> dict[str, bool]:
    """Classify one reference. Booleans only; the UUID text is not returned."""
    found = {
        "measured": len(blob) == REFERENCE_WIDTH,
        "separators_hyphen": False,
        "text_uuid_shape": False,
        "text_uuid_rfc": False,
        "text_lower": False,
        "text_upper": False,
        "text_mixed": False,
        "text_matches_asset": False,
        "text_matches_record": False,
        "text_matches_call": False,
        "text_matches_conversation": False,
        "text_matches_reminder": False,
        "raw_uuid_rfc": False,
        "raw_equals_tail": False,
        "raw_equals_tail_le": False,
        "raw_matches_conversation": False,
        "raw_matches_reminder": False,
    }
    if len(blob) != REFERENCE_WIDTH:
        return found
    found["separators_hyphen"] = all(blob[index] == ord("-") for index in TEXT_SEPARATORS)
    raw = blob[RAW_UUID_AT : RAW_UUID_AT + 16]
    found["raw_uuid_rfc"] = _raw_uuid_rfc(raw)
    found["raw_matches_conversation"] = _raw_matches_uuid(raw, conversation_uuid)
    found["raw_matches_reminder"] = _raw_matches_uuid(raw, reminder_uuid)
    tail = blob[TEXT_UUID_AT:REFERENCE_WIDTH]
    try:
        text = tail.decode("ascii")
    except UnicodeDecodeError:
        return found
    lowered = text.lower()
    if UUID_TEXT.fullmatch(lowered) is None:
        return found
    found["text_uuid_shape"] = True
    if lowered[14] in _UUID_VERSIONS and lowered[19] in _UUID_VARIANTS:
        found["text_uuid_rfc"] = True
    letters = [char for char in text if char.isalpha()]
    if letters and all(char.islower() for char in letters):
        found["text_lower"] = True
    elif letters and all(char.isupper() for char in letters):
        found["text_upper"] = True
    elif letters:
        found["text_mixed"] = True
    compact = lowered.replace("-", "")
    if lowered in names or compact in names:
        found["text_matches_asset"] = True
    if _text_matches_uuid(lowered, compact, record_uuid):
        found["text_matches_record"] = True
    if _text_matches_uuid(lowered, compact, call_uuid):
        found["text_matches_call"] = True
    if _text_matches_uuid(lowered, compact, conversation_uuid):
        found["text_matches_conversation"] = True
    if _text_matches_uuid(lowered, compact, reminder_uuid):
        found["text_matches_reminder"] = True
    parsed = uuid.UUID(lowered)
    found["raw_equals_tail"] = raw == parsed.bytes
    found["raw_equals_tail_le"] = raw == parsed.bytes_le
    return found


def inspect_plist(blob: bytes) -> dict[str, object]:
    if len(blob) > MAX_PLIST_BYTES:
        return {"kind": "oversize"}
    if not blob.startswith(b"bplist00"):
        return {"kind": "non_plist"}
    try:
        value = plistlib.loads(blob)
    except (
        plistlib.InvalidFileException,
        OverflowError,
        RecursionError,
        MemoryError,
        ValueError,
        TypeError,
    ):
        return {"kind": "plist_error"}
    if isinstance(value, dict) and ARCHIVE_KEYS.intersection(value):
        key_types: dict[str, str] = {}
        unsafe = 0
        for key, child in value.items():
            if not isinstance(key, str) or SAFE_KEY.fullmatch(key) is None:
                unsafe += 1
                continue
            key_types[key] = _value_type(child)
        return {
            "kind": "keyed_archive_inert",
            "key_types": key_types,
            "unsafe_keys": unsafe,
        }
    if not isinstance(value, dict):
        return {"kind": "unsupported_toplevel", "toplevel": _value_type(value)}
    keys: set[str] = set()
    buckets: Counter[str] = Counter()
    unsafe = 0
    truncated = False

    def walk(item: object, prefix: str, depth: int) -> None:
        nonlocal unsafe, truncated
        if depth > _MAX_DEPTH:
            truncated = True
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if len(keys) >= _MAX_KEY_PATHS:
                    truncated = True
                    return
                if not isinstance(key, str) or SAFE_KEY.fullmatch(key) is None:
                    unsafe += 1
                    continue
                path = f"{prefix}.{key}" if prefix else key
                keys.add(path)
                walk(child, path, depth + 1)
            return
        if isinstance(item, list):
            if len(item) > _MAX_ARRAY:
                truncated = True
            for child in item[:_MAX_ARRAY]:
                walk(child, prefix, depth + 1)
            return
        if isinstance(item, str):
            buckets[_string_bucket(len(item))] += 1

    walk(value, "", 1)
    return {
        "kind": "plain_dict",
        "keys": keys,
        "string_buckets": buckets,
        "unsafe_keys": unsafe,
        "truncated": truncated,
    }


def epoch_bucket(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unreadable"
    as_core_data = _WINDOW_START <= (value + _CORE_DATA_EPOCH) < _WINDOW_END
    as_unix = _WINDOW_START <= value < _WINDOW_END
    if as_core_data and as_unix:
        return "both"
    if as_core_data:
        return "core_data"
    if as_unix:
        return "unix"
    return "outside"


def summarize(
    db_path: Path,
    assets_path: Path,
    asset_path: Path | None = None,
    ui_time: str | None = None,
    ui_duration: float | None = None,
) -> dict[str, object]:
    names, assets_indexed = index_asset_names(assets_path)
    suffixes = index_asset_suffixes(assets_path)
    connection = connect_readonly(db_path)
    try:
        summary, reference_ids = _summarize(connection, names, assets_indexed, suffixes)
        if asset_path is not None:
            if ui_time is None or ui_duration is None:
                raise ProbeReadError
            summary["selected"] = inspect_selected(
                connection, db_path, assets_path, asset_path, ui_time, ui_duration
            )
    except sqlite3.Error:
        raise ProbeReadError from None
    finally:
        connection.close()
    summary["sidecars"] = scan_sidecars(assets_path, db_path.parent, reference_ids, names, suffixes)
    return summary


def inspect_selected(
    connection: sqlite3.Connection,
    db_path: Path,
    assets_path: Path,
    asset_path: Path,
    ui_time: str,
    ui_duration: float,
) -> dict[str, object]:
    """Return sanitized facts for one selected asset. Names and UUID text stay out."""
    target_minute = _parse_ui_minute(ui_time)
    selected = _selected_file(assets_path, asset_path)
    asset_id = selected["uuid_bytes"]
    siblings = _selected_siblings(selected["path"])
    needles = _uuid_needles(asset_id)
    cache_present, in_cache = _selected_cache_hit(db_path.parent / CACHE_NAME, needles)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    if "ZDURATION" not in columns:
        raise UnsupportedSchema
    filetype_sql = "ZFILETYPE" if "ZFILETYPE" in columns else "NULL"
    rows = connection.execute(
        f"""
        SELECT ZMAILBOXTYPE, ZMESSAGETYPE, ZDATECREATED, ZDATEDELETED, ZDURATION,
               ZMESSAGEFILE, ZTRANSCRIPT, ZTRANSCRIPTDATA, ZRECORDUUID, ZCALLUUID,
               ZCONVERSATIONID, ZREMINDERUUID, {filetype_sql}
        FROM ZSTOREDMESSAGE
        """
    ).fetchall()
    reference_hits = 0
    row_uuid_hits = {"record": 0, "call": 0, "conversation": 0, "reminder": 0}
    core_minute = 0
    unix_minute = 0
    core_both = 0
    unix_both = 0
    matched_mailbox: Counter[str] = Counter()
    matched_message: Counter[str] = Counter()
    matched_deleted = 0
    matched_reference = 0
    matched_filetype = 0
    matched_record_be = 0
    matched_record_le = 0
    transcript_kinds: Counter[str] = Counter()
    data_kinds: Counter[str] = Counter()
    suffix = str(selected["suffix"])
    for (
        mailbox,
        message,
        created,
        deleted,
        duration,
        media,
        transcript,
        data,
        record_uuid,
        call_uuid,
        conversation_uuid,
        reminder_uuid,
        filetype,
    ) in rows:
        if isinstance(media, bytes) and any(form in media for form in needles):
            reference_hits += 1
        if _uuid_bytes_equal(record_uuid, asset_id):
            row_uuid_hits["record"] += 1
        if _uuid_bytes_equal(call_uuid, asset_id):
            row_uuid_hits["call"] += 1
        if _uuid_bytes_equal(conversation_uuid, asset_id):
            row_uuid_hits["conversation"] += 1
        if _uuid_bytes_equal(reminder_uuid, asset_id):
            row_uuid_hits["reminder"] += 1
        core_hit = _minute_matches(created, target_minute, core_data=True)
        unix_hit = _minute_matches(created, target_minute, core_data=False)
        duration_hit = _duration_matches(duration, ui_duration)
        if core_hit:
            core_minute += 1
        if unix_hit:
            unix_minute += 1
        if unix_hit and duration_hit:
            unix_both += 1
        if core_hit and duration_hit:
            core_both += 1
            matched_mailbox[str(_raw_code(mailbox))] += 1
            matched_message[str(_raw_code(message))] += 1
            matched_deleted += int(deleted is not None)
            matched_reference += int(_has_bytes(media))
            if isinstance(filetype, str) and filetype.lower().lstrip(".") == suffix:
                matched_filetype += 1
            matched_record_be += int(_uuid_bytes_equal(record_uuid, asset_id))
            matched_record_le += int(_uuid_bytes_equal_le(record_uuid, asset_id))
            transcript_kinds[_blob_kind(transcript)] += 1
            data_kinds[_blob_kind(data)] += 1
    sibling_plist = siblings.pop("plist_shape")
    return {
        "bytes": selected["bytes"],
        "cache_present": cache_present,
        "core_data_minute_and_duration_matches": core_both,
        "core_data_minute_matches": core_minute,
        "in_cache": in_cache,
        "magic": selected["magic"],
        "matched": {
            "deletion_date": matched_deleted,
            "filetype_matches_suffix": matched_filetype,
            "has_reference": matched_reference,
            "mailbox": dict(matched_mailbox),
            "message": dict(matched_message),
            "record_uuid_equals_asset": matched_record_be,
            "record_uuid_equals_asset_le": matched_record_le,
            "rows_sharing_record_uuid": row_uuid_hits["record"] if matched_record_be else 0,
            "transcript_data_kinds": dict(data_kinds),
            "transcript_kinds": dict(transcript_kinds),
        },
        "prefix_matches": selected["prefix_matches"],
        "reference_hits": reference_hits,
        "row_uuid_hits": row_uuid_hits,
        "sibling_plist": sibling_plist,
        "siblings": siblings,
        "suffix": suffix,
        "unix_minute_and_duration_matches": unix_both,
        "unix_minute_matches": unix_minute,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggregate structural probe. Prints JSON counts.")
    parser.add_argument("--db", required=True, help="Path to the message-store SQLite file")
    parser.add_argument("--assets", required=True, help="Path to the Assets directory")
    parser.add_argument(
        "--output",
        help="Write the JSON summary to this path. The path must be outside the repository.",
    )
    parser.add_argument("--asset", help="One selected media file inside --assets")
    parser.add_argument("--ui-time", help="Phone local time as YYYY-MM-DD HH:MM")
    parser.add_argument("--ui-duration", type=float, help="Phone duration in seconds")
    args = parser.parse_args(argv)
    selected = (args.asset, args.ui_time, args.ui_duration)
    if any(value is not None for value in selected) and any(value is None for value in selected):
        print(_ARGS_FAILED, file=sys.stderr)
        return 1
    try:
        summary = summarize(
            Path(args.db),
            Path(args.assets),
            None if args.asset is None else Path(args.asset),
            args.ui_time,
            args.ui_duration,
        )
        if args.output:
            write_summary(Path(args.output), summary)
        else:
            json.dump(summary, sys.stdout, indent=2, sort_keys=True)
            sys.stdout.write("\n")
    except UnsupportedSchema:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except ProbeReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except ProbeWriteError:
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    if args.output:
        print("Wrote summary.")
    return 0


def write_summary(path: Path, summary: dict[str, object]) -> None:
    """Write sanitized JSON outside the repository with mode 0600."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        raise ProbeWriteError from None
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise ProbeWriteError
    if resolved.exists() and resolved.is_symlink():
        raise ProbeWriteError
    try:
        descriptor = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(resolved, 0o600)
    except OSError:
        raise ProbeWriteError from None


def _repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").is_file() and (parent / "pyproject.toml").is_file():
            return parent
    return None


def _summarize(
    connection: sqlite3.Connection,
    names: set[str],
    assets_indexed: int,
    suffixes: dict[bytes, set[str]],
) -> tuple[dict[str, object], set[bytes]]:
    _require_schema(connection)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    media_columns = {name: name in columns for name in _MEDIA_COLUMNS}
    user_version = connection.execute("PRAGMA user_version").fetchone()
    duration_sql = "ZDURATION" if media_columns["ZDURATION"] else "NULL"
    filetype_sql = "ZFILETYPE" if media_columns["ZFILETYPE"] else "NULL"
    transcript_type_sql = "ZTRANSCRIPTTYPE" if media_columns["ZTRANSCRIPTTYPE"] else "NULL"
    rows = connection.execute(
        f"""
        SELECT ZMAILBOXTYPE, ZMESSAGETYPE, ZDATECREATED, ZDATEDELETED, ZDATEMODIFIED,
               ZMESSAGEFILE, ZTRANSCRIPT, ZTRANSCRIPTDATA, ZRECORDUUID, ZCALLUUID,
               ZCONVERSATIONID, ZREMINDERUUID, {duration_sql}, {filetype_sql},
               {transcript_type_sql}
        FROM ZSTOREDMESSAGE
        """
    ).fetchall()
    references = _empty_references()
    transcripts = _empty_plists()
    transcript_data = _empty_plists()
    row_hits = _empty_row_hits()
    shape = _empty_shape()
    patterns = Counter({key: 0 for key in reference_pattern(b"", set(), None, None)})
    reference_ids: set[bytes] = set()
    epochs = {
        column: Counter({label: 0 for label in _EPOCH_LABELS}) for column in TIMESTAMP_COLUMNS
    }
    deletion: Counter[tuple[object, object, bool, bool]] = Counter()
    media_presence: Counter[tuple[object, ...]] = Counter()
    transcript_data_shape = _empty_opaque_shape()
    transcript_presence = Counter(
        {
            "both_null": 0,
            "both_present": 0,
            "data_only": 0,
            "transcript_only": 0,
        }
    )
    asset_ids = _ids_from_names(names)
    record_assets = {
        "asset_uuids": len(asset_ids),
        "asset_uuids_matching_record_be": 0,
        "deleted_rows_matching_asset_be": 0,
        "referenced_rows_matching_asset_be": 0,
        "rows_matching_asset_be": 0,
        "rows_matching_asset_le": 0,
        "rows_with_record_uuid": 0,
        "distinct_record_uuids": 0,
        "matching_uuid_row_counts": {},
        "repeated_record_uuids": {},
        "suffix_sets": {},
    }
    matched_record_ids: set[bytes] = set()
    all_record_ids: set[bytes] = set()
    matching_row_counts: Counter[bytes] = Counter()
    matching_groups: dict[bytes, list[tuple[object, ...]]] = {}
    for (
        mailbox,
        message,
        created,
        deleted,
        modified,
        media,
        transcript,
        data,
        record_uuid,
        call_uuid,
        conversation_uuid,
        reminder_uuid,
        duration,
        filetype,
        transcript_type,
    ) in rows:
        _add_reference(media, names, references)
        _add_row_hits(media, record_uuid, call_uuid, row_hits)
        _add_shape(media, shape)
        _add_pattern(
            media, names, record_uuid, call_uuid, conversation_uuid, reminder_uuid, patterns
        )
        reference_id = _reference_uuid_bytes(media)
        if reference_id is not None:
            reference_ids.add(reference_id)
        _add_plist(transcript, transcripts)
        _add_plist(data, transcript_data)
        _add_opaque(
            data,
            transcript_data_shape,
            record_uuid,
            call_uuid,
            conversation_uuid,
            reminder_uuid,
            reference_id,
            asset_ids,
        )
        transcript_presence[_presence_pair(transcript, data)] += 1
        epochs["ZDATECREATED"][epoch_bucket(created)] += 1
        epochs["ZDATEDELETED"][epoch_bucket(deleted)] += 1
        epochs["ZDATEMODIFIED"][epoch_bucket(modified)] += 1
        deletion[
            (_raw_code(mailbox), _raw_code(message), deleted is not None, _has_bytes(media))
        ] += 1
        has_asset = isinstance(record_uuid, bytes) and record_uuid in asset_ids
        media_presence[
            (
                _raw_code(mailbox),
                _raw_code(message),
                deleted is not None,
                _has_bytes(media),
                has_asset,
                _has_bytes(transcript),
                _has_bytes(data),
                _type_code(filetype, media_columns["ZFILETYPE"]),
                _type_code(transcript_type, media_columns["ZTRANSCRIPTTYPE"]),
                _duration_bucket(duration, media_columns["ZDURATION"]),
                _row_suffix_set(record_uuid, suffixes, asset_ids),
            )
        ] += 1
        if isinstance(record_uuid, bytes) and len(record_uuid) == 16:
            all_record_ids.add(record_uuid)
        _add_record_asset(
            record_uuid,
            media,
            deleted,
            asset_ids,
            record_assets,
            matched_record_ids,
            matching_row_counts,
        )
        if isinstance(record_uuid, bytes) and record_uuid in asset_ids:
            matching_groups.setdefault(record_uuid, []).append(
                (
                    _raw_code(mailbox),
                    _raw_code(message),
                    _has_bytes(media),
                    media if isinstance(media, bytes) else None,
                    reference_id,
                    duration,
                    created,
                    modified,
                    call_uuid if isinstance(call_uuid, bytes) else None,
                    _type_code(filetype, media_columns["ZFILETYPE"]),
                    _has_bytes(transcript),
                    _has_bytes(data),
                )
            )
    record_assets["asset_uuids_matching_record_be"] = len(matched_record_ids)
    record_assets["distinct_record_uuids"] = len(all_record_ids)
    record_assets["matching_uuid_row_counts"] = {
        str(count): total for count, total in sorted(Counter(matching_row_counts.values()).items())
    }
    suffix_sets: Counter[str] = Counter()
    for asset_id in asset_ids:
        label = "+".join(sorted(suffixes.get(asset_id, ()))) or "none"
        suffix_sets[label] += 1
    record_assets["suffix_sets"] = dict(suffix_sets)
    record_assets["repeated_record_uuids"] = _repeated_record_summary(matching_groups, suffixes)
    summary = {
        "schema": "ok",
        "reference_encoding": "unidentified",
        "sqlite_user_version": user_version[0] if user_version else None,
        "records": len(rows),
        "assets_indexed": assets_indexed,
        "message_file": _finish_references(references),
        "basename_hits": _finish_hits(references),
        "row_uuid_hits": _finish_row_hits(row_hits),
        "record_uuid_assets": record_assets,
        "reference_shape": _finish_shape(shape),
        "reference_pattern": dict(patterns),
        "transcript": _finish_plists(transcripts),
        "transcript_data": _finish_plists(transcript_data),
        "transcript_data_shape": _finish_opaque_shape(transcript_data_shape, transcript_presence),
        "epoch_in_2020_2030": {column: dict(epochs[column]) for column in TIMESTAMP_COLUMNS},
        "deletion_cross": [
            {
                "mailbox": mailbox,
                "message": message,
                "deletion_date": has_deletion,
                "has_reference": has_reference,
                "records": count,
            }
            for (mailbox, message, has_deletion, has_reference), count in sorted(
                deletion.items(), key=_deletion_sort
            )
        ],
        "media_presence": _finish_media_presence(media_columns, media_presence),
    }
    return summary, reference_ids


def _parse_ui_minute(ui_time: str) -> tuple[int, int, int, int, int]:
    try:
        parsed = datetime.strptime(ui_time, _UI_TIME_FORMAT)
    except ValueError:
        raise ProbeReadError from None
    return (parsed.year, parsed.month, parsed.day, parsed.hour, parsed.minute)


def _selected_file(assets_path: Path, asset_path: Path) -> dict[str, object]:
    try:
        if asset_path.is_symlink() or not asset_path.is_file():
            raise ProbeReadError
        assets_root = assets_path.expanduser().resolve()
        resolved = asset_path.expanduser().resolve()
        if assets_root not in resolved.parents:
            raise ProbeReadError
        suffix = resolved.suffix.lower().lstrip(".")
        stem = resolved.stem
        if suffix not in ASSET_SUFFIXES or UUID_TEXT.fullmatch(stem.lower()) is None:
            raise ProbeReadError
        parsed = uuid.UUID(stem)
        with resolved.open("rb") as handle:
            header = handle.read(16)
        size = resolved.stat().st_size
    except ProbeReadError:
        raise
    except (OSError, ValueError):
        raise ProbeReadError from None
    compact = parsed.hex
    return {
        "bytes": size,
        "magic": classify_magic(header),
        "path": resolved,
        "prefix_matches": resolved.parent.name.lower() == compact[:2],
        "suffix": suffix,
        "uuid_bytes": parsed.bytes,
    }


def _selected_siblings(path: Path) -> dict[str, object]:
    found = {suffix: False for suffix in sorted(ASSET_SUFFIXES)}
    plist_shape: dict[str, object] = {"present": False}
    try:
        with os.scandir(path.parent) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                sibling = Path(entry.name)
                if sibling.stem.lower() != path.stem.lower():
                    continue
                suffix = sibling.suffix.lower().lstrip(".")
                if suffix not in ASSET_SUFFIXES:
                    continue
                found[suffix] = True
                if suffix == "plist":
                    size = entry.stat(follow_symlinks=False).st_size
                    if size > MAX_PLIST_BYTES:
                        plist_shape = {"present": True, "kind": "oversize"}
                    else:
                        inspected = inspect_plist(Path(entry.path).read_bytes())
                        plist_shape = {
                            "present": True,
                            "kind": inspected["kind"],
                            "key_types": inspected.get("key_types", {}),
                        }
    except OSError:
        raise ProbeReadError from None
    found["plist_shape"] = plist_shape
    return found


def _selected_cache_hit(path: Path, needles: tuple[bytes, ...]) -> tuple[bool, bool]:
    try:
        if path.is_symlink() or not path.is_file():
            return False, False
        size = path.stat().st_size
        if size > MAX_CACHE_BYTES:
            return True, False
        blob = path.read_bytes()
    except OSError:
        raise ProbeReadError from None
    return True, any(form in blob for form in needles)


def _uuid_bytes_equal(value: object, target: bytes) -> bool:
    return isinstance(value, bytes) and value == target


def _uuid_bytes_equal_le(value: object, target: bytes) -> bool:
    return isinstance(value, bytes) and value == uuid.UUID(bytes=target).bytes_le


def _repeated_record_summary(
    groups: dict[bytes, list[tuple[object, ...]]],
    suffixes: dict[bytes, set[str]],
) -> dict[str, object]:
    repeated = [(record_id, rows) for record_id, rows in groups.items() if len(rows) > 1]
    mailbox_sets: Counter[str] = Counter()
    message_sets: Counter[str] = Counter()
    suffix_sets: Counter[str] = Counter()
    filetype_sets: Counter[str] = Counter()
    same_mailbox = 0
    same_message = 0
    all_referenced = 0
    equal_files = 0
    equal_reference_uuids = 0
    same_duration = 0
    same_created = 0
    same_modified = 0
    same_call_uuid = 0
    same_filetype = 0
    both_have_transcript = 0
    both_have_transcript_data = 0
    for record_id, rows in repeated:
        mailboxes = {str(row[0]) for row in rows}
        messages = {str(row[1]) for row in rows}
        filetypes = {str(row[9]) for row in rows}
        suffix_sets["+".join(sorted(suffixes.get(record_id, ()))) or "none"] += 1
        mailbox_sets["+".join(sorted(mailboxes))] += 1
        message_sets["+".join(sorted(messages))] += 1
        filetype_sets["+".join(sorted(filetypes))] += 1
        same_mailbox += int(len(mailboxes) == 1)
        same_message += int(len(messages) == 1)
        all_referenced += int(all(row[2] for row in rows))
        files = {row[3] for row in rows}
        equal_files += int(len(files) == 1 and None not in files)
        reference_ids = {row[4] for row in rows}
        equal_reference_uuids += int(len(reference_ids) == 1 and None not in reference_ids)
        same_duration += int(_all_equal(row[5] for row in rows))
        same_created += int(_all_equal(row[6] for row in rows))
        same_modified += int(_all_equal(row[7] for row in rows))
        same_call_uuid += int(_all_equal(row[8] for row in rows) and rows[0][8] is not None)
        same_filetype += int(len(filetypes) == 1)
        both_have_transcript += int(all(row[10] for row in rows))
        both_have_transcript_data += int(all(row[11] for row in rows))
    return {
        "all_equal_message_file": equal_files,
        "all_equal_reference_uuid": equal_reference_uuids,
        "all_have_reference": all_referenced,
        "all_have_transcript": both_have_transcript,
        "all_have_transcript_data": both_have_transcript_data,
        "all_same_call_uuid": same_call_uuid,
        "all_same_created": same_created,
        "all_same_duration": same_duration,
        "all_same_filetype": same_filetype,
        "all_same_mailbox": same_mailbox,
        "all_same_message": same_message,
        "all_same_modified": same_modified,
        "count": len(repeated),
        "filetype_sets": dict(filetype_sets),
        "mailbox_sets": dict(mailbox_sets),
        "message_sets": dict(message_sets),
        "rows": sum(len(rows) for _record_id, rows in repeated),
        "suffix_sets": dict(suffix_sets),
    }


def _all_equal(values) -> bool:
    items = list(values)
    return bool(items) and all(item == items[0] for item in items)


def _add_record_asset(
    record_uuid: object,
    media: object,
    deleted: object,
    asset_ids: set[bytes],
    acc: dict[str, object],
    matched_record_ids: set[bytes],
    matching_row_counts: Counter[bytes],
) -> None:
    if not isinstance(record_uuid, bytes) or len(record_uuid) != 16:
        return
    acc["rows_with_record_uuid"] = int(acc["rows_with_record_uuid"]) + 1
    if record_uuid in asset_ids:
        acc["rows_matching_asset_be"] = int(acc["rows_matching_asset_be"]) + 1
        matched_record_ids.add(record_uuid)
        matching_row_counts[record_uuid] += 1
        if _has_bytes(media):
            acc["referenced_rows_matching_asset_be"] = (
                int(acc["referenced_rows_matching_asset_be"]) + 1
            )
        if deleted is not None:
            acc["deleted_rows_matching_asset_be"] = int(acc["deleted_rows_matching_asset_be"]) + 1
    try:
        swapped = uuid.UUID(bytes_le=record_uuid).bytes
    except ValueError:
        return
    if swapped in asset_ids:
        acc["rows_matching_asset_le"] = int(acc["rows_matching_asset_le"]) + 1


def _minute_matches(value: object, target: tuple[int, int, int, int, int], core_data: bool) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    unix = float(value) + _CORE_DATA_EPOCH if core_data else float(value)
    try:
        local = datetime.fromtimestamp(unix).astimezone()
    except (OverflowError, OSError, ValueError):
        return False
    return (local.year, local.month, local.day, local.hour, local.minute) == target


def _duration_matches(value: object, expected: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return abs(float(value) - expected) <= _DURATION_SLACK


def _duration_bucket(value: object, present: bool) -> str:
    if not present:
        return "absent"
    if value is None:
        return "null"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unreadable"
    number = float(value)
    if not math.isfinite(number):
        return "unreadable"
    if number < 0:
        return "negative"
    if number == 0:
        return "zero"
    if number <= _SHORT_DURATION:
        return "short_le_3"
    return "longer"


def _type_code(value: object, present: bool) -> str | None:
    if not present:
        return "absent"
    if value is None:
        return None
    if not isinstance(value, str):
        return "other"
    text = value.strip()
    if not text:
        return "empty"
    if _SAFE_TYPE.fullmatch(text) is None:
        return "other"
    return text.lower()


def _row_suffix_set(
    record_uuid: object, suffixes: dict[bytes, set[str]], asset_ids: set[bytes]
) -> str:
    if not isinstance(record_uuid, bytes) or record_uuid not in asset_ids:
        return "none"
    return "+".join(sorted(suffixes.get(record_uuid, ()))) or "none"


def _finish_media_presence(
    columns: dict[str, bool], groups: Counter[tuple[object, ...]]
) -> dict[str, object]:
    rows = [
        {
            "deletion_date": deletion_date,
            "duration": duration,
            "filetype": filetype,
            "has_asset": has_asset,
            "has_reference": has_reference,
            "has_transcript": has_transcript,
            "has_transcript_data": has_transcript_data,
            "mailbox": mailbox,
            "message": message,
            "records": count,
            "suffix_set": suffix_set,
            "transcript_type": transcript_type,
        }
        for (
            mailbox,
            message,
            deletion_date,
            has_reference,
            has_asset,
            has_transcript,
            has_transcript_data,
            filetype,
            transcript_type,
            duration,
            suffix_set,
        ), count in sorted(groups.items(), key=_media_presence_sort)
    ]
    return {
        "columns": columns,
        "focus": {
            "deletion_dated": _focus_counts(rows, lambda row: bool(row["deletion_date"])),
            "live_amr_without_transcript_type": _focus_counts(
                rows,
                lambda row: (
                    not row["deletion_date"]
                    and row["filetype"] == "amr"
                    and row["transcript_type"] is None
                ),
            ),
            "live_without_transcript_type": _focus_counts(
                rows,
                lambda row: not row["deletion_date"] and row["transcript_type"] is None,
            ),
        },
        "groups": rows,
    }


def _focus_counts(rows: list[dict[str, object]], match) -> dict[str, object]:
    selected = [row for row in rows if match(row)]
    duration: Counter[str] = Counter()
    filetype: Counter[str] = Counter()
    transcript_type: Counter[str] = Counter()
    mailbox: Counter[str] = Counter()
    message: Counter[str] = Counter()
    suffix_set: Counter[str] = Counter()
    records = 0
    has_asset = 0
    has_reference = 0
    has_transcript = 0
    has_transcript_data = 0
    for row in selected:
        count = int(row["records"])
        records += count
        duration[str(row["duration"])] += count
        filetype[str(row["filetype"])] += count
        transcript_type[str(row["transcript_type"])] += count
        mailbox[str(row["mailbox"])] += count
        message[str(row["message"])] += count
        suffix_set[str(row["suffix_set"])] += count
        has_asset += count * int(bool(row["has_asset"]))
        has_reference += count * int(bool(row["has_reference"]))
        has_transcript += count * int(bool(row["has_transcript"]))
        has_transcript_data += count * int(bool(row["has_transcript_data"]))
    return {
        "duration": dict(duration),
        "filetype": dict(filetype),
        "has_asset": has_asset,
        "has_reference": has_reference,
        "has_transcript": has_transcript,
        "has_transcript_data": has_transcript_data,
        "mailbox": dict(mailbox),
        "message": dict(message),
        "records": records,
        "suffix_set": dict(suffix_set),
        "transcript_type": dict(transcript_type),
    }


def _blob_kind(value: object) -> str:
    if value is None:
        return "null"
    if not isinstance(value, bytes):
        return "unexpected_storage"
    return str(inspect_plist(value)["kind"])


def scan_sidecars(
    assets_path: Path,
    store_root: Path,
    reference_ids: set[bytes],
    names: set[str],
    suffixes: dict[bytes, set[str]],
) -> dict[str, object]:
    """Count sidecar shapes and UUID hits. Names and values stay out."""
    needles = {reference_id: _uuid_needles(reference_id) for reference_id in reference_ids}
    asset_needles = {asset_id: _uuid_needles(asset_id) for asset_id in _ids_from_names(names)}
    plists = _empty_sidecar_plists()
    plist_hits: set[bytes] = set()
    asset_hits: set[bytes] = set()
    try:
        for blob in _iter_plist_blobs(assets_path, plists):
            _note_plist_shape(blob, plists)
            matched = _matched_references(blob, needles)
            if matched:
                plists["files_with_reference_uuid"] += 1
                plist_hits.update(matched)
            asset_matched = _matched_references(blob, asset_needles)
            if asset_matched:
                plists["files_with_asset_uuid"] += 1
                asset_hits.update(asset_matched)
    except OSError:
        raise ProbeReadError from None
    return {
        "asset_plists": _finish_sidecar_plists(plists, len(plist_hits), len(asset_hits)),
        "asset_file_cache": _scan_cache(store_root / CACHE_NAME, needles, asset_needles, suffixes),
    }


def _reference_uuid_bytes(media: object) -> bytes | None:
    if not isinstance(media, bytes) or len(media) != REFERENCE_WIDTH:
        return None
    try:
        text = media[TEXT_UUID_AT:REFERENCE_WIDTH].decode("ascii").lower()
    except UnicodeDecodeError:
        return None
    if UUID_TEXT.fullmatch(text) is None:
        return None
    return uuid.UUID(text).bytes


def _ids_from_names(names: set[str]) -> set[bytes]:
    found: set[bytes] = set()
    for name in names:
        if UUID_TEXT.fullmatch(name):
            found.add(uuid.UUID(name).bytes)
        elif HEX32.fullmatch(name):
            found.add(uuid.UUID(hex=name).bytes)
    return found


def _uuid_needles(reference_id: bytes) -> tuple[bytes, ...]:
    parsed = uuid.UUID(bytes=reference_id)
    forms = (
        str(parsed),
        str(parsed).upper(),
        parsed.hex,
        parsed.hex.upper(),
    )
    needles = [reference_id, parsed.bytes_le]
    for form in forms:
        needles.append(form.encode("ascii"))
        needles.append(form.encode("utf-16-le"))
        needles.append(form.encode("utf-16-be"))
    return tuple(needles)


def _matched_references(blob: bytes, needles: dict[bytes, tuple[bytes, ...]]) -> set[bytes]:
    return {
        reference_id
        for reference_id, forms in needles.items()
        if any(form in blob for form in forms)
    }


def _empty_sidecar_plists() -> dict[str, object]:
    return {
        "files": 0,
        "oversize": 0,
        "files_with_reference_uuid": 0,
        "files_with_asset_uuid": 0,
        "kinds": Counter(),
        "key_types": {},
        "unsafe_keys": 0,
    }


def _iter_plist_blobs(root: Path, acc: dict[str, object]):
    stack = [root]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if Path(entry.name).suffix.lower() != ".plist":
                    continue
                acc["files"] += 1  # type: ignore[operator]
                size = entry.stat(follow_symlinks=False).st_size
                if size > MAX_PLIST_BYTES:
                    acc["oversize"] += 1  # type: ignore[operator]
                    continue
                yield Path(entry.path).read_bytes()


def _note_plist_shape(blob: bytes, acc: dict[str, object]) -> None:
    inspected = _inspect_sidecar_plist(blob)
    kinds: Counter[str] = acc["kinds"]  # type: ignore[assignment]
    kinds[str(inspected["kind"])] += 1
    key_types: dict[str, Counter[str]] = acc["key_types"]  # type: ignore[assignment]
    for key, type_name in inspected.get("key_types", {}).items():  # type: ignore[union-attr]
        key_types.setdefault(key, Counter())[str(type_name)] += 1
    acc["unsafe_keys"] += int(inspected.get("unsafe_keys", 0))  # type: ignore[arg-type]


def _inspect_sidecar_plist(blob: bytes) -> dict[str, object]:
    if not blob.startswith(b"bplist00") and not blob.lstrip().startswith((b"<?xml", b"<plist")):
        return {"kind": "non_plist"}
    try:
        value = plistlib.loads(blob)
    except (
        plistlib.InvalidFileException,
        OverflowError,
        RecursionError,
        MemoryError,
        ValueError,
        TypeError,
    ):
        return {"kind": "plist_error"}
    if not isinstance(value, dict):
        return {"kind": "unsupported_toplevel", "toplevel": _value_type(value)}
    key_types: dict[str, str] = {}
    unsafe = 0
    for key, child in value.items():
        if not isinstance(key, str) or SAFE_KEY.fullmatch(key) is None:
            unsafe += 1
            continue
        key_types[key] = _value_type(child)
    kind = "keyed_archive_inert" if ARCHIVE_KEYS.intersection(value) else "plain_dict"
    return {"kind": kind, "key_types": key_types, "unsafe_keys": unsafe}


def _finish_sidecar_plists(
    acc: dict[str, object], references_found: int, asset_uuids_found: int
) -> dict[str, object]:
    return {
        "files": acc["files"],
        "oversize": acc["oversize"],
        "files_with_reference_uuid": acc["files_with_reference_uuid"],
        "references_found": references_found,
        "files_with_asset_uuid": acc["files_with_asset_uuid"],
        "asset_uuids_found": asset_uuids_found,
        "kinds": dict(acc["kinds"]),  # type: ignore[arg-type]
        "key_types": {
            key: dict(counts)
            for key, counts in sorted(acc["key_types"].items())  # type: ignore[union-attr]
        },
        "unsafe_keys": acc["unsafe_keys"],
    }


def _scan_cache(
    path: Path,
    needles: dict[bytes, tuple[bytes, ...]],
    asset_needles: dict[bytes, tuple[bytes, ...]],
    suffixes: dict[bytes, set[str]],
) -> dict[str, object]:
    try:
        if path.is_symlink() or not path.is_file():
            return {"present": False}
        size = path.stat().st_size
        if size > MAX_CACHE_BYTES:
            return {"present": True, "bytes": size, "oversize": True}
        blob = path.read_bytes()
    except OSError:
        raise ProbeReadError from None
    matched = _matched_references(blob, needles)
    asset_matched = _matched_references(blob, asset_needles)
    return {
        "present": True,
        "bytes": size,
        "oversize": False,
        "magic": classify_magic(blob),
        "references_found": len(matched),
        "asset_uuids_found": len(asset_matched),
        "asset_uuid_hits_by_suffix": _suffix_hits(asset_matched, suffixes),
        "uuid_strings": _uuid_string_counts(blob),
        "uuid_spacing": _uuid_spacing(blob),
        "fixed_record_sizes": [width for width in range(2, 513) if size % width == 0],
    }


def _suffix_hits(asset_ids: set[bytes], suffixes: dict[bytes, set[str]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for asset_id in asset_ids:
        for suffix in suffixes.get(asset_id, ()):
            counts[suffix] += 1
    return dict(counts)


def _uuid_spacing(blob: bytes) -> dict[str, object]:
    pattern = re.compile(
        rb"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    )
    spans = [(match.start(), match.end()) for match in pattern.finditer(blob)]
    if not spans:
        return {
            "occurrences": 0,
            "prefix_bytes": len(blob),
            "suffix_bytes": 0,
            "distinct_start_gaps": 0,
            "start_gap_histogram": {},
            "truncated": False,
        }
    gaps = Counter(spans[index][0] - spans[index - 1][0] for index in range(1, len(spans)))
    return {
        "occurrences": len(spans),
        "prefix_bytes": spans[0][0],
        "suffix_bytes": len(blob) - spans[-1][1],
        "distinct_start_gaps": len(gaps),
        "start_gap_histogram": _gap_histogram(gaps),
        "between_distinct": _between_distinct(blob, spans),
        "truncated": len(gaps) > 40,
    }


def _between_distinct(blob: bytes, spans: list[tuple[int, int]]) -> dict[str, list[int]]:
    grouped: dict[int, list[bytes]] = {}
    for index in range(1, len(spans)):
        start = spans[index - 1][1]
        end = spans[index][0]
        gap = spans[index][0] - spans[index - 1][0]
        grouped.setdefault(gap, []).append(blob[start:end])
    distinct: dict[str, list[int]] = {}
    for gap, chunks in grouped.items():
        width = min(len(chunk) for chunk in chunks)
        distinct[str(gap)] = [len({chunk[offset] for chunk in chunks}) for offset in range(width)]
    return distinct


def _gap_histogram(gaps: Counter[int]) -> dict[str, int]:
    if len(gaps) <= 40:
        items = sorted(gaps.items())
    else:
        items = gaps.most_common(10)
    return {str(gap): count for gap, count in items}


def _uuid_string_counts(blob: bytes) -> dict[str, int]:
    pattern = re.compile(
        rb"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    )
    ascii_hits = [match.group().decode("ascii").lower() for match in pattern.finditer(blob)]
    utf16_hits: list[str] = []
    for encoding in ("utf-16-le", "utf-16-be"):
        text = blob.decode(encoding, errors="ignore")
        utf16_hits.extend(
            match.group().lower() for match in re.finditer(UUID_TEXT.pattern[1:-1], text)
        )
    return {
        "ascii": len(ascii_hits),
        "ascii_unique": len(set(ascii_hits)),
        "utf16": len(utf16_hits),
        "utf16_unique": len(set(utf16_hits)),
    }


def _empty_opaque_shape() -> dict[str, object]:
    return {
        "asset_uuid_hits": 0,
        "call_uuid_hits": 0,
        "compression": Counter(),
        "conversation_uuid_hits": 0,
        "entropy": Counter(),
        "inner_magic": Counter(),
        "magic": Counter(),
        "oversize": 0,
        "prefix4": Counter(),
        "printable": Counter(),
        "record_uuid_hits": 0,
        "reference_uuid_hits": 0,
        "reminder_uuid_hits": 0,
        "rows": 0,
        "unexpected_storage": 0,
        "utf8": Counter(),
    }


def _add_opaque(
    value: object,
    acc: dict[str, object],
    record_uuid: object,
    call_uuid: object,
    conversation_uuid: object,
    reminder_uuid: object,
    reference_id: bytes | None,
    asset_ids: set[bytes],
) -> None:
    if value is None:
        return
    if not isinstance(value, bytes):
        acc["unexpected_storage"] += 1  # type: ignore[operator]
        return
    acc["rows"] += 1  # type: ignore[operator]
    if len(value) > MAX_OPAQUE_BYTES:
        acc["oversize"] += 1  # type: ignore[operator]
        return
    classified = classify_opaque(value)
    for key in ("compression", "entropy", "magic", "printable", "utf8"):
        bucket: Counter[str] = acc[key]  # type: ignore[assignment]
        bucket[str(classified[key])] += 1
    prefix: Counter[str] = acc["prefix4"]  # type: ignore[assignment]
    prefix[str(classified["prefix4"])] += 1
    if classified["inner_magic"] is not None:
        inner: Counter[str] = acc["inner_magic"]  # type: ignore[assignment]
        inner[str(classified["inner_magic"])] += 1
    acc["record_uuid_hits"] += int(_blob_has_uuid(value, record_uuid))  # type: ignore[operator]
    acc["call_uuid_hits"] += int(_blob_has_uuid(value, call_uuid))  # type: ignore[operator]
    acc["conversation_uuid_hits"] += int(_blob_has_uuid(value, conversation_uuid))  # type: ignore[operator]
    acc["reminder_uuid_hits"] += int(_blob_has_uuid(value, reminder_uuid))  # type: ignore[operator]
    acc["reference_uuid_hits"] += int(_blob_has_uuid(value, reference_id))  # type: ignore[operator]
    acc["asset_uuid_hits"] += int(any(_blob_has_uuid(value, asset_id) for asset_id in asset_ids))  # type: ignore[operator]


def _finish_opaque_shape(acc: dict[str, object], presence: Counter[str]) -> dict[str, object]:
    prefixes: Counter[str] = acc["prefix4"]  # type: ignore[assignment]
    return {
        "asset_uuid_hits": acc["asset_uuid_hits"],
        "call_uuid_hits": acc["call_uuid_hits"],
        "compression": dict(acc["compression"]),  # type: ignore[arg-type]
        "conversation_uuid_hits": acc["conversation_uuid_hits"],
        "distinct_prefix4": len(prefixes),
        "entropy": dict(acc["entropy"]),  # type: ignore[arg-type]
        "inner_magic": dict(acc["inner_magic"]),  # type: ignore[arg-type]
        "magic": dict(acc["magic"]),  # type: ignore[arg-type]
        "oversize": acc["oversize"],
        "presence": dict(presence),
        "printable": dict(acc["printable"]),  # type: ignore[arg-type]
        "record_uuid_hits": acc["record_uuid_hits"],
        "reference_uuid_hits": acc["reference_uuid_hits"],
        "reminder_uuid_hits": acc["reminder_uuid_hits"],
        "rows": acc["rows"],
        "unexpected_storage": acc["unexpected_storage"],
        "utf8": dict(acc["utf8"]),  # type: ignore[arg-type]
    }


def _presence_pair(transcript: object, data: object) -> str:
    has_transcript = _has_bytes(transcript)
    has_data = _has_bytes(data)
    if has_transcript and has_data:
        return "both_present"
    if has_transcript:
        return "transcript_only"
    if has_data:
        return "data_only"
    return "both_null"


def _compression_kind(blob: bytes) -> str | None:
    if blob.startswith(b"\x1f\x8b"):
        return "gzip"
    if blob.startswith((b"\x78\x01", b"\x78\x9c", b"\x78\xda")):
        return "zlib"
    if blob.startswith(b"BZh"):
        return "bz2"
    if blob.startswith(b"\xfd7zXZ\x00"):
        return "lzma"
    return None


def _decompress_magic(blob: bytes, kind: str) -> str:
    try:
        if kind == "gzip":
            decoded = gzip.decompress(blob)
        elif kind == "zlib":
            decoded = zlib.decompress(blob)
        elif kind == "bz2":
            decoded = bz2.decompress(blob)
        elif kind == "lzma":
            decoded = lzma.decompress(blob)
        else:
            return "unsupported"
    except (OSError, EOFError, lzma.LZMAError, zlib.error):
        return "decompress_error"
    if len(decoded) > MAX_DECOMPRESSED_BYTES:
        return "oversize"
    return classify_magic(decoded)


def _entropy_bucket(blob: bytes) -> str:
    if not blob:
        return "empty"
    counts = Counter(blob)
    entropy = -sum((count / len(blob)) * math.log2(count / len(blob)) for count in counts.values())
    if entropy < 3:
        return "low"
    if entropy < 6:
        return "medium"
    return "high"


def _printable_bucket(blob: bytes) -> str:
    if not blob:
        return "empty"
    printable = sum(32 <= byte <= 126 or byte in (9, 10, 13) for byte in blob)
    ratio = printable / len(blob)
    if ratio < 0.3:
        return "low"
    if ratio < 0.8:
        return "medium"
    return "high"


def _utf8_status(blob: bytes) -> str:
    try:
        blob.decode("utf-8")
    except UnicodeDecodeError:
        return "no"
    return "yes"


def _blob_has_uuid(blob: bytes, value: object) -> bool:
    if not isinstance(value, bytes) or len(value) != 16 or value == b"\x00" * 16:
        return False
    return any(form in blob for form in _uuid_needles(value))


def _require_schema(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(ZSTOREDMESSAGE)").fetchall()}
    if not REQUIRED_COLUMNS <= columns:
        raise UnsupportedSchema


def _empty_references() -> dict[str, object]:
    return {
        "lengths": Counter(),
        "magic": Counter(),
        "unexpected_storage": 0,
        "scan_capped": 0,
        "raw_be": Counter(),
        "raw_le": Counter(),
        "hex": Counter(),
    }


def _add_reference(value: object, names: set[str], acc: dict[str, object]) -> None:
    if value is None:
        acc["lengths"]["null"] += 1  # type: ignore[index]
        return
    if not isinstance(value, bytes):
        acc["unexpected_storage"] += 1  # type: ignore[operator]
        return
    lengths: Counter[str] = acc["lengths"]  # type: ignore[assignment]
    magic: Counter[str] = acc["magic"]  # type: ignore[assignment]
    lengths[str(len(value))] += 1
    magic[classify_magic(value)] += 1
    if len(value) > UUID_SCAN_BYTES:
        acc["scan_capped"] += 1  # type: ignore[operator]
    hits = basename_hit_offsets(value, names)
    for label in ("raw_be", "raw_le"):
        bucket: Counter[str] = acc[label]  # type: ignore[assignment]
        for offset in hits[label]:
            bucket[str(offset)] += 1
    hex_hits: Counter[str] = acc["hex"]  # type: ignore[assignment]
    for offset in hits["hex"]:
        hex_hits[str(offset)] += 1


def _finish_references(acc: dict[str, object]) -> dict[str, object]:
    return {
        "by_length": dict(acc["lengths"]),  # type: ignore[arg-type]
        "magic": dict(acc["magic"]),  # type: ignore[arg-type]
        "unexpected_storage": acc["unexpected_storage"],
        "uuid_scan_capped": acc["scan_capped"],
    }


def _finish_hits(acc: dict[str, object]) -> dict[str, object]:
    return {
        "raw_be": _offset_counts(acc["raw_be"]),
        "raw_le": _offset_counts(acc["raw_le"]),
        "hex": dict(acc["hex"]),  # type: ignore[arg-type]
    }


def _empty_row_hits() -> dict[str, object]:
    return {
        "record_exact": Counter(),
        "record_bytes_le": Counter(),
        "call_exact": Counter(),
        "call_bytes_le": Counter(),
        "rows_with_record_match": 0,
        "rows_with_call_match": 0,
        "uuid_unreadable": 0,
    }


def _add_row_hits(
    media: object, record_uuid: object, call_uuid: object, acc: dict[str, object]
) -> None:
    if not isinstance(media, bytes):
        return
    if any(value is not None and not _uuid_bytes(value) for value in (record_uuid, call_uuid)):
        acc["uuid_unreadable"] += 1  # type: ignore[operator]
    record = row_uuid_hit_offsets(media, record_uuid)
    call = row_uuid_hit_offsets(media, call_uuid)
    _count_offsets(acc["record_exact"], record["exact"])
    _count_offsets(acc["record_bytes_le"], record["bytes_le"])
    _count_offsets(acc["call_exact"], call["exact"])
    _count_offsets(acc["call_bytes_le"], call["bytes_le"])
    if record["exact"] or record["bytes_le"]:
        acc["rows_with_record_match"] += 1  # type: ignore[operator]
    if call["exact"] or call["bytes_le"]:
        acc["rows_with_call_match"] += 1  # type: ignore[operator]


def _finish_row_hits(acc: dict[str, object]) -> dict[str, object]:
    return {
        "record_exact": _offset_counts(acc["record_exact"]),
        "record_bytes_le": _offset_counts(acc["record_bytes_le"]),
        "call_exact": _offset_counts(acc["call_exact"]),
        "call_bytes_le": _offset_counts(acc["call_bytes_le"]),
        "rows_with_record_match": acc["rows_with_record_match"],
        "rows_with_call_match": acc["rows_with_call_match"],
        "uuid_unreadable": acc["uuid_unreadable"],
    }


def _empty_shape() -> dict[str, object]:
    return {
        "blobs": [],
        "measured": 0,
    }


def _add_shape(media: object, acc: dict[str, object]) -> None:
    if isinstance(media, bytes) and len(media) == REFERENCE_WIDTH:
        blobs: list[bytes] = acc["blobs"]  # type: ignore[assignment]
        blobs.append(media)
        acc["measured"] += 1  # type: ignore[operator]


def _finish_shape(acc: dict[str, object]) -> dict[str, object]:
    blobs: list[bytes] = acc["blobs"]  # type: ignore[assignment]
    distinct = [0] * REFERENCE_WIDTH
    if blobs:
        distinct = [len({blob[index] for blob in blobs}) for index in range(REFERENCE_WIDTH)]
    counts = Counter(blobs)
    return {
        "blobs_measured": acc["measured"],
        "distinct_values_per_offset": distinct,
        "distinct_references": len(counts),
        "rows_with_shared_reference": sum(count for count in counts.values() if count > 1),
    }


def _empty_plists() -> dict[str, object]:
    return {
        "kinds": Counter({kind: 0 for kind in _PLIST_KINDS}),
        "lengths": Counter(),
        "keys": set(),
        "buckets": Counter(),
        "unsafe_keys": 0,
        "truncated": False,
        "toplevels": Counter(),
        "magic": Counter(),
        "archive_key_types": {},
    }


def _add_plist(value: object, acc: dict[str, object]) -> None:
    kinds: Counter[str] = acc["kinds"]  # type: ignore[assignment]
    if value is None:
        kinds["null"] += 1
        return
    if not isinstance(value, bytes):
        kinds["unexpected_storage"] += 1
        return
    lengths: Counter[str] = acc["lengths"]  # type: ignore[assignment]
    lengths[str(len(value))] += 1
    magic: Counter[str] = acc["magic"]  # type: ignore[assignment]
    magic[classify_magic(value)] += 1
    inspected = inspect_plist(value)
    kind = str(inspected["kind"])
    kinds[kind] += 1
    if kind == "keyed_archive_inert":
        archive_types: dict[str, Counter[str]] = acc["archive_key_types"]  # type: ignore[assignment]
        for key, type_name in inspected["key_types"].items():  # type: ignore[union-attr]
            archive_types.setdefault(key, Counter())[type_name] += 1
        acc["unsafe_keys"] += inspected["unsafe_keys"]  # type: ignore[operator]
        return
    if kind != "plain_dict":
        if kind == "unsupported_toplevel":
            toplevels: Counter[str] = acc["toplevels"]  # type: ignore[assignment]
            toplevels[str(inspected["toplevel"])] += 1
        return
    keys: set[str] = acc["keys"]  # type: ignore[assignment]
    if len(keys) + len(inspected["keys"]) > _MAX_KEY_PATHS:  # type: ignore[arg-type]
        acc["truncated"] = True
    room = _MAX_KEY_PATHS - len(keys)
    keys.update(sorted(inspected["keys"])[:room])  # type: ignore[arg-type]
    buckets: Counter[str] = acc["buckets"]  # type: ignore[assignment]
    buckets.update(inspected["string_buckets"])  # type: ignore[arg-type]
    acc["unsafe_keys"] += inspected["unsafe_keys"]  # type: ignore[operator]
    acc["truncated"] = bool(acc["truncated"] or inspected["truncated"])


def _finish_plists(acc: dict[str, object]) -> dict[str, object]:
    return {
        "kinds": dict(acc["kinds"]),  # type: ignore[arg-type]
        "length_histogram": dict(acc["lengths"]),  # type: ignore[arg-type]
        "keys": sorted(acc["keys"]),  # type: ignore[arg-type]
        "string_length_buckets": dict(acc["buckets"]),  # type: ignore[arg-type]
        "unsafe_keys": acc["unsafe_keys"],
        "truncated": acc["truncated"],
        "unsupported_toplevels": dict(acc["toplevels"]),  # type: ignore[arg-type]
        "magic": dict(acc["magic"]),  # type: ignore[arg-type]
        "keyed_archive_key_types": {
            key: dict(counts)
            for key, counts in sorted(acc["archive_key_types"].items())  # type: ignore[union-attr]
        },
    }


def _add_pattern(
    media: object,
    names: set[str],
    record_uuid: object,
    call_uuid: object,
    conversation_uuid: object,
    reminder_uuid: object,
    patterns: Counter[str],
) -> None:
    if not isinstance(media, bytes):
        return
    classified = reference_pattern(
        media, names, record_uuid, call_uuid, conversation_uuid, reminder_uuid
    )
    for key, matched in classified.items():
        if matched:
            patterns[key] += 1


def _raw_uuid_rfc(chunk: bytes) -> bool:
    if len(chunk) != 16 or chunk == b"\x00" * 16:
        return False
    version = chunk[6] >> 4
    return 1 <= version <= 8 and (chunk[8] & 0xC0) == 0x80


def _raw_matches_uuid(raw: bytes, value: object) -> bool:
    if len(raw) != 16 or not isinstance(value, bytes) or len(value) != 16 or value == b"\x00" * 16:
        return False
    return raw == value or raw == uuid.UUID(bytes=value).bytes_le


def _text_matches_uuid(lowered: str, compact: str, value: object) -> bool:
    if not isinstance(value, bytes) or len(value) != 16 or value == b"\x00" * 16:
        return False
    for parsed in (uuid.UUID(bytes=value), uuid.UUID(bytes_le=value)):
        if lowered == str(parsed) or compact == parsed.hex:
            return True
    return False


def _uuid_offsets(blob: bytes) -> range:
    if len(blob) < 16:
        return range(0)
    return range(len(blob) - 15)


def _uuid_bytes(value: object) -> bool:
    return isinstance(value, bytes) and len(value) == 16


def _count_offsets(bucket: object, offsets: set[int]) -> None:
    counts: Counter[str] = bucket  # type: ignore[assignment]
    for offset in offsets:
        counts[str(offset)] += 1


def _offset_counts(bucket: object) -> dict[str, int]:
    counts: Counter[str] = bucket  # type: ignore[assignment]
    last = REFERENCE_WIDTH - 16
    for key in counts:
        last = max(last, int(key))
    return {str(offset): counts[str(offset)] for offset in range(last + 1)}


def _hex_text_offsets(blob: bytes, names: set[str]) -> set[int]:
    found: set[int] = set()
    limit = len(blob)
    index = 0
    while index <= limit - 32:
        window = blob[index : index + 32]
        if all(byte in _HEX_CHARS for byte in window):
            text = window.decode("ascii").lower()
            if text != NIL_HEX and text in names:
                found.add(index)
        index += 1
    index = 0
    while index <= limit - 36:
        window = blob[index : index + 36]
        try:
            text = window.decode("ascii").lower()
        except UnicodeDecodeError:
            index += 1
            continue
        compact = text.replace("-", "")
        if UUID_TEXT.fullmatch(text) and compact != NIL_HEX and (text in names or compact in names):
            found.add(index)
        index += 1
    return found


def _string_bucket(length: int) -> str:
    if length <= 0:
        return "0"
    if length <= 16:
        return "1-16"
    if length <= 64:
        return "17-64"
    if length <= 256:
        return "65-256"
    return "257+"


def _value_type(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, plistlib.UID):
        return "uid"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, bytes):
        return "data"
    if isinstance(value, datetime):
        return "date"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "dict"
    return "other"


def _raw_code(value: object) -> int | None | str:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return "other"


def _has_bytes(value: object) -> bool:
    return isinstance(value, bytes) and len(value) > 0


def _deletion_sort(item: tuple[tuple[object, object, bool, bool], int]) -> tuple[object, ...]:
    mailbox, message, has_deletion, has_reference = item[0]
    return (
        mailbox is None,
        str(mailbox),
        message is None,
        str(message),
        has_deletion,
        has_reference,
    )


def _media_presence_sort(item: tuple[tuple[object, ...], int]) -> tuple[object, ...]:
    (
        mailbox,
        message,
        deletion_date,
        has_reference,
        has_asset,
        has_transcript,
        has_transcript_data,
        filetype,
        transcript_type,
        duration,
        suffix_set,
    ) = item[0]
    return (
        mailbox is None,
        str(mailbox),
        message is None,
        str(message),
        deletion_date,
        has_reference,
        has_asset,
        has_transcript,
        has_transcript_data,
        str(filetype),
        str(transcript_type),
        str(duration),
        str(suffix_set),
    )


if __name__ == "__main__":
    raise SystemExit(main())
