"""Bounded local reads and strict document decoding for Hyperagent handoffs."""

from __future__ import annotations

import io
import json
import os
import re
import stat
from codecs import BOM_UTF8
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from pipelines.operator_paths import operator_path, operator_roots
from pipelines.tag_jsonutil import load_strict_json

MAX_RECEIPT_FILE_BYTES = 8 * 1024 * 1024


def _read_bounded(source: BinaryIO, field: str) -> bytes:
    raw = source.read(MAX_RECEIPT_FILE_BYTES + 1)
    if len(raw) > MAX_RECEIPT_FILE_BYTES:
        raise ValueError(f"{field} exceeds the receipt size limit")
    return raw


def _check_opened_file(before: os.stat_result, opened: os.stat_result, field: str) -> None:
    if not stat.S_ISREG(opened.st_mode):
        raise ValueError(f"{field} requires a regular file")
    if not os.path.samestat(before, opened):
        raise ValueError(f"{field} changed while opening")


def _open_input(path: Path, field: str) -> int:
    """Recheck the existing file against the operator roots immediately before open."""
    confined = path.resolve(strict=True)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    for root in operator_roots():
        if confined.is_relative_to(root):
            return os.open(confined, flags | getattr(os, "O_BINARY", 0))
    raise ValueError(f"{field} resolved outside the operator roots")


def read_snapshot(path: Path, field: str) -> bytes:
    """Bind the original input to the confined file descriptor before reading."""
    confined = operator_path(path, argument=field)
    # Check the supplied path too. Normalization can erase a missing parent before '..'.
    before = path.lstat()
    descriptor = _open_input(confined, field)
    try:
        _check_opened_file(before, os.fstat(descriptor), field)
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            return _read_bounded(source, field)
    finally:
        os.close(descriptor)


def _decode_json(raw: bytes) -> object:
    return load_strict_json(raw.decode("utf-8"))


def require_object(value: object, name: str) -> dict:
    if isinstance(value, dict):
        return value
    raise TypeError(f"{name} must be an object")


def _json_container(raw: bytes) -> dict | list:
    value = _decode_json(raw)
    if isinstance(value, list):
        return value
    return require_object(value, "receipt JSON")


def _numeric_set(text: str) -> bool:
    if not text.endswith("}"):
        return False
    members = text[1:-1].split(",")
    return all(re.fullmatch(r"[+-]?\d+(?:[./]\d+)?", item.strip()) for item in members)


def _worksheet_notation(line: bytes) -> bool:
    text = line.decode("utf-8").strip()
    if text.startswith("{"):
        return _numeric_set(text)
    if re.fullmatch(r'\[\d+\]\s+[^\W\d_][^\[\]{}"]*', text):
        return True
    if not re.fullmatch(r'\[(?:\d+\.?\s+)?[^\W\d_][^\[\]{}"]*\]', text):
        return False
    # A JSON literal can also start with a letter, including in a mixed array.
    first = text[1:-1].partition(",")[0].strip()
    return first not in {"true", "false", "null"}


def _check_plain_text(text: bytes) -> None:
    for line in io.BytesIO(text):
        if line.lstrip().startswith((b"[", b"{")) and not _worksheet_notation(line):
            raise ValueError("mixed worksheet text and structured records")


def _inferred_document(raw: bytes) -> dict | list | None:
    # Normalize worksheet lines only. Digests and JSON decoding use the original bytes.
    text = raw.removeprefix(BOM_UTF8).lstrip().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if not text.startswith((b"{", b"[")):
        _check_plain_text(text)
        return None
    try:
        return _json_container(raw)
    except json.JSONDecodeError:
        first_line, _, body = text.partition(b"\n")
        if _worksheet_notation(first_line):
            _check_plain_text(body)
            return None
        raise


def parse_document(raw: bytes, path: Path) -> dict | list | None:
    if path.suffix.lower() == ".json":
        return _json_container(raw)
    return _inferred_document(raw)


def json_lines(raw: bytes) -> Iterator[object]:
    """Decode one line at a time from the verified snapshot."""
    if not raw:
        raise ValueError("JSONL input must contain at least one object")
    for line in io.BytesIO(raw):
        yield _decode_json(line)
