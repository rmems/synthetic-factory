#!/usr/bin/env python3
"""Project inert tool-world runs to deterministic, unadmitted candidate episodes."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import catalog, export_evidence, run_files
from . import vocabulary as cv
from ._contract import (
    bind_import_twin,
    dumps_exact_json,
    is_under_raw,
    load_strict_json,
    sha256_bytes,
)

FORMAT = "tool-world-candidate-view/1"
CONTENT_FIELDS = ("goal", "steps", "outcome", "reward")


def _line(value: Any) -> str:
    # The exact encoder's indent=0 puts LF only between tokens and a space after
    # each colon. Preserve decimal lexemes with json.dumps(sort_keys=True) spacing.
    pretty = dumps_exact_json(value, ensure_ascii=True, sort_keys=True, indent=0)
    return pretty.replace(",\n", ", ").replace("\n", "") + "\n"


def _content(view: Mapping[str, Any]) -> str:
    return _line({key: view[key] for key in CONTENT_FIELDS})


def _episode(content: str, members: list[tuple[str, dict, Mapping]]) -> dict:
    # Stable representative even when operators supply the runs in reverse order.
    ordered = sorted(members, key=lambda item: item[0])
    _, first, view = ordered[0]
    cv.refuse_when(
        any(source["license"] != first["license"] for _, source, _ in ordered),
        cv.FINDING_RECORD_MALFORMED,
        "duplicate episodes disagree on pack license",
    )
    return {
        **load_strict_json(content),
        **view,
        "family": cv.FAMILY,
        "license": first["license"],
        "candidate_only": True,
        "admitted": False,
        "provenance": {
            "format": FORMAT,
            "content_sha256": sha256_bytes(content.encode("ascii")),
            "sources": [source for _, source, _ in ordered],
        },
    }


def _collect(runs: Iterable[Path], source_commit: str) -> tuple[list[dict], int]:
    loaded = catalog.load_catalog()
    groups: dict[str, list[tuple[str, dict, Mapping]]] = {}
    seen = set()
    count = 0
    for path in runs:
        header, candidates = run_files.load_run(path)
        run_files.check_drawn(header, candidates, loaded)
        run = export_evidence.check_header(header, loaded)
        digest = header["candidates_sha256"]
        cv.refuse_when(digest in seen, cv.FINDING_RUN_FILE_INVALID, "repeated input run")
        seen.add(digest)
        accepted = 0
        for record, row in zip(candidates, header["rows"], strict=True):
            source = export_evidence.check_record(record, row, run, loaded)
            source.update(
                source_commit=source_commit,
                catalog_sha256=run.catalog_sha256,
                policy_sha256=run.policy,
                run_id=run.run_id,
                run_seed=header["seed"],
                candidates_sha256=digest,
            )
            view = record["training_view"]
            identity = {key: value for key, value in view.items() if key not in CONTENT_FIELDS}
            groups.setdefault(_content(view), []).append((_line(source), source, identity))
            count += 1
            accepted += source["decision"] == cv.DECISION_ACCEPT
        cv.refuse_when(
            dumps_exact_json([header["accepted"], header["measured"]])
            != dumps_exact_json([accepted, len(candidates) - accepted]),
            cv.FINDING_RUN_FILE_INVALID,
            "inconsistent run decision counts",
        )
    cv.refuse_when(not groups, cv.FINDING_RUN_FILE_INVALID, "no input episodes")
    return [_episode(key, groups[key]) for key in sorted(groups)], count


def export_runs(runs: Iterable[Path], out: Path, source_commit: str) -> dict[str, Any]:
    """Validate all inputs before reserving a fresh destination. Write the manifest last."""
    cv.refuse_when(
        not re.fullmatch("[0-9a-f]{40}", source_commit) or source_commit == "0" * 40,
        cv.FINDING_RUN_FILE_INVALID,
        "source commit must be a full lowercase Git SHA",
    )
    _check_destination(out)
    try:
        episodes, count = _collect(runs, source_commit)
        data = "".join(map(_line, episodes)).encode("ascii")
    except cv.ToolWorldRefusal:
        raise
    except OSError as exc:
        raise cv.ToolWorldRefusal(cv.FINDING_RUN_FILE_INVALID, f"unreadable input: {exc}") from exc
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError) as exc:
        raise cv.ToolWorldRefusal(cv.FINDING_RECORD_MALFORMED, f"invalid candidate: {exc}") from exc
    summary = {
        "format": FORMAT,
        "candidate_only": True,
        "admitted": False,
        "self_certified_training_ready": False,
        "source_commit": source_commit,
        "input_records": count,
        "episodes": len(episodes),
        "duplicates": count - len(episodes),
        "episodes_sha256": sha256_bytes(data),
    }
    _write_new(out.parent.resolve() / out.name, data, summary)
    return summary


def _check_destination(out: Path) -> None:
    cv.refuse_when(
        ".." in out.parts or is_under_raw(out),
        cv.FINDING_DESTINATION_UNDER_RAW,
        f"destination names the raw tree or contains parent traversal: {out}",
    )
    cv.refuse_when(os.path.lexists(out), cv.FINDING_DESTINATION_EXISTS, f"already exists: {out}")


_PROC_FD = Path("/proc/self/fd")
_DIR_FD_WRITES = (
    sys.platform == "linux"
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.link in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
)


def _write_new(out: Path, data: bytes, summary: Mapping[str, Any]) -> None:
    """Reserve a fresh directory and write the completion manifest last."""
    cv.refuse_when(is_under_raw(out), cv.FINDING_DESTINATION_UNDER_RAW, f"raw tree: {out}")
    try:
        if _DIR_FD_WRITES:
            _write_new_pinned(out, data, summary)
            return
        out.mkdir(parents=True)
        with (out / "episodes.jsonl").open("xb") as stream:
            stream.write(data)
        pending = out / ".EXPORT.json.pending"
        with pending.open("xb") as stream:
            stream.write(_line(summary).encode("ascii"))
        os.link(pending, out / "EXPORT.json")
        pending.unlink()
    except FileExistsError as exc:
        raise cv.ToolWorldRefusal(cv.FINDING_DESTINATION_EXISTS, f"already exists: {out}") from exc


def _write_at(directory: int, name: str, payload: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(name, flags, 0o644, dir_fd=directory)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(payload)


def _opened_parent(parent_fd: int) -> Path:
    try:
        opened = Path(os.readlink(_PROC_FD / str(parent_fd)))
    except OSError as exc:
        raise cv.ToolWorldRefusal(
            cv.FINDING_DESTINATION_UNAVAILABLE, "cannot resolve the opened export parent via procfs"
        ) from exc
    cv.refuse_when(
        os.fstat(parent_fd).st_nlink == 0,
        cv.FINDING_DESTINATION_UNAVAILABLE,
        "export parent was removed after opening",
    )
    return opened


def _write_new_pinned(out: Path, data: bytes, summary: Mapping[str, Any]) -> None:
    """Bind every write to the opened parent and destination directories.

    Writes go through directory descriptors, so renaming or replacing an
    ancestor after the parent is opened cannot redirect them elsewhere.
    """
    cv.refuse_when(
        not _PROC_FD.is_dir(),
        cv.FINDING_DESTINATION_UNAVAILABLE,
        "pinned export requires /proc/self/fd",
    )
    parent = out.parent
    missing = []
    probe = parent
    while not probe.exists():
        missing.append(probe)
        probe = probe.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
    parent_fd = os.open(parent, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)
    try:
        opened = _opened_parent(parent_fd)
        cv.refuse_when(
            is_under_raw(opened) or is_under_raw(opened / out.name),
            cv.FINDING_DESTINATION_UNDER_RAW,
            f"raw tree: {opened / out.name}",
        )
        os.mkdir(out.name, dir_fd=parent_fd)
        dest_fd = os.open(out.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        try:
            _write_at(dest_fd, "episodes.jsonl", data)
            _write_at(dest_fd, ".EXPORT.json.pending", _line(summary).encode("ascii"))
            os.link(
                ".EXPORT.json.pending",
                "EXPORT.json",
                src_dir_fd=dest_fd,
                dst_dir_fd=dest_fd,
            )
            os.unlink(".EXPORT.json.pending", dir_fd=dest_fd)
        finally:
            os.close(dest_fd)
    finally:
        os.close(parent_fd)


bind_import_twin(__name__)
