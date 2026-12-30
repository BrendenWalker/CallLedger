"""Local decoder for one exported voicemail transcript archive.

Review this file before running it. An authorized agent session may run it.
Keep decoded text out of Git, issues, and the repository.

    python -m callledger.decode_transcript --transcript PATH --summary PATH

The transcript path and summary path must stay outside this repository.
The summary JSON contains status, root type, class name, and character
count. It does not contain transcript text.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import sys
from pathlib import Path

MAX_PLIST_BYTES = 1_048_576
MAX_OBJECTS = 10_000
MAX_DEPTH = 32
_READ_FAILED = "Decode failed. Transcript could not be read."
_WRITE_FAILED = "Decode failed. Summary could not be written outside the repository."
_DECODE_FAILED = "Decode failed. Transcript archive is unsupported."
_STRING_KEYS = ("NS.string", "NSString", "string", "text")
_ALLOWED_CLASSES = frozenset(
    {
        "NSString",
        "NSMutableString",
        "NSArray",
        "NSMutableArray",
        "NSDictionary",
        "NSMutableDictionary",
        "NSAttributedString",
        "NSMutableAttributedString",
        "TUCaption",
        "VMVoicemailTranscript",
    }
)


class DecodeReadError(Exception):
    """The transcript file could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class DecodeWriteError(Exception):
    """The summary could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


class DecodeUnsupported(Exception):
    """The archive could not be decoded with the supported Foundation types."""

    def __init__(self, summary: dict[str, object]) -> None:
        self.summary = summary
        super().__init__(_DECODE_FAILED)


def decode_transcript(path: Path) -> tuple[str, dict[str, object]]:
    """Return decoded text and a sanitized summary. Keep text out of Git."""
    blob = _read_transcript(path)
    try:
        archive = plistlib.loads(blob)
    except (
        plistlib.InvalidFileException,
        OverflowError,
        RecursionError,
        MemoryError,
        ValueError,
        TypeError,
    ):
        raise DecodeUnsupported({"status": "failed", "reason": "plist_error"}) from None
    if not isinstance(archive, dict) or archive.get("$archiver") != "NSKeyedArchiver":
        raise DecodeUnsupported({"status": "failed", "reason": "not_keyed_archive"})
    objects = archive.get("$objects")
    top = archive.get("$top")
    if not isinstance(objects, list) or not isinstance(top, dict) or "root" not in top:
        raise DecodeUnsupported({"status": "failed", "reason": "missing_root"})
    if len(objects) > MAX_OBJECTS:
        raise DecodeUnsupported({"status": "failed", "reason": "oversize_objects"})
    shape = _archive_shape(objects)
    try:
        root = _resolve(top["root"], objects, 0, set())
    except DecodeUnsupported as error:
        error.summary.update(shape)
        raise
    except (IndexError, KeyError, TypeError, ValueError):
        raise DecodeUnsupported(
            {"status": "failed", "reason": "unreadable_graph", **shape}
        ) from None
    captions = _caption_texts(objects)
    text = _text_from_root(root, captions)
    summary = {
        "caption_count": len(captions),
        "chars": len(text),
        "root_class": _root_class(top["root"], objects),
        "root_type": type(root).__name__,
        "status": "ok",
    }
    return text, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Local transcript decode. Prints text in Terminal."
    )
    parser.add_argument("--transcript", required=True, help="Exported transcript.bplist path")
    parser.add_argument(
        "--summary", required=True, help="Sanitized summary JSON outside the repository"
    )
    parser.add_argument("--text", help="Write decoded text to this private path")
    args = parser.parse_args(argv)
    try:
        text, summary = decode_transcript(Path(args.transcript))
        _write_summary(Path(args.summary), summary)
    except DecodeUnsupported as error:
        try:
            _write_summary(Path(args.summary), error.summary)
        except DecodeWriteError:
            print(_WRITE_FAILED, file=sys.stderr)
            return 1
        print(_DECODE_FAILED, file=sys.stderr)
        return 1
    except DecodeReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except DecodeWriteError:
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    if args.text:
        payload = text if text.endswith("\n") else text + "\n"
        try:
            _write_private_text(Path(args.text), payload.encode("utf-8"))
        except DecodeWriteError:
            print(_WRITE_FAILED, file=sys.stderr)
            return 1
        print("Wrote transcript.")
        return 0
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


def _read_transcript(path: Path) -> bytes:
    try:
        resolved = path.expanduser().resolve()
        _refuse_repo_path(resolved)
        if resolved.is_symlink() or not resolved.is_file():
            raise DecodeReadError
        size = resolved.stat().st_size
        if size > MAX_PLIST_BYTES:
            raise DecodeReadError
        blob = resolved.read_bytes()
    except DecodeReadError:
        raise
    except DecodeWriteError:
        raise DecodeReadError from None
    except OSError:
        raise DecodeReadError from None
    if not blob.startswith(b"bplist00"):
        raise DecodeReadError
    return blob


def _resolve(value: object, objects: list[object], depth: int, visiting: set[int]) -> object:
    if depth > MAX_DEPTH:
        raise DecodeUnsupported({"status": "failed", "reason": "max_depth"})
    if isinstance(value, plistlib.UID):
        index = int(value)
        if index in visiting:
            raise DecodeUnsupported({"status": "failed", "reason": "cycle"})
        visiting.add(index)
        resolved = _resolve(objects[index], objects, depth + 1, visiting)
        visiting.remove(index)
        return resolved
    if value == "$null":
        return None
    if isinstance(value, list):
        return [_resolve(item, objects, depth + 1, visiting) for item in value]
    if isinstance(value, dict):
        class_name = _class_name(value.get("$class"), objects)
        if class_name is not None and class_name not in _ALLOWED_CLASSES:
            raise DecodeUnsupported(
                {
                    "status": "failed",
                    "reason": "unsupported_class",
                    "root_class": class_name,
                }
            )
        if class_name in {"NSString", "NSMutableString"} or any(
            key in value for key in _STRING_KEYS
        ):
            for key in _STRING_KEYS:
                if key in value:
                    text = _resolve(value[key], objects, depth + 1, visiting)
                    if isinstance(text, str):
                        return text
                    raise DecodeUnsupported({"status": "failed", "reason": "unreadable_string"})
        if (
            class_name in {"NSAttributedString", "NSMutableAttributedString"}
            and "NS.string" in value
        ):
            text = _resolve(value["NS.string"], objects, depth + 1, visiting)
            if isinstance(text, str):
                return text
        if class_name in {"NSArray", "NSMutableArray"} or (
            "NS.objects" in value and "NS.keys" not in value
        ):
            items = value.get("NS.objects", [])
            resolved_items = _resolve(items, objects, depth + 1, visiting)
            if isinstance(resolved_items, list):
                return resolved_items
        if class_name in {"NSDictionary", "NSMutableDictionary"} or "NS.keys" in value:
            keys = _resolve(value.get("NS.keys", []), objects, depth + 1, visiting)
            vals = _resolve(value.get("NS.objects", []), objects, depth + 1, visiting)
            if isinstance(keys, list) and isinstance(vals, list) and len(keys) == len(vals):
                return {str(key): item for key, item in zip(keys, vals, strict=True)}
        if class_name == "TUCaption":
            text = _resolve(value.get("text"), objects, depth + 1, visiting)
            if isinstance(text, str):
                return text
            raise DecodeUnsupported({"status": "failed", "reason": "unreadable_caption"})
        if class_name == "VMVoicemailTranscript":
            text = _resolve(value.get("transcriptionString"), objects, depth + 1, visiting)
            if isinstance(text, str) and text:
                return text
            raise DecodeUnsupported(
                {"status": "failed", "reason": "unreadable_transcription_string"}
            )
        return {
            key: _resolve(child, objects, depth + 1, visiting)
            for key, child in value.items()
            if key != "$class"
        }
    return value


def _class_name(value: object, objects: list[object]) -> str | None:
    if value is None:
        return None
    resolved = value
    if isinstance(value, plistlib.UID):
        resolved = objects[int(value)]
    if isinstance(resolved, dict):
        name = resolved.get("$classname")
        if isinstance(name, str):
            return name
    return None


def _root_class(value: object, objects: list[object]) -> str | None:
    resolved = objects[int(value)] if isinstance(value, plistlib.UID) else value
    if isinstance(resolved, dict):
        return _class_name(resolved.get("$class"), objects)
    if isinstance(resolved, str):
        return "NSString"
    return type(resolved).__name__


def _archive_shape(objects: list[object]) -> dict[str, object]:
    classes: dict[str, dict[str, str]] = {}
    class_counts: dict[str, int] = {}
    string_lengths: list[int] = []
    for item in objects:
        if isinstance(item, str) and item != "$null":
            string_lengths.append(len(item))
            continue
        if not isinstance(item, dict):
            continue
        class_name = _class_name(item.get("$class"), objects) or "dict"
        class_counts[class_name] = class_counts.get(class_name, 0) + 1
        key_types = classes.setdefault(class_name, {})
        for key, child in item.items():
            if key == "$class" or not isinstance(key, str):
                continue
            key_types[key] = _shape_type(child)
            if isinstance(child, str) and child != "$null":
                string_lengths.append(len(child))
    return {
        "class_counts": class_counts,
        "classes": classes,
        "object_count": len(objects),
        "string_count": len(string_lengths),
        "string_length_buckets": _length_buckets(string_lengths),
    }


def _shape_type(value: object) -> str:
    if isinstance(value, plistlib.UID):
        return "UID"
    if value == "$null":
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, bytes):
        return "bytes"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "dict"
    return "other"


def _length_buckets(lengths: list[int]) -> dict[str, int]:
    buckets = {"0": 0, "1-16": 0, "17-64": 0, "65-256": 0, "257+": 0}
    for length in lengths:
        if length == 0:
            buckets["0"] += 1
        elif length <= 16:
            buckets["1-16"] += 1
        elif length <= 64:
            buckets["17-64"] += 1
        elif length <= 256:
            buckets["65-256"] += 1
        else:
            buckets["257+"] += 1
    return {key: count for key, count in buckets.items() if count}


def _caption_texts(objects: list[object]) -> list[str]:
    texts: list[str] = []
    for item in objects:
        if not isinstance(item, dict):
            continue
        if _class_name(item.get("$class"), objects) != "TUCaption":
            continue
        text = _resolve(item.get("text"), objects, 0, set())
        if not isinstance(text, str) or not text:
            raise DecodeUnsupported({"status": "failed", "reason": "unreadable_caption"})
        texts.append(text)
    return texts


def _text_from_root(root: object, captions: list[str]) -> str:
    if len(captions) > 1:
        return " ".join(captions)
    if len(captions) == 1:
        return captions[0]
    if isinstance(root, str) and root:
        return root
    if isinstance(root, dict):
        for key in _STRING_KEYS:
            value = root.get(key)
            if isinstance(value, str) and value:
                return value
        strings = [value for value in root.values() if isinstance(value, str) and value]
        if len(strings) == 1:
            return strings[0]
    if isinstance(root, list):
        strings = [value for value in root if isinstance(value, str) and value]
        if len(strings) == 1:
            return strings[0]
    raise DecodeUnsupported(
        {
            "status": "failed",
            "reason": "no_unique_text",
            "root_type": type(root).__name__,
        }
    )


def _write_private_text(path: Path, payload: bytes) -> None:
    try:
        resolved = path.expanduser().resolve()
        _refuse_repo_path(resolved)
        if resolved.exists():
            raise DecodeWriteError
        descriptor = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
        os.chmod(resolved, 0o600)
    except DecodeWriteError:
        raise
    except OSError:
        raise DecodeWriteError from None


def _write_summary(path: Path, summary: dict[str, object]) -> None:
    try:
        resolved = path.expanduser().resolve()
        _refuse_repo_path(resolved)
        if resolved.exists():
            raise DecodeWriteError
        descriptor = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(resolved, 0o600)
    except DecodeWriteError:
        raise
    except OSError:
        raise DecodeWriteError from None


def _refuse_repo_path(resolved: Path) -> None:
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise DecodeWriteError


def _repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "AGENTS.md").is_file() and (parent / "pyproject.toml").is_file():
            return parent
    return None


if __name__ == "__main__":
    raise SystemExit(main())
