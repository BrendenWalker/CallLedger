import hashlib
import json
import plistlib
import sqlite3
import stat
import uuid
from pathlib import Path

import pytest

from callledger.bulk_export import BulkSchemaError, BulkWriteError, export_all, main

LEAK = "purple-otter-transcript-should-not-appear"
SENDER = "sender-should-not-appear"


def _archive(text: str = LEAK) -> bytes:
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": ["$null", text],
            "$top": {"root": plistlib.UID(1)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )


def _unsupported_archive() -> bytes:
    return plistlib.dumps({"not": "a keyed archive"}, fmt=plistlib.FMT_BINARY)


def _vm_archive(text: str = LEAK) -> bytes:
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": [
                "$null",
                {
                    "$class": plistlib.UID(4),
                    "confidence": 0.9,
                    "confidenceRating": 1,
                    "segments": plistlib.UID(3),
                    "transcriptionString": plistlib.UID(2),
                },
                text,
                {"$class": plistlib.UID(5), "NS.objects": []},
                {
                    "$classname": "VMVoicemailTranscript",
                    "$classes": ["VMVoicemailTranscript", "NSObject"],
                },
                {"$classname": "NSArray", "$classes": ["NSArray", "NSObject"]},
            ],
            "$top": {"root": plistlib.UID(1)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )


def _mov_bytes() -> bytes:
    return b"\x00\x00\x00\x14ftypqt  " + b"synthetic-audio"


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
    call: uuid.UUID | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mailbox,
            message,
            1000.0,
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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_bulk_export_copies_live_mailboxes_and_hides_identifiers(tmp_path: Path):
    assets = tmp_path / "Assets"
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    records = []
    archive = _archive()
    for mailbox, message, filetype, suffix, payload in (
        (0, 0, "MOV", "MOV", _mov_bytes()),
        (1, 1, "AMR", "AMR", _amr_bytes()),
        (2, 0, "MOV", "MOV", _mov_bytes()),
    ):
        record = uuid.uuid4()
        records.append(record)
        _write_asset(assets, record, suffix, payload)
        if suffix == "MOV":
            _write_asset(assets, record, "plist", archive)
        transcript = None if mailbox == 1 else archive
        data = None if mailbox == 1 else b"raw-transcript-bytes"
        _insert(
            connection,
            mailbox=mailbox,
            message=message,
            deleted=None,
            duration=4.0 if mailbox == 1 else 12.0,
            filetype=filetype,
            transcript_type=None if mailbox == 1 else "plist",
            media=b"\x11" * 64,
            transcript=transcript,
            transcript_data=data,
            record=record,
        )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    rendered = json.dumps(result, sort_keys=True)
    assert result["status"] == "ok"
    assert result["hash_match"] is True
    assert result["rows_total"] == 3
    assert result["live_referenced"] == 3
    assert result["copied_file_sets"] == 3
    assert result["mailbox"] == {"0": 1, "1": 1, "2": 1}
    assert result["transcripts"] == {"absent": 1, "decoded": 2, "failed": 0}
    assert LEAK not in rendered
    assert SENDER not in rendered
    for record in records:
        assert record.hex not in rendered
        assert str(record) not in rendered
    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700
    inventory = json.loads((output_dir / "inventory.json").read_text(encoding="utf-8"))
    assert len(inventory["rows"]) == 3
    decoded = list((output_dir / "rows").glob("*/transcript.txt"))
    assert len(decoded) == 2
    assert all(path.read_text(encoding="utf-8") == LEAK + "\n" for path in decoded)
    no_transcript = [row for row in inventory["rows"] if row["transcript"] == "no_transcript"]
    assert len(no_transcript) == 1
    assert no_transcript[0]["mailbox"] == 1


def test_bulk_export_shares_one_file_set_across_two_rows(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    call = uuid.uuid4()
    archive = _archive()
    mov = _write_asset(assets, record, "MOV", _mov_bytes())
    amr = _write_asset(assets, record, "AMR", _amr_bytes())
    plist = _write_asset(assets, record, "plist", archive)
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    for message, filetype, media in ((0, "MOV", b"\x11" * 64), (1, "AMR", b"\x22" * 64)):
        _insert(
            connection,
            mailbox=2,
            message=message,
            deleted=None,
            duration=12.0 if message == 0 else 8.0,
            filetype=filetype,
            transcript_type="plist",
            media=media,
            transcript=archive,
            transcript_data=b"opaque",
            record=record,
            call=call,
        )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    assert result["status"] == "ok"
    assert result["live_referenced"] == 2
    assert result["copied_file_sets"] == 1
    assert result["copied_files"] == 3
    assert result["shared_record_uuid_groups"] == 1
    copied = output_dir / "files" / str(record)
    assert (copied / f"{record}.mov").read_bytes() == mov.read_bytes()
    assert (copied / f"{record}.amr").read_bytes() == amr.read_bytes()
    assert (copied / f"{record}.plist").read_bytes() == plist.read_bytes()
    inventory = json.loads((output_dir / "inventory.json").read_text(encoding="utf-8"))
    assert [row["rows_sharing_record_uuid"] for row in inventory["rows"]] == [2, 2]
    assert {row["file_set"] for row in inventory["rows"]} == {str(record)}
    assert str(record) not in json.dumps(result)


def test_bulk_export_reports_missing_mov_sibling(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    archive = _archive()
    amr = _write_asset(assets, record, "AMR", _amr_bytes())
    _write_asset(assets, record, "plist", archive)
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    for message, filetype, media in ((0, "MOV", b"\x11" * 64), (1, "AMR", b"\x22" * 64)):
        _insert(
            connection,
            mailbox=2,
            message=message,
            deleted=None,
            duration=9.0,
            filetype=filetype,
            transcript_type="plist",
            media=media,
            transcript=archive,
            transcript_data=b"opaque",
            record=record,
        )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    assert result["status"] == "ok"
    assert result["missing_asset_rows"] == 1
    assert result["copied_file_sets"] == 1
    copied = output_dir / "files" / str(record)
    assert (copied / f"{record}.amr").read_bytes() == amr.read_bytes()
    assert not (copied / f"{record}.mov").exists()
    inventory = json.loads((output_dir / "inventory.json").read_text(encoding="utf-8"))
    missing = {row["message"]: row["missing_assets"] for row in inventory["rows"]}
    assert missing[0] == ["mov"]
    assert missing[1] == []


def test_bulk_export_inventories_tombstones_without_copying(tmp_path: Path):
    assets = tmp_path / "Assets"
    live = uuid.uuid4()
    tomb = uuid.uuid4()
    archive = _archive()
    live_media = _write_asset(assets, live, "MOV", _mov_bytes())
    _write_asset(assets, live, "plist", archive)
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=None,
        duration=12.0,
        filetype="MOV",
        transcript_type="plist",
        media=b"\x11" * 64,
        transcript=archive,
        transcript_data=b"opaque",
        record=live,
    )
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=2000.0,
        duration=11.0,
        filetype=None,
        transcript_type=None,
        media=None,
        transcript=None,
        transcript_data=None,
        record=tomb,
    )
    connection.commit()
    before = db_path.read_bytes()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    assert result["status"] == "ok"
    assert result["tombstones"] == 1
    assert result["live_referenced"] == 1
    assert result["missing_asset_rows"] == 1
    assert result["copied_file_sets"] == 1
    assert not (output_dir / "files" / str(tomb)).exists()
    assert (
        output_dir / "files" / str(live) / f"{live}.mov"
    ).read_bytes() == live_media.read_bytes()
    inventory = json.loads((output_dir / "inventory.json").read_text(encoding="utf-8"))
    tombstone = next(row for row in inventory["rows"] if row["kind"] == "tombstone")
    assert tombstone["missing_assets"] == ["assets"]
    assert db_path.read_bytes() == before
    assert _sha256(live_media) == hashlib.sha256(live_media.read_bytes()).hexdigest()


def test_bulk_export_decodes_vm_voicemail_transcript(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    archive = _vm_archive()
    _write_asset(assets, record, "AMR", _amr_bytes())
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=1,
        deleted=None,
        duration=12.0,
        filetype="AMR",
        transcript_type="transcript",
        media=b"\x11" * 64,
        transcript=archive,
        transcript_data=b"opaque",
        record=record,
    )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    rendered = json.dumps(result, sort_keys=True)
    assert result["status"] == "ok"
    assert result["transcripts"] == {"absent": 0, "decoded": 1, "failed": 0}
    assert LEAK not in rendered
    assert (output_dir / "rows" / "1" / "transcript.txt").read_text(encoding="utf-8") == LEAK + "\n"


def test_bulk_export_records_decode_failure(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    bad = _unsupported_archive()
    _write_asset(assets, record, "MOV", _mov_bytes())
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=None,
        duration=12.0,
        filetype="MOV",
        transcript_type="plist",
        media=b"\x11" * 64,
        transcript=bad,
        transcript_data=b"opaque",
        record=record,
    )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    assert result["status"] == "ok"
    assert result["transcripts"]["failed"] == 1
    assert not (output_dir / "rows" / "1" / "transcript.txt").exists()
    assert (output_dir / "rows" / "1" / "transcript.bplist").read_bytes() == bad


def test_bulk_export_fails_closed_on_missing_column(tmp_path: Path):
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDURATION REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB
        )
        """
    )
    connection.commit()
    connection.close()
    assets = tmp_path / "Assets"
    assets.mkdir()
    with pytest.raises(BulkSchemaError):
        export_all(db_path, assets, tmp_path / "export")
    assert not (tmp_path / "export").exists()


def test_bulk_export_refuses_existing_output_and_repo_paths(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    archive = _archive()
    _write_asset(assets, record, "MOV", _mov_bytes())
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=None,
        duration=12.0,
        filetype="MOV",
        transcript_type="plist",
        media=b"\x11" * 64,
        transcript=archive,
        transcript_data=b"opaque",
        record=record,
    )
    connection.commit()
    connection.close()
    existing = tmp_path / "export"
    existing.mkdir()
    with pytest.raises(BulkWriteError):
        export_all(db_path, assets, existing)
    repo_output = Path(__file__).resolve().parents[1] / "private-export"
    with pytest.raises(BulkWriteError) as caught:
        export_all(db_path, assets, repo_output)
    assert not repo_output.exists()
    assert record.hex not in str(caught.value)


def test_bulk_export_skips_symlink_assets(tmp_path: Path):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    real = tmp_path / "outside.mov"
    real.write_bytes(_mov_bytes())
    folder = assets / record.hex[:2].upper()
    folder.mkdir(parents=True)
    link = folder / f"{str(record).upper()}.MOV"
    link.symlink_to(real)
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=None,
        duration=12.0,
        filetype="MOV",
        transcript_type=None,
        media=b"\x11" * 64,
        transcript=None,
        transcript_data=None,
        record=record,
    )
    connection.commit()
    connection.close()

    output_dir = tmp_path / "export"
    result = export_all(db_path, assets, output_dir)
    assert result["status"] == "ok"
    assert result["missing_asset_rows"] == 1
    assert result["copied_files"] == 0
    copied = output_dir / "files" / str(record)
    assert list(copied.iterdir()) == []
    assert real.read_bytes() == _mov_bytes()


def test_bulk_export_cli_hides_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assets = tmp_path / "Assets"
    record = uuid.uuid4()
    media_path = _write_asset(assets, record, "MOV", _mov_bytes())
    archive = _archive()
    _write_asset(assets, record, "plist", archive)
    db_path = tmp_path / "store.sqlite"
    connection = _connect(db_path)
    _insert(
        connection,
        mailbox=2,
        message=0,
        deleted=None,
        duration=12.0,
        filetype="MOV",
        transcript_type="plist",
        media=b"\x11" * 64,
        transcript=archive,
        transcript_data=b"opaque",
        record=record,
    )
    connection.commit()
    connection.close()
    result_path = tmp_path / "result.json"
    code = main(
        [
            "--db",
            str(db_path),
            "--assets",
            str(assets),
            "--output-dir",
            str(tmp_path / "export"),
            "--result",
            str(result_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "Wrote result.\n"
    written = result_path.read_text(encoding="utf-8")
    blob = written + captured.out + captured.err
    assert record.hex not in blob
    assert str(record) not in blob
    assert str(media_path) not in blob
    assert LEAK not in blob
    assert SENDER not in blob
    assert stat.S_IMODE(result_path.stat().st_mode) == 0o600
