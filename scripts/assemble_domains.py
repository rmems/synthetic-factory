"""Assemble pinned Synth packages in a new, disposable Factory checkout."""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipelines import mill_script_inventory as inventory
from pipelines.raw_tree_guard import is_under_raw

LOCK = inventory.DOMAIN_LOCK
PYTHON_PATH = re.compile(r"(?:pipelines/[a-z0-9_]+/|tests/)[a-z_][a-z0-9_]*\.py")


def git(repo: Path, *args: str) -> bytes:
    executable = shutil.which("git")
    if not executable:
        raise FileNotFoundError("Git must be installed to assemble domains")
    return subprocess.check_output([Path(executable).resolve(), "--no-replace-objects", "-C", repo, *args])


def source_digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def checked_name(name: str) -> str:
    if not PYTHON_PATH.fullmatch(name):
        raise ValueError(f"unexpected domain entry: {name}")
    return name


def archive_file(archive: tarfile.TarFile, entry: tarfile.TarInfo) -> bytes:
    if not entry.isfile():
        raise ValueError(f"unexpected domain entry: {entry.name}")
    with archive.extractfile(entry) as stream:
        return stream.read()


def read_archive(payload: bytes) -> dict[str, bytes]:
    """Read only regular Python files. Never extract paths from an archive."""
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        for entry in archive:
            if entry.isdir():
                continue
            path = checked_name(entry.name)
            if path in files:
                raise ValueError(f"repeated domain entry: {path}")
            files[path] = archive_file(archive, entry)
    return files


def verify_modules(repo: str, pin: dict, files: dict[str, bytes]) -> None:
    if inventory.domain_module_paths(pin) != files.keys():
        raise ValueError(f"{repo}: wrong module inventory")
    if not pin["modules"] or not any(name.startswith("test_") for name in pin["tests"]):
        raise ValueError(f"{repo}: incomplete inventory")


def validate_sources(repo: str, pin: dict, files: dict[str, bytes], *, edited=False) -> None:
    if not edited and source_digest(files) != pin["sha256"]:
        raise ValueError(f"{repo}: source digest mismatch")
    verify_modules(repo, pin, files)
    archived = inventory.archived_module_names(inventory.INVENTORY)
    for name, data in files.items():
        if inventory.archived_import_hits(data.decode("utf-8"), archived):
            raise ValueError(f"{repo}: archived generator imported by {name}")


def fetch_commit(cache: Path, repo: str, commit: str) -> Path:
    git(cache, "init", "--quiet", "--bare", repo)
    url = f"https://github.com/rmems/{repo}.git"
    git(cache / repo, "fetch", "--quiet", "--no-tags", "--depth=1", url, commit)
    return cache / repo


def committed_files(local: Path, commit: str) -> dict[str, bytes]:
    """Read just the implementation and test directories at one immutable revision."""
    data = git(local, "archive", "--format=tar", f"{commit}:factory", "pipelines", "tests")
    return read_archive(data)


def read_domain(repo: str, pin: dict, repos: Path | None, cache: Path) -> dict[str, bytes]:
    commit = pin["commit"]
    if not re.fullmatch(r"synth-[a-z0-9-]+", repo) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"invalid repository or revision: {repo}")
    local = repos / repo if repos is not None else fetch_commit(cache, repo, commit)
    files = committed_files(local, commit)
    validate_sources(repo, pin, files)
    return files


def collect(pins: dict, repos: Path | None, only: str | None) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for repo in ([only] if only else sorted(pins)):
            group = read_domain(repo, pins[repo], repos, Path(tmp))
            if files.keys() & group.keys():
                raise ValueError(f"overlapping module or test paths in {repo}")
            files.update(group)
            print(f"{repo} {pins[repo]['commit']} ({len(group)} files)", flush=True)
    return files


def working_file(source: Path, path: Path) -> tuple[str, bytes]:
    name = checked_name(path.relative_to(source).as_posix())
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"unsafe working-tree path: {name}")
    return name, path.read_bytes()


def local_changes(root: Path, repo: str, pin: dict) -> dict[str, bytes]:
    """Explicit development mode. Require the same complete file set as the pin."""
    files: dict[str, bytes] = {}
    source = (root / "factory").resolve(strict=True)
    for directory in ("pipelines", "tests"):
        for path in (source / directory).rglob("*.py"):
            name, data = working_file(source, path)
            files[name] = data
    validate_sources(repo, pin, files, edited=True)
    print(f"Local {repo} edits, unpinned source digest {source_digest(files)}", flush=True)
    return files


def checkout(root: Path, dest: Path, commit: str) -> None:
    """Use the local Git history for catalog checks without editing the source checkout."""
    dest.mkdir()
    git(dest, "clone", "--quiet", "--no-checkout", "--no-hardlinks", str(root), ".")
    git(dest, "-c", "core.autocrlf=false", "checkout", "--quiet", "--detach", commit)
    for branch in ("legacy-mill-lane", "codex/recover-grok-01a06111"):
        ref = f"refs/remotes/origin/{branch}"
        if git(root, "for-each-ref", "--format=%(objectname)", ref):
            git(dest, "fetch", "--quiet", "--no-tags", str(root), f"{ref}:{ref}")


def install(dest: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = dest / checked_name(name)
        if path.parent.resolve() != path.parent:
            raise ValueError(f"unsafe path: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)


def add_shared_tests(dest: Path, files: dict[str, bytes]) -> None:
    shared = sorted((dest / "integration/tests").glob("test_*.py"))
    if not shared:
        raise ValueError("missing cross-domain tests")
    for path in shared:
        name = f"tests/{path.name}"
        if name in files or path.is_symlink():
            raise ValueError(f"invalid integration test path: {name}")
        files[name] = path.read_bytes()


def new_destination(dest: Path) -> Path:
    if is_under_raw(dest):
        raise ValueError("use a new checkout path outside outputs/raw")
    if dest.exists() or dest.is_symlink():
        raise ValueError("use a new checkout path")
    return dest.parent.resolve(strict=True) / dest.name


def load_pins(commit: str, only: str | None) -> dict:
    pins = inventory.parse_domain_lock(git(ROOT, "show", f"{commit}:{LOCK}"))
    if only is not None and only not in pins:
        raise ValueError(f"unknown domain: {only}")
    return pins


def selected_tests(files: dict[str, bytes]) -> list[str]:
    return sorted(Path(name).stem for name in files if name.startswith("tests/test_"))


def assemble(
    dest: Path, repos: Path | None, only: str | None, working_tree: Path | None = None
) -> list[str]:
    dest = new_destination(dest)
    commit = git(ROOT, "rev-parse", "HEAD").decode().strip()
    pins = load_pins(commit, only)
    if working_tree is None:
        files = collect(pins, repos, only)
    elif only:
        files = local_changes(working_tree, only, pins[only])
    else:
        raise ValueError("--working-tree requires --only")
    checkout(ROOT, dest, commit)
    if not only:
        add_shared_tests(dest, files)
    install(dest, files)
    return selected_tests(files)


def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repos", type=Path, help="parent of local Synth clones (offline)")
    source.add_argument("--fetch", action="store_true", help="fetch exact commits from GitHub")
    source.add_argument("--working-tree", type=Path, help="test unpinned edits from one Synth checkout")
    parser.add_argument("--out", type=Path, required=True, help="new checkout path")
    parser.add_argument("--only", help="one repository, e.g. synth-context")
    parser.add_argument("--test", action="store_true", help="run the assembled domain tests")
    return parser


def main() -> int:
    parser = command_parser()
    args = parser.parse_args()
    dest = args.out.absolute()
    try:
        tests = assemble(dest, args.repos, args.only, args.working_tree)
    except (ValueError, OSError, KeyError, tarfile.TarError, subprocess.CalledProcessError,
            inventory.MillScriptInventoryError) as error:
        parser.error(str(error))
    print(f"Assembled {len(tests)} test modules in {dest}", flush=True)
    if not args.test:
        return 0
    return subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "-q", "-b", *tests],
        cwd=dest,
        check=False,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join((".", "tests"))),
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
