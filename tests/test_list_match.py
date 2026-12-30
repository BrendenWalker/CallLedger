import sqlite3
import stat
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from callledger.list_match import (
    ListSchemaError,
    ListWriteError,
    list_live_amr_without_transcript,
    main,
    write_match_list,
)

LEAK = "purple-otter-transcript-should-not-appear"


def _write_store(tmp_path: Path) -> Path:
    created = datetime(2026, 7, 29, 10, 8, 30).timestamp() - 978_307_200
    later = datetime(2026, 7, 29, 11, 15, 0).timestamp() - 978_307_200
    deleted = datetime(2026, 7, 30, 9, 0, 0).timestamp() - 978_307_200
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
            ZFILETYPE TEXT,
            ZTRANSCRIPTTYPE TEXT,
            ZFROM TEXT,
            ZRECORDUUID BLOB
        )
        """
    )
    rows = (
        (2, 1, created, None, 1.2, "AMR", None, LEAK),
        (1, 1, later, None, 8.0, "AMR", "", LEAK),
        (2, 0, created, None, 18.0, "MOV", "plist", LEAK),
        (2, 1, created, deleted, 22.0, "", "", LEAK),
    )
    for mailbox, message, stamp, deletion, duration, filetype, transcript_type, sender in rows:
        connection.execute(
            """
            INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mailbox,
                message,
                stamp,
                deletion,
                duration,
                filetype,
                transcript_type,
                sender,
                uuid.uuid4().bytes,
            ),
        )
    connection.commit()
    connection.close()
    return db_path


def test_match_list_keeps_times_out_of_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_path = _write_store(tmp_path)
    rows = list_live_amr_without_transcript(db_path)
    assert len(rows) == 2
    assert rows[0]["mailbox"] == 2
    assert rows[0]["short"] is True
    assert rows[1]["mailbox"] == 1
    assert rows[1]["short"] is False
    assert LEAK not in str(rows)

    output = tmp_path / "match.tsv"
    code = main(["--db", str(db_path), "--output", str(output)])
    captured = capsys.readouterr()
    written = output.read_text(encoding="utf-8")
    assert code == 0
    assert captured.out == "Wrote 2 rows.\n"
    assert "2026-07-29" not in captured.out + captured.err
    assert LEAK not in written
    assert "2026-07-29 10:08:30" in written
    assert "1.200" in written
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_match_list_refuses_repository_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_path = _write_store(tmp_path)
    repo_output = Path(__file__).resolve().parents[1] / "match.tsv"
    with pytest.raises(ListWriteError):
        write_match_list(repo_output, [])
    code = main(["--db", str(db_path), "--output", str(repo_output)])
    captured = capsys.readouterr()
    assert code == 1
    assert not repo_output.exists()
    assert "match.tsv" not in captured.out + captured.err
    assert "outside the repository" in captured.err


def test_match_list_fails_closed_on_missing_columns(tmp_path: Path):
    db_path = tmp_path / "partial.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE ZSTOREDMESSAGE (ZMAILBOXTYPE INTEGER)")
    connection.commit()
    connection.close()
    with pytest.raises(ListSchemaError):
        list_live_amr_without_transcript(db_path)
