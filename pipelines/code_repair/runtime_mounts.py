"""Read-only allowlist for a trusted Linux Python installation."""

from __future__ import annotations

import ctypes.util
import functools
import os
import subprocess  # nosec B404
import sys
import sysconfig
from pathlib import Path

from ._contract import bind_import_twin


def _stdlib_module(item: Path) -> bool:
    return (item.stem in sys.stdlib_module_names and not item.is_symlink()
            and (item.suffix == ".py" or (item / "__init__.py").is_file()))


def _module_paths(stdlib: Path) -> list[Path]:
    """Exclude site packages, user customizations and unrelated prefix files."""
    modules = [item for item in stdlib.iterdir() if _stdlib_module(item)]
    for pattern in ("_sysconfigdata_*.py", "_sysconfig_vars_*.json"):
        modules.extend(p for p in stdlib.glob(pattern) if not p.is_symlink())
    return modules


def _extensions() -> list[Path]:
    # Relocated CPython builds can retain their build-time DESTSHARED value.
    loaded = getattr(sys.modules.get("_ctypes"), "__file__", None)
    directory = Path(loaded).parent if loaded else Path(sysconfig.get_config_var("DESTSHARED"))
    dynamic = directory.resolve(strict=True)
    return [
        item for item in dynamic.glob("*.so")
        if item.name.partition(".")[0] in sys.stdlib_module_names and not item.is_symlink()
    ]


def _dependencies(binaries: list[Path]) -> set[Path]:
    # Only the operator's interpreter, stdlib extensions and fixed system tools.
    # No pack path, working directory or loader environment enters discovery.
    result = subprocess.run(  # nosec B603
        ["/usr/bin/ldd", *map(str, binaries)], cwd=os.sep,
        env={"PATH": os.defpath, "LC_ALL": "C"}, timeout=10, check=True,
        capture_output=True, text=True,
    )
    paths = set()
    for line in result.stdout.splitlines():
        name, sep, _ = line.partition(" (0x")
        if not sep:
            continue
        path = Path(name.rpartition(" => ")[-1].strip())
        if path.is_absolute() and path.is_file():
            paths.add(Path(os.path.normpath(path)))
    return paths


def seccomp_library() -> Path:
    """Keep the loader's absolute soname path as the in-sandbox destination."""
    name = "libseccomp.so.2"
    ctypes.CDLL(name)
    for entry in ctypes.util.dllist():
        path = Path(entry)
        if path.name != name:
            continue
        if path.is_absolute() and path.is_file():
            return path
    raise OSError(f"loader did not resolve {name}")


def _worker_files() -> list[Path]:
    return [Path("/usr/bin/unshare"), seccomp_library()]


def _read_only_file(path: Path, target: Path) -> tuple[str, str, str]:
    return "--ro-bind", str(path.resolve(strict=True)), str(target)


def _python_aliases(dependencies: set[Path]) -> list[str]:
    """Expose cache-only libpython sonames beside the runtime's libc."""
    libc = next((path for path in dependencies if path.name == "libc.so.6"), None)
    if libc is None:
        return []
    aliases: list[str] = []
    for library in sorted(dependencies):
        target = libc.with_name(library.name)
        if library.name.startswith("libpython") and target not in dependencies:
            aliases.extend(_read_only_file(library, target))
    return aliases


@functools.lru_cache(maxsize=2)
def runtime_mounts(worker: bool) -> tuple[str, ...]:
    """Mount individual executable files and stdlib modules, never a prefix."""
    modules = _module_paths(Path(sysconfig.get_path("stdlib")).resolve(strict=True))
    binaries = _extensions()
    binaries.append(Path(sys.executable).resolve(strict=True))
    if worker:
        binaries.extend(_worker_files())
    dependencies = _dependencies(binaries)
    paths = set(modules).union(binaries, dependencies)
    args: list[str] = []
    for path in sorted(paths):
        args.extend(_read_only_file(path, path))
    args.extend(_python_aliases(dependencies))
    if worker:
        # The empty root has no host ld.so.cache. Give the bootstrap a fixed alias.
        args.extend(_read_only_file(seccomp_library(), Path("/libseccomp.so.2")))
    return tuple(args)


bind_import_twin(__name__)
