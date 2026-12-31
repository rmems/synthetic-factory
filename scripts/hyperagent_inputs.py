"""Bounded local reads and strict document decoding for Hyperagent handoffs."""

from __future__ import annotations

import io
import json
import os
import re
import stat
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


_SET_MEMBER = re.compile(r"\s*[+-]?\d+(?:[./]\d+)?\s*([,}])")
_WORKSHEET_NEWLINES = str.maketrans(dict.fromkeys("\r\v\f\x1c\x1d\x1e\x85\u2028\u2029", "\n"))
_WORKSHEET_PREFIX = re.compile(
    r"(?:\[\d+\]\s+[\d(]|\[(?:\d+(?:\s+points?)?|[xX]|[ \t]+)\]\s+[^\W\d_])"
    r'[^\[\]{}"]*'
)
_WORKSHEET_LINK = re.compile(r'\[[^\[\]{}"]+\]\([^\s()\[\]{}"]+\)')
_LITERAL_HEADING_PROSE = re.compile(
    r"^\[(?:true|false|null)\s+(?!true\b|false\b|null\b)[^\W\d_]"
    r"|\b(?!true\b|false\b|null\b)[^\W\d_]+\s+[^\W\d_]+"
)


def _numeric_set(text: str) -> bool:
    position = 1  # Skip the opening brace.
    while member := _SET_MEMBER.match(text, position):
        position = member.end()
        if member[1] == "}":
            return position == len(text)
    return False


def _worksheet_notation(line: str) -> bool:
    text = line.strip()
    if text.startswith("{"):
        return _numeric_set(text)
    if _WORKSHEET_PREFIX.fullmatch(text) or _WORKSHEET_LINK.fullmatch(text):
        return True
    if not re.fullmatch(r'\[(?:\d+\.?\s+)?[^\W\d_][^\[\]{}"]*\]', text):
        return False
    # Literal-led headings need a prose phrase, as in "true, false, or neither?".
    if re.match(r"\[(?:true|false|null)\b", text):
        return _LITERAL_HEADING_PROSE.search(text) is not None
    return True


def _check_plain_text(text: str) -> None:
    for line in io.StringIO(text):
        if line.lstrip().startswith(("[", "{")) and not _worksheet_notation(line):
            raise ValueError("mixed worksheet text and structured records")


def _worksheet_text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("worksheet must be UTF-8 text") from exc
    if "\x00" in text:
        raise ValueError("worksheet must be UTF-8 text without NUL characters")
    return text.lstrip().replace("\r\n", "\n").translate(_WORKSHEET_NEWLINES)


def _inferred_document(raw: bytes) -> dict | list | None:
    # Normalize worksheet lines only. Digests and JSON decoding use the original bytes.
    text = _worksheet_text(raw)
    if not text.startswith(("{", "[")):
        _check_plain_text(text)
        return None
    try:
        return _json_container(raw)
    except json.JSONDecodeError:
        first_line, _, body = text.partition("\n")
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
