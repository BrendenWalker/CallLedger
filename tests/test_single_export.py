import json
import plistlib
import sqlite3
import stat
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from callledger.single_export import (
    ExportSelectError,
    ExportWriteError,
    export_selected,
    main,
)

LEAK = "purple-otter-transcript-should-not-appear"


def _write_store(tmp_path: Path) -> tuple[Path, Path, Path, uuid.UUID, bytes, bytes]:
    planted = uuid.uuid4()
    assets = tmp_path / "Assets" / planted.hex[:2].upper()
    assets.mkdir(parents=True)
    media = b"\x00\x00\x00\x14ftypqt  " + b"synthetic-audio"
    media_path = assets / f"{str(planted).upper()}.MOV"
    media_path.write_bytes(media)
    archive = plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": ["$null", LEAK],
            "$top": {"root": plistlib.UID(1)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )
    (assets / f"{str(planted).upper()}.plist").write_bytes(archive)
    created = datetime(2026, 7, 29, 10, 8, 30).timestamp() - 978_307_200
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
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (2, 0, created, None, 15.2, b"\x11" * 64, archive, b"raw-transcript-bytes", planted.bytes),
    )
    connection.commit()
    connection.close()
    return db_path, tmp_path / "Assets", media_path, planted, media, archive


def test_single_export_copies_bytes_and_hides_identifiers(tmp_path: Path):
    db_path, assets, media_path, planted, media, archive = _write_store(tmp_path)
    output_dir = tmp_path / "export"
    result = export_selected(
        db_path,
        assets,
        media_path,
        "2026-07-29 10:08",
        15.0,
        output_dir,
    )
    rendered = json.dumps(result, sort_keys=True)
    assert LEAK not in rendered
    assert planted.hex not in rendered
    assert str(planted) not in rendered
    assert str(media_path) not in rendered
    assert "raw-transcript-bytes" not in rendered
    assert result["status"] == "ok"
    assert result["hash_match"] is True
    assert result["rows_sharing_record_uuid"] == 1
    assert result["mailbox"] == 2
    assert result["message"] == 0
    assert result["missing"] == []
    assert (output_dir / "asset.mov").read_bytes() == media
    assert (output_dir / "asset.plist").read_bytes() == archive
    assert (output_dir / "transcript.bplist").read_bytes() == archive
    assert (output_dir / "transcript.txt").read_text(encoding="utf-8") == LEAK + "\n"
    assert (output_dir / "transcript_data.bin").read_bytes() == b"raw-transcript-bytes"
    assert result["transcript"]["decoded"] is True
    assert result["transcript"]["chars"] == len(LEAK)
    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((output_dir / "asset.mov").stat().st_mode) == 0o600
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert planted.hex not in json.dumps(result)
    assert "sha256" in manifest["files"][0]


def test_single_export_refuses_output_inside_repository(tmp_path: Path):
    db_path, assets, media_path, planted, _media, _archive = _write_store(tmp_path)
    repo_output = Path(__file__).resolve().parents[1] / "private-export"
    with pytest.raises(ExportWriteError) as caught:
        export_selected(
            db_path,
            assets,
            media_path,
            "2026-07-29 10:08",
            15.0,
            repo_output,
        )
    assert not repo_output.exists()
    assert planted.hex not in str(caught.value)
    assert "private-export" not in str(caught.value)


def test_single_export_requires_unique_row(tmp_path: Path):
    db_path, assets, media_path, planted, _media, archive = _write_store(tmp_path)
    created = datetime(2026, 7, 29, 10, 8, 10).timestamp() - 978_307_200
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (2, 0, created, None, 15.0, b"\x22" * 64, archive, b"other", uuid.uuid4().bytes),
    )
    connection.commit()
    connection.close()
    with pytest.raises(ExportSelectError) as caught:
        export_selected(
            db_path,
            assets,
            media_path,
            "2026-07-29 10:08",
            15.0,
            tmp_path / "export",
        )
    assert caught.value.reason == "row_match_count"
    assert planted.hex not in str(caught.value)
    assert not (tmp_path / "export").exists()


def test_single_export_selects_by_time_only(tmp_path: Path):
    db_path, assets, media_path, planted, media, archive = _write_store(tmp_path)
    output_dir = tmp_path / "export-by-time"
    result = export_selected(
        db_path,
        assets,
        None,
        "2026-07-29 10:08",
        None,
        output_dir,
    )
    rendered = json.dumps(result, sort_keys=True)
    assert result["status"] == "ok"
    assert planted.hex not in rendered
    assert str(media_path) not in rendered
    assert (output_dir / "asset.mov").read_bytes() == media
    assert (output_dir / "asset.plist").read_bytes() == archive


def test_single_export_cli_hides_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_path, assets, media_path, planted, _media, _archive = _write_store(tmp_path)
    result_path = tmp_path / "result.json"
    code = main(
        [
            "--db",
            str(db_path),
            "--assets",
            str(assets),
            "--ui-time",
            "2026-07-29 10:08",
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
    assert planted.hex not in written + captured.out + captured.err
    assert str(media_path) not in written + captured.out + captured.err
    assert stat.S_IMODE(result_path.stat().st_mode) == 0o600
