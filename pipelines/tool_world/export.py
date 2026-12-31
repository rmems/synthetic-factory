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
    ATOMIC_RENAME_UNSUPPORTED,
    bind_import_twin,
    dumps_exact_json,
    is_under_raw,
    load_strict_json,
    private_entry_name,
    rename_noreplace,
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


_PENDING_MANIFEST = ".EXPORT.json.pending"
_PROC_FD = Path("/proc/self/fd")
_DIR_FD_WRITES = (
    sys.platform == "linux"
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and hasattr(os, "O_NOFOLLOW")
)


def _write_new(out: Path, data: bytes, summary: Mapping[str, Any]) -> None:
    """Reserve a fresh directory and write the completion manifest last."""
    cv.refuse_when(is_under_raw(out), cv.FINDING_DESTINATION_UNDER_RAW, f"raw tree: {out}")
    cv.refuse_when(
        not _DIR_FD_WRITES,
        cv.FINDING_DESTINATION_UNAVAILABLE,
        "pinned export requires Linux directory-descriptor support",
    )
    try:
        _write_new_pinned(out, data, summary)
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


def _check_child(parent_fd: int, name: str) -> None:
    opened = _opened_parent(parent_fd)
    cv.refuse_when(
        is_under_raw(opened) or is_under_raw(opened / name),
        cv.FINDING_DESTINATION_UNDER_RAW,
        f"raw tree: {opened / name}",
    )


def _rename_at(directory: int, source: str, target: str) -> None:
    try:
        rename_noreplace(directory, source, target)
    except OSError as exc:
        if exc.errno not in ATOMIC_RENAME_UNSUPPORTED:
            raise
        raise cv.ToolWorldRefusal(
            cv.FINDING_DESTINATION_UNAVAILABLE, f"atomic no-replace rename unavailable: {exc}"
        ) from exc


def _check_publication(directory: int) -> None:
    """Probe inside the fresh leaf before writing either payload."""
    source = private_entry_name("export-probe")
    target = private_entry_name("export-probe")
    _write_at(directory, source, b"")
    try:
        _rename_at(directory, source, target)
    except BaseException as failure:
        try:
            os.unlink(source, dir_fd=directory)
        except OSError as cleanup:
            failure.add_note(f"Could not remove probe {source!r}: {cleanup}")
        raise
    os.unlink(target, dir_fd=directory)


def _report_reservation(failure: BaseException, out: Path) -> None:
    # No exclusive control over the parent entry: even a matching inode at stat
    # time cannot establish ownership at a later rmdir.
    failure.add_note(f"Export reserved {out}. Inspect the path before manual cleanup.")


def _open_destination(out: Path) -> int:
    """Share raced intermediate directories, but always reserve the leaf exclusively."""
    probe = out.parent
    missing = []
    while not probe.exists():
        missing.append(probe.name)
        probe = probe.parent
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(probe, flags)
    try:
        for name in reversed(missing):
            _check_child(directory, name)
            try:
                os.mkdir(name, dir_fd=directory)
            except FileExistsError:
                # A sibling may have created the parent. Only a real directory qualifies.
                pass
            parent = directory
            directory = os.open(name, flags, dir_fd=parent)
            os.close(parent)
        _check_child(directory, out.name)
        os.mkdir(out.name, dir_fd=directory)
        try:
            return os.open(out.name, flags, dir_fd=directory)
        except OSError as failure:
            _report_reservation(failure, out)
            raise
    finally:
        os.close(directory)


def _write_new_pinned(out: Path, data: bytes, summary: Mapping[str, Any]) -> None:
    """Pin the nearest existing ancestor before creating any missing components."""
    cv.refuse_when(
        not _PROC_FD.is_dir(),
        cv.FINDING_DESTINATION_UNAVAILABLE,
        "pinned export requires /proc/self/fd",
    )
    directory = _open_destination(out)
    try:
        _check_publication(directory)
        _write_at(directory, "episodes.jsonl", data)
        _write_at(directory, _PENDING_MANIFEST, _line(summary).encode("ascii"))
        _rename_at(directory, _PENDING_MANIFEST, "EXPORT.json")
    except FileExistsError as exc:
        failure = cv.ToolWorldRefusal(
            cv.FINDING_DESTINATION_EXISTS, f"publication collision in {out}: {exc}"
        )
        for note in getattr(exc, "__notes__", ()):
            failure.add_note(note)
        _report_reservation(failure, out)
        raise failure from exc
    except (OSError, cv.ToolWorldRefusal) as failure:
        _report_reservation(failure, out)
        raise
    finally:
        os.close(directory)


bind_import_twin(__name__)
