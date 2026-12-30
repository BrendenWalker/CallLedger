import hashlib
import json
import plistlib
import sqlite3
import stat
import uuid
from pathlib import Path

import pytest

from callledger import archive
from callledger.archive import (
    ArchiveCrash,
    ArchiveWriteError,
    identity_dirname,
    identity_key,
    ingest_export,
    main,
)
from callledger.bulk_export import export_all

LEAK = "purple-otter-transcript-should-not-appear"
SENDER = "sender-should-not-appear"


def _archive_bytes(text: str = LEAK) -> bytes:
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": ["$null", text],
            "$top": {"root": plistlib.UID(1)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )


def _mov_bytes(tag: bytes = b"synthetic-audio") -> bytes:
    return b"\x00\x00\x00\x14ftypqt  " + tag


def _amr_bytes() -> bytes:
    return b"#!AMR\n" + b"synthetic-amr"


def _write_asset(assets: Path, record: uuid.UUID, suffix: str, payload: bytes) -> Path:
    folder = assets / record.hex[:2].upper()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{str(record).upper()}.{suffix}"
    path.write_bytes(payload)
    return path


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZDURATION REAL,
            ZFILETYPE TEXT,
            ZTRANSCRIPTTYPE TEXT,
            ZFROM TEXT,
            ZCALLUUID BLOB,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB
        )
        """
    )
    return connection


def _insert(
    connection: sqlite3.Connection,
    *,
    mailbox: int,
    message: int,
    deleted: float | None,
    duration: float,
    filetype: str | None,
    transcript_type: str | None,
    media: bytes | None,
    transcript: bytes | None,
    transcript_data: bytes | None,
    record: uuid.UUID,
    created: float = 1000.0,
    call: uuid.UUID | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mailbox,
            message,
            created,
            deleted,
            1001.0,
            duration,
            filetype,
            transcript_type,
            SENDER,
            None if call is None else call.bytes,
            media,
            transcript,
            transcript_data,
            record.bytes,
        ),
    )


def _export_live(
    tmp_path: Path,
    rows: list[dict[str, object]],
    export_name: str = "export",
) -> Path:
    assets = tmp_path / f"{export_name}-assets"
    db_path = tmp_path / f"{export_name}.sqlite"
    connection = _connect(db_path)
    archive_blob = _archive_bytes()
    for row in rows:
        record = row["record"]
        assert isinstance(record, uuid.UUID)
        suffix = str(row["suffix"])
        payload = row["payload"]
        assert isinstance(payload, bytes)
        _write_asset(assets, record, suffix, payload)
        if suffix == "MOV":
            _write_asset(assets, record, "plist", archive_blob)
        extra = row.get("extra_suffix")
        extra_payload = row.get("extra_payload")
        if isinstance(extra, str) and isinstance(extra_payload, bytes):
            _write_asset(assets, record, extra, extra_payload)
        _insert(
            connection,
            mailbox=int(row["mailbox"]),
            message=int(row["message"]),
            deleted=None if row.get("deleted") is None else float(row["deleted"]),
            duration=float(row.get("duration", 12.0)),
            filetype=None if row.get("filetype") is None else str(row["filetype"]),
            transcript_type=(
                None if row.get("transcript_type") is None else str(row["transcript_type"])
            ),
            media=None if row.get("media") is None else bytes(row["media"]),
            transcript=None if row.get("transcript") is False else archive_blob,
            transcript_data=None if row.get("transcript") is False else b"opaque",
            record=record,
            created=float(row.get("created", 1000.0)),
            call=row.get("call") if isinstance(row.get("call"), uuid.UUID) else None,
        )
    connection.commit()
    connection.close()
    output_dir = tmp_path / export_name
    export_all(db_path, assets, output_dir)
    return output_dir


def _event_count(archive_dir: Path) -> int:
    connection = sqlite3.connect(archive_dir / "archive.sqlite")
    try:
        return int(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0])
    finally:
        connection.close()


def _object_hashes(archive_dir: Path) -> set[str]:
    objects = archive_dir / "objects"
    return {path.name for path in objects.iterdir() if path.is_file()}


def test_identical_audio_stays_two_events(tmp_path: Path):
    first = uuid.uuid4()
    second = uuid.uuid4()
    payload = _mov_bytes()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": first,
                "suffix": "MOV",
                "payload": payload,
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            },
            {
                "record": second,
                "suffix": "MOV",
                "payload": payload,
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x22" * 64,
                "created": 1002.0,
            },
        ],
    )
    archive_dir = tmp_path / "archive"
    result = ingest_export(export_dir, archive_dir)
    assert result["status"] == "ok"
    assert result["events_total"] == 2
    assert result["events_new"] == 2
    assert _event_count(archive_dir) == 2
    digest = hashlib.sha256(payload).hexdigest()
    assert digest in _object_hashes(archive_dir)
    assert (archive_dir / "objects" / digest).read_bytes() == payload


def test_shared_record_uuid_stays_two_events(tmp_path: Path):
    record = uuid.uuid4()
    call = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "extra_suffix": "AMR",
                "extra_payload": _amr_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
                "call": call,
            },
            {
                "record": record,
                "suffix": "AMR",
                "payload": _amr_bytes(),
                "mailbox": 2,
                "message": 1,
                "filetype": "AMR",
                "transcript_type": "plist",
                "media": b"\x22" * 64,
                "call": call,
            },
        ],
    )
    archive_dir = tmp_path / "archive"
    result = ingest_export(export_dir, archive_dir)
    assert result["events_total"] == 2
    connection = sqlite3.connect(archive_dir / "archive.sqlite")
    try:
        rows = connection.execute(
            "SELECT message, file_set FROM events ORDER BY message"
        ).fetchall()
        objects = connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
    finally:
        connection.close()
    assert [row[0] for row in rows] == [0, 1]
    assert {row[1] for row in rows} == {str(record)}
    assert objects >= 1
    first_dir = archive_dir / "events" / identity_dirname(str(record), 0, repr(1000.0))
    second_dir = archive_dir / "events" / identity_dirname(str(record), 1, repr(1000.0))
    assert first_dir.is_dir()
    assert second_dir.is_dir()
    assert (first_dir / "transcript.txt").read_text(encoding="utf-8") == LEAK + "\n"


def test_second_ingest_is_idempotent(tmp_path: Path):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    archive_dir = tmp_path / "archive"
    first = ingest_export(export_dir, archive_dir)
    hashes = _object_hashes(archive_dir)
    second = ingest_export(export_dir, archive_dir)
    assert first["events_total"] == 1
    assert second["events_total"] == 1
    assert second["events_new"] == 0
    assert second["events_unchanged"] == 1
    assert second["objects_new"] == 0
    assert _event_count(archive_dir) == 1
    assert _object_hashes(archive_dir) == hashes
    receipts = list((archive_dir / "runs").glob("*.json"))
    assert len(receipts) == 2


def test_identity_collision_and_missing_uuid_are_rejected(tmp_path: Path):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    inventory_path = export_dir / "inventory.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    clone = dict(inventory["rows"][0])
    inventory["rows"].append(clone)
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    archive_dir = tmp_path / "archive"
    collided = ingest_export(export_dir, archive_dir)
    assert collided["identity_rejected"] == 2
    assert collided["events_total"] == 0

    export_dir_b = _export_live(
        tmp_path,
        [
            {
                "record": uuid.uuid4(),
                "suffix": "MOV",
                "payload": _mov_bytes(b"other-audio"),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x33" * 64,
            }
        ],
        export_name="export-b",
    )
    inventory_b = json.loads((export_dir_b / "inventory.json").read_text(encoding="utf-8"))
    inventory_b["rows"][0]["record_uuid"] = None
    (export_dir_b / "inventory.json").write_text(json.dumps(inventory_b), encoding="utf-8")
    missing = ingest_export(export_dir_b, tmp_path / "archive-b")
    assert missing["identity_rejected"] == 1
    assert missing["events_total"] == 0
    assert identity_key(None, 0, 1000.0) is None


def test_tombstone_after_live_keeps_original_bytes(tmp_path: Path):
    record = uuid.uuid4()
    payload = _mov_bytes()
    live_export = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": payload,
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
        export_name="live",
    )
    archive_dir = tmp_path / "archive"
    ingest_export(live_export, archive_dir)
    digest = hashlib.sha256(payload).hexdigest()
    tomb_export = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": payload,
                "mailbox": 2,
                "message": 0,
                "filetype": None,
                "transcript_type": None,
                "media": None,
                "deleted": 2000.0,
                "transcript": False,
            }
        ],
        export_name="tomb",
    )
    result = ingest_export(tomb_export, archive_dir)
    assert result["events_total"] == 1
    assert (archive_dir / "objects" / digest).read_bytes() == payload
    connection = sqlite3.connect(archive_dir / "archive.sqlite")
    try:
        kind = connection.execute("SELECT kind FROM events").fetchone()[0]
        observations = [
            row[0] for row in connection.execute("SELECT kind FROM observations").fetchall()
        ]
    finally:
        connection.close()
    assert kind == "tombstone"
    assert "deletion" in observations


def test_hash_conflict_keeps_original_object(tmp_path: Path):
    record = uuid.uuid4()
    original = _mov_bytes(b"original-audio")
    changed = _mov_bytes(b"changed-audio!")
    first = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": original,
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
        export_name="first",
    )
    archive_dir = tmp_path / "archive"
    ingest_export(first, archive_dir)
    original_digest = hashlib.sha256(original).hexdigest()
    second = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": changed,
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
        export_name="second",
    )
    result = ingest_export(second, archive_dir)
    assert result["conflicts"] == 1
    assert (archive_dir / "objects" / original_digest).read_bytes() == original
    connection = sqlite3.connect(archive_dir / "archive.sqlite")
    try:
        stored = connection.execute(
            "SELECT sha256 FROM event_objects WHERE role = 'media_mov'"
        ).fetchone()[0]
    finally:
        connection.close()
    assert stored == original_digest


def test_crash_after_objects_recovers_without_duplicates(tmp_path: Path):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    archive_dir = tmp_path / "archive"
    archive._crash_at = "after_objects"
    try:
        with pytest.raises(ArchiveCrash):
            ingest_export(export_dir, archive_dir)
    finally:
        archive._crash_at = None
    assert (archive_dir / "staging" / "current.json").is_file()
    result = ingest_export(export_dir, archive_dir)
    assert result["recovered"] is True
    assert result["events_total"] == 1
    assert _event_count(archive_dir) == 1
    assert not (archive_dir / "staging" / "current.json").exists()


def test_crash_after_commit_finishes_receipt(tmp_path: Path):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    archive_dir = tmp_path / "archive"
    archive._crash_at = "after_commit"
    try:
        with pytest.raises(ArchiveCrash):
            ingest_export(export_dir, archive_dir)
    finally:
        archive._crash_at = None
    result = ingest_export(export_dir, archive_dir)
    assert result["recovered"] is True
    assert result["events_total"] == 1
    assert _event_count(archive_dir) == 1
    assert list((archive_dir / "runs").glob("*.json"))


def test_result_and_cli_hide_identifiers(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    result_path = tmp_path / "result.json"
    code = main(
        [
            "--export",
            str(export_dir),
            "--archive",
            str(tmp_path / "archive"),
            "--result",
            str(result_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "Wrote result.\n"
    blob = result_path.read_text(encoding="utf-8") + captured.out + captured.err
    assert record.hex not in blob
    assert str(record) not in blob
    assert LEAK not in blob
    assert SENDER not in blob
    assert str(export_dir) not in blob
    digest = hashlib.sha256(_mov_bytes()).hexdigest()
    assert digest not in blob
    assert stat.S_IMODE(result_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "archive").stat().st_mode) == 0o700


def test_archive_refuses_repo_and_symlink_paths(tmp_path: Path):
    record = uuid.uuid4()
    export_dir = _export_live(
        tmp_path,
        [
            {
                "record": record,
                "suffix": "MOV",
                "payload": _mov_bytes(),
                "mailbox": 2,
                "message": 0,
                "filetype": "MOV",
                "transcript_type": "plist",
                "media": b"\x11" * 64,
            }
        ],
    )
    repo_archive = Path(__file__).resolve().parents[1] / "private-archive"
    with pytest.raises(ArchiveWriteError):
        ingest_export(export_dir, repo_archive)
    assert not repo_archive.exists()
    target = tmp_path / "real-archive"
    target.mkdir()
    link = tmp_path / "archive-link"
    link.symlink_to(target)
    with pytest.raises(ArchiveWriteError):
        ingest_export(export_dir, link)
