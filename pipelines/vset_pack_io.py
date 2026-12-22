"""Bounded VSET pack enumeration, streaming, staging and inventory digests."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_pack_io")
    from . import vset_constants as limits
    from .vset_constants import ERR_PAYLOAD_INVALID, VSetValidationError
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_pack_io"
    )
    import vset_constants as limits
    from vset_constants import ERR_PAYLOAD_INVALID, VSetValidationError


@contextmanager
def _pack_directory(root: Path, relative: Path) -> Iterator[int | Path]:
    """Reopen each directory without following swapped symlinks on Linux."""
    if os.name == "nt":
        yield root / relative
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _member_stat(folder: int | Path, entry: os.DirEntry[str]) -> os.stat_result:
    if entry.is_symlink() or entry.is_junction():
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack cannot contain symlinks or junctions")
    # On Windows DirEntry.stat may omit inode and device information.
    info = (folder / entry.name).lstat() if isinstance(folder, Path) else entry.stat(follow_symlinks=False)
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack must contain only directories and regular files")
    return info


def _pack_members(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    if root.is_symlink() or root.is_junction():
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack root cannot be a symlink or junction")
    pending = [Path()]
    while pending:
        parent = pending.pop()
        with _pack_directory(root, parent) as folder, os.scandir(folder) as entries:
            for entry in entries:
                relative = parent / entry.name
                info = _member_stat(folder, entry)
                yield relative, info
                if stat.S_ISDIR(info.st_mode):
                    pending.append(relative)


def _require_budget(path: Path, count: int, total: int) -> None:
    if count > limits.MAX_PACK_ENTRIES or len(path.parts) > limits.MAX_PACK_DEPTH:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack exceeds entry or depth limit")
    if total > limits.MAX_PACK_BYTES:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack exceeds total byte limit")


def _pack_inventory(root: Path) -> dict[Path, os.stat_result]:
    """Bound enumeration itself, including empty directories and ignored metadata."""
    members: dict[Path, os.stat_result] = {}
    total = 0
    for count, (relative, info) in enumerate(_pack_members(root), 1):
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
        _require_budget(relative, count, total)
        members[relative] = info
    return members


def require_bounded_pack(pack_dir: Path) -> None:
    """Reject oversized packs before reading suite text or creating a staging tree."""
    try:
        _pack_inventory(pack_dir)
    except OSError as exc:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, f"cannot inspect pack: {exc}") from exc


def _open_member(root: Path, relative: Path) -> int:
    with _pack_directory(root, relative.parent) as folder:
        if isinstance(folder, Path):
            return os.open(folder / relative.name, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        return os.open(relative.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)


def _require_unchanged(fd: int, expected: os.stat_result) -> None:
    info = os.fstat(fd)
    if not os.path.samestat(info, expected) or info.st_size != expected.st_size:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack member changed during intake")
    if not stat.S_ISREG(info.st_mode) or info.st_mtime_ns != expected.st_mtime_ns:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack member replaced during intake")


def _stream_member(
    root: Path, relative: Path, expected: os.stat_result, consume: Callable[[bytes], object]
) -> None:
    fd = _open_member(root, relative)
    with os.fdopen(fd, "rb", buffering=0) as source:
        _require_unchanged(fd, expected)
        remaining = expected.st_size
        while remaining:
            chunk = source.read(min(remaining, limits.PACK_CHUNK_BYTES))
            if not chunk:
                raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack member shrank during intake")
            consume(chunk)
            remaining -= len(chunk)
        _require_unchanged(fd, expected)
        if source.read(1):
            raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack member exceeds its declared size")


def _included_members(root: Path, *, staged: bool = False) -> Iterator[tuple[Path, os.stat_result]]:
    for path, info in sorted(_pack_inventory(root).items()):
        if staged or not limits.snapshot_excluded(path.parts, directory=stat.S_ISDIR(info.st_mode)):
            yield path, info


def _stage_member(root: Path, dest: Path, path: Path, info: os.stat_result) -> None:
    target = dest / path
    if stat.S_ISDIR(info.st_mode):
        target.mkdir()
    else:
        with target.open("xb") as output:
            _stream_member(root, path, info, output.write)
    target.chmod(_staged_mode(info.st_mode))


def copy_bounded_pack(pack_dir: Path, destination: Path, *, metadata: Path | None = None) -> None:
    """Stage snapshot and optional operator-only metadata under one intake budget."""
    inventory = _pack_inventory(pack_dir)
    destination.mkdir()
    destination.chmod(0o755)
    if metadata is not None:
        metadata.mkdir()
    for path, info in sorted(inventory.items()):
        if not limits.snapshot_excluded(path.parts, directory=stat.S_ISDIR(info.st_mode)):
            _stage_member(pack_dir, destination, path, info)
        elif metadata is not None and path.parts[0] in {"PACK.json", "tasks"}:
            _stage_member(pack_dir, metadata, path, info)


def _staged_mode(mode: int) -> int:
    return 0o755 if stat.S_ISDIR(mode) else 0o644 | (mode & 0o111)


_Row = tuple[str, int, str | None]


def _inventory_row(root: Path, path: Path, info: os.stat_result, staged: bool) -> _Row:
    mode = info.st_mode
    permissions = stat.S_IMODE(mode) if staged else _staged_mode(mode)
    if stat.S_ISDIR(mode):
        return path.as_posix(), permissions, None
    digest = hashlib.sha256()
    _stream_member(root, path, info, digest.update)
    return path.as_posix(), permissions, digest.hexdigest()


def _legacy_row(row: _Row, parents: set[str]) -> bool:
    name, permissions, content = row
    if "\n" in name:
        return False
    if content is None:
        return name in parents
    return permissions == 0o644


def _legacy_compatible(rows: list[_Row]) -> bool:
    """File paths imply all non-empty parent directories and default modes."""
    parents = {Path(name).parent.as_posix() for name, _, _ in rows}
    return all(_legacy_row(row, parents) for row in rows)


def _inventory_digest(rows: list[_Row], staged: bool) -> str:
    # Replay old pins only when the file-only encoding loses no staged properties.
    if not staged and _legacy_compatible(rows):
        files = (f"{name}:{digest}" for name, _, digest in rows if digest is not None)
        data = "\n".join(files).encode()
    else:
        data = b"vset-tree-v2\0" + json.dumps(rows, separators=(",", ":")).encode()
    return limits.SHA256_PREFIX + hashlib.sha256(data).hexdigest()


def tree_digest(root: Path, *, staged: bool) -> str:
    """Pin the normalized pack before staging or the exact patched tree afterward."""
    rows = [_inventory_row(root, path, info, staged)
            for path, info in _included_members(root, staged=staged)]
    return _inventory_digest(rows, staged)


def pack_snapshot_hash(pack_dir: Path) -> str:
    """Hash the normalized staging inventory, excluding metadata and bytecode."""
    try:
        return tree_digest(Path(pack_dir), staged=False)
    except OSError as exc:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, f"unreadable pack member: {exc}") from exc


if __package__:
    _expose_package_sibling(__name__)
