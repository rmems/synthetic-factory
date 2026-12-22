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


def _pack_inventory(root: Path) -> dict[Path, os.stat_result]:
    """Bound enumeration itself, including empty directories and ignored metadata."""
    members: dict[Path, os.stat_result] = {}
    total = 0
    for count, (relative, info) in enumerate(_pack_members(root), 1):
        if count > limits.MAX_PACK_ENTRIES or len(relative.parts) > limits.MAX_PACK_DEPTH:
            raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack exceeds entry or depth limit")
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
        if total > limits.MAX_PACK_BYTES:
            raise VSetValidationError(ERR_PAYLOAD_INVALID, "pack exceeds total byte limit")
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


def copy_bounded_pack(pack_dir: Path, destination: Path) -> None:
    """Copy only preflighted snapshot members, with a byte budget fixed before opening."""
    members = _pack_inventory(pack_dir)
    destination.mkdir()
    for relative, info in members.items():
        if limits.snapshot_excluded(relative.parts, directory=stat.S_ISDIR(info.st_mode)):
            continue
        target = destination / relative
        if stat.S_ISDIR(info.st_mode):
            target.mkdir()
            target.chmod(0o755)
        else:
            with target.open("xb") as output:
                _stream_member(pack_dir, relative, info, output.write)
            target.chmod(_staged_mode(info.st_mode))


def _staged_mode(mode: int) -> int:
    return 0o755 if stat.S_ISDIR(mode) else 0o644 | (mode & 0o111)


def tree_digest(root: Path, *, staged: bool) -> str:
    """Bind path, kind, permissions and content with unambiguous JSON rows."""
    members = _pack_inventory(root)
    snapshot = hashlib.sha256()
    for relative, info in sorted(members.items()):
        mode = info.st_mode
        if not staged and limits.snapshot_excluded(relative.parts, directory=stat.S_ISDIR(mode)):
            continue
        content = None
        if stat.S_ISREG(mode):
            digest = hashlib.sha256()
            _stream_member(root, relative, info, digest.update)
            content = digest.hexdigest()
        permissions = stat.S_IMODE(mode) if staged else _staged_mode(mode)
        row = (relative.as_posix(), permissions, content)
        snapshot.update(json.dumps(row, separators=(",", ":")).encode())
        snapshot.update(b"\n")
    return limits.SHA256_PREFIX + snapshot.hexdigest()


def pack_snapshot_hash(pack_dir: Path) -> str:
    """Hash the normalized staging inventory, excluding metadata and bytecode."""
    try:
        return tree_digest(Path(pack_dir), staged=False)
    except OSError as exc:
        raise VSetValidationError(ERR_PAYLOAD_INVALID, f"unreadable pack member: {exc}") from exc


if __package__:
    _expose_package_sibling(__name__)
