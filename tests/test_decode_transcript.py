import json
import plistlib
from pathlib import Path

import pytest

from callledger.decode_transcript import DecodeUnsupported, decode_transcript, main

TEXT = "synthetic-transcript-should-stay-local"


def _archive(objects: list[object], root: int = 1) -> bytes:
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": objects,
            "$top": {"root": plistlib.UID(root)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )


def test_plain_string_root_decodes(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(_archive(["$null", TEXT]))
    text, summary = decode_transcript(path)
    assert text == TEXT
    assert summary == {
        "caption_count": 0,
        "chars": len(TEXT),
        "root_class": "NSString",
        "root_type": "str",
        "status": "ok",
    }
    assert TEXT not in json.dumps(summary)


def test_mutable_string_root_decodes(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(
        _archive(
            [
                "$null",
                {"$class": plistlib.UID(2), "NS.string": TEXT},
                {
                    "$classname": "NSMutableString",
                    "$classes": ["NSMutableString", "NSString", "NSObject"],
                },
            ]
        )
    )
    text, summary = decode_transcript(path)
    assert text == TEXT
    assert summary["root_class"] == "NSMutableString"
    assert TEXT not in json.dumps(summary)


def test_tucaption_root_decodes_text(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(
        _archive(
            [
                "$null",
                {
                    "$class": plistlib.UID(3),
                    "confidence": 0.9,
                    "length": 12,
                    "location": 0,
                    "text": plistlib.UID(2),
                    "utteranceDuration": plistlib.UID(0),
                },
                TEXT,
                {"$classname": "TUCaption", "$classes": ["TUCaption", "NSObject"]},
            ]
        )
    )
    text, summary = decode_transcript(path)
    assert text == TEXT
    assert summary["caption_count"] == 1
    assert summary["root_class"] == "TUCaption"
    assert TEXT not in json.dumps(summary)


def _vm_transcript(text: object = TEXT, include_text: bool = True) -> bytes:
    root = {
        "$class": plistlib.UID(4),
        "confidence": 0.9,
        "confidenceRating": 1,
        "segments": plistlib.UID(3),
    }
    if include_text:
        root["transcriptionString"] = plistlib.UID(2)
    return _archive(
        [
            "$null",
            root,
            text,
            {"$class": plistlib.UID(5), "NS.objects": []},
            {
                "$classname": "VMVoicemailTranscript",
                "$classes": ["VMVoicemailTranscript", "NSObject"],
            },
            {"$classname": "NSArray", "$classes": ["NSArray", "NSObject"]},
        ]
    )


def test_vm_voicemail_transcript_decodes_transcription_string(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(_vm_transcript())
    text, summary = decode_transcript(path)
    assert text == TEXT
    assert summary["caption_count"] == 0
    assert summary["root_class"] == "VMVoicemailTranscript"
    assert summary["chars"] == len(TEXT)
    assert TEXT not in json.dumps(summary)


def test_vm_voicemail_transcript_requires_transcription_string(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(_vm_transcript(include_text=False))
    with pytest.raises(DecodeUnsupported) as caught:
        decode_transcript(path)
    assert caught.value.summary["reason"] == "unreadable_transcription_string"
    assert TEXT not in json.dumps(caught.value.summary)


def test_vm_voicemail_transcript_rejects_empty_transcription_string(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(_vm_transcript(text=""))
    with pytest.raises(DecodeUnsupported) as caught:
        decode_transcript(path)
    assert caught.value.summary["reason"] == "unreadable_transcription_string"


def test_unknown_class_fails_closed(tmp_path: Path):
    path = tmp_path / "transcript.bplist"
    path.write_bytes(
        _archive(
            [
                "$null",
                {"$class": plistlib.UID(2), "payload": TEXT},
                {"$classname": "VMTranscript", "$classes": ["VMTranscript", "NSObject"]},
            ]
        )
    )
    with pytest.raises(DecodeUnsupported) as caught:
        decode_transcript(path)
    rendered = json.dumps(caught.value.summary)
    assert caught.value.summary["reason"] == "unsupported_class"
    assert caught.value.summary["root_class"] == "VMTranscript"
    assert caught.value.summary["classes"]["VMTranscript"]["payload"] == "str"
    assert TEXT not in rendered


def test_cli_writes_summary_without_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "transcript.bplist"
    summary = tmp_path / "summary.json"
    path.write_bytes(_archive(["$null", TEXT]))
    code = main(["--transcript", str(path), "--summary", str(summary)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == TEXT + "\n"
    written = summary.read_text(encoding="utf-8")
    assert TEXT not in written
    assert '"status": "ok"' in written


def test_repo_transcript_path_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo_file = Path(__file__).resolve().parents[1] / "transcript.bplist"
    code = main(["--transcript", str(repo_file), "--summary", str(tmp_path / "summary.json")])
    captured = capsys.readouterr()
    assert code == 1
    assert "transcript.bplist" not in captured.out + captured.err
    assert not (tmp_path / "summary.json").exists()
