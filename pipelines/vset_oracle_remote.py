"""Run oracle assertions here, and candidate code in a child.

The child imports ``src/`` and answers ``import``, attribute, and call
requests. It never reports a pass. ``unittest`` in this process decides
the status, so a forged ``TestCase.run`` or an early ``_exit`` cannot
make a suite ok.
"""

from __future__ import annotations

import importlib.abc
import importlib.util
import io
import os
import select
import shutil
import signal
import subprocess  # nosec B404
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_remote")
    from . import vset_oracle_boundary as boundary
    from . import vset_oracle_bridge as bridge
    from . import vset_oracle_pathguard as pathguard
    from . import vset_oracle_values as values
    from . import vset_oracle_worker_guard as worker_guard
    from .vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        VSetValidationError,
    )
    from .vset_oracle_codec import encode as _encode
    from .vset_oracle_layout import bind_suite_package
    from .vset_oracle_status import OracleResult, suite_cleanups
    from .vset_oracle_status import case_status as _case_status
    from .vset_oracle_status import status as _whole_status
    from .vset_oracle_worker import WORKER_SOURCE as _WORKER_SOURCE
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_remote"
    )
    import vset_oracle_boundary as boundary
    import vset_oracle_bridge as bridge
    import vset_oracle_pathguard as pathguard
    import vset_oracle_values as values
    import vset_oracle_worker_guard as worker_guard
    from vset_constants import (
        ERR_ORACLE_EXECUTION_MISMATCH,
        VSetValidationError,
    )
    from vset_oracle_codec import encode as _encode
    from vset_oracle_layout import bind_suite_package
    from vset_oracle_status import OracleResult, suite_cleanups
    from vset_oracle_status import case_status as _case_status
    from vset_oracle_status import status as _whole_status
    from vset_oracle_worker import WORKER_SOURCE as _WORKER_SOURCE

def _status(result: unittest.TestResult) -> str:
    return _whole_status(result)


_CHILD_TIMEOUT_S = 30.0
_INTERPRETER_FLAGS = ("-I", "-B", "-X", "utf8")
_TIMEOUT_MESSAGE = "oracle runner failed: timed out"
# Record this before loading suite code, which can change os.environ.
_CONFINED_JOB = boundary.inside_reviewed_boundary()

# Passed to a fresh interpreter via -c. Nothing under the worktree is executed
# as the grader, so candidate code cannot replace this source for a later id.


class _Client:
    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self.protocol_failed = False

    def exchange(self, payload: dict[str, object]) -> object:
        try:
            return bridge.exchange(self, payload)
        except values.BadWorkerReply:
            self.protocol_failed = True
            raise

    def do_import(self, name: str) -> values.RemoteObject:
        return cast(values.RemoteObject, self.exchange({"op": "import", "name": name}))

    def get(self, oid: int, attr: str) -> object:
        return self.exchange({"op": "get", "oid": oid, "attr": attr})

    def set_attr(self, oid: int, name: str, value: object) -> None:
        self.exchange(
            {"op": "set", "oid": oid, "attr": name, "value": _encode(value)}
        )

    def delete_attr(self, oid: int, name: str) -> None:
        self.exchange({"op": "del", "oid": oid, "attr": name})

    def patch_module(self, name: str, attr: str, value: object, token: int) -> None:
        self.exchange(
            {
                "op": "patch",
                "name": name,
                "attr": attr,
                "value": _encode(value),
                "token": token,
            }
        )

    def unpatch_module(self, token: int) -> None:
        self.exchange({"op": "unpatch", "token": token})

    def shift_environ(self, changed: dict[str, str], dropped: list[str]) -> None:
        self.exchange({"op": "environ", "set": changed, "drop": dropped})

    def undo_environ(self) -> None:
        self.exchange({"op": "environ", "undo": True})

    def call(self, oid: int, args: tuple[object, ...], kwargs: dict[str, object]) -> object:
        return self.exchange(
            {
                "op": "call",
                "oid": oid,
                "args": [_encode(arg) for arg in args],
                "kwargs": {key: _encode(val) for key, val in kwargs.items()},
            }
        )

    def materialize(self, oid: int) -> object:
        return self.exchange({"op": "view", "oid": oid})


class _RemoteLoader(importlib.abc.Loader):
    def __init__(self, client: _Client, fullname: str) -> None:
        self._client = client
        self._fullname = fullname

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType:
        return bridge.remote_module(spec, self._client)

    def exec_module(self, module: types.ModuleType) -> None:
        proxy = self._client.do_import(self._fullname)
        oid_attr = "_vset_oid"
        setattr(module, oid_attr, proxy.oid)
        oid = proxy.oid
        client = self._client

        def missing(name: str, _oid: int = oid, _client: _Client = client) -> object:
            return _client.get(_oid, name)

        module.__getattr__ = missing  # type: ignore[method-assign]
        live_attr = "_vset_live"
        setattr(module, live_attr, True)


class _Finder:
    def __init__(self, client: _Client, local: set[str], src_names: frozenset[str]) -> None:
        self._client = client
        self._local = local
        self._src = src_names

    def find_spec(
        self,
        fullname: str,
        path: object = None,
        target: object = None,
    ) -> importlib.machinery.ModuleSpec | None:
        root = fullname.split(".", 1)[0]
        if root in self._local:
            return None
        if root not in self._src:
            return None
        _ = (path, target)
        return importlib.machinery.ModuleSpec(fullname, _RemoteLoader(self._client, fullname))


def _worker_argv(work: Path) -> list[str]:
    return [sys.executable, *_INTERPRETER_FLAGS, "-c", _WORKER_SOURCE, str(work)]


def child_environment(parent: dict[str, str] | None = None) -> dict[str, str]:
    """Keep the worker off the operator environment.

    ``-I`` does not drop ordinary variables, and candidate ``src/`` can read
    them. Pass only what the interpreter needs to start.
    """

    source = os.environ if parent is None else parent
    env = {"PATH": source.get("PATH", os.defpath)}
    if os.name == "nt" and "SYSTEMROOT" in source:
        env["SYSTEMROOT"] = source["SYSTEMROOT"]
    return env


_child_environment = child_environment


def _guard_required() -> bool:
    return _CONFINED_JOB or boundary.inside_reviewed_boundary()


def _contain(argv: list[str], ready_fd: int = -1) -> list[str]:
    """The candidate needs a separate boundary even in a confined grader."""

    if ready_fd >= 0 or _guard_required():
        return worker_guard.worker_command(argv[-2], argv[-1], ready_fd)
    unshare = shutil.which("unshare")
    if unshare is None:
        raise OSError("oracle worker is not contained")
    return [
        unshare,
        "--map-current-user",
        "--pid",
        "--fork",
        "--kill-child",
        "--mount-proc",
        *argv,
    ]


def _spawn_worker(argv: list[str], ready_fd: int = -1) -> subprocess.Popen[str]:
    # The program text is the parent constant above, not a worktree path.
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
    return subprocess.Popen(  # nosec B603
        _contain(argv, ready_fd),
        pass_fds=(ready_fd,) if ready_fd >= 0 else (),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
        env=_child_environment(),
    )


def _await_guard(reader: int) -> None:
    poller = select.poll()
    poller.register(reader, select.POLLIN)
    if not poller.poll(int(_CHILD_TIMEOUT_S * 1000)) or os.read(reader, 1) != b"1":
        raise OSError("candidate isolation unavailable")


def _start_child(argv: list[str]) -> subprocess.Popen[str]:
    if not _guard_required():
        return _spawn_worker(argv)
    # This descriptor is closed before the worker source starts. Even suites
    # making no candidate calls must fail if the guard could not initialize.
    reader, writer = os.pipe()
    try:
        try:
            proc = _spawn_worker(argv, writer)
        finally:
            os.close(writer)
        try:
            _await_guard(reader)
            return proc
        except BaseException:
            _stop(proc)
            raise
    finally:
        os.close(reader)


def _kill_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def _close(stream: object) -> None:
    if stream is None:
        return
    try:
        stream.close()  # type: ignore[attr-defined]
    except OSError:
        return


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        _kill_group(proc)
    _close(proc.stdin)
    _close(proc.stdout)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    boundary.kill_boundary_strays()


_alarm_state = {"tripped": False}


def _alarm(_signum: int, _frame: object) -> None:
    # unittest re-raises KeyboardInterrupt. Candidate replies cannot raise it.
    _alarm_state["tripped"] = True
    raise KeyboardInterrupt


def _arm(seconds: float):
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    return previous


def _disarm(previous) -> None:
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


def _pause_alarm() -> float:
    remaining, _interval = signal.setitimer(signal.ITIMER_REAL, 0)
    return remaining


def _resume_alarm(remaining: float) -> None:
    if remaining <= 0:
        return
    signal.setitimer(signal.ITIMER_REAL, remaining)


def _during_pause(action):
    paused = _pause_alarm()
    try:
        return action()
    finally:
        _resume_alarm(paused)


def _release_grade(hooks, guard, finder, folder: str) -> None:
    if hooks is not None:
        bridge.restore_patches(hooks)
    _pop_path(folder)
    if guard in sys.meta_path:
        sys.meta_path.remove(guard)
    if finder in sys.meta_path:
        sys.meta_path.remove(finder)


def _push_path(folder: str) -> None:
    sys.path.insert(0, folder)


def _pop_path(folder: str) -> None:
    if not sys.path:
        return
    if sys.path[0] != folder:
        return
    del sys.path[0]


def _drop_new(before: set[str]) -> None:
    for name in list(sys.modules):
        if name not in before:
            sys.modules.pop(name, None)


class _FrozenLoader(importlib.abc.ExecutionLoader):
    """Load suite text from memory so a leftover process cannot plant bytecode."""

    def __init__(self, source: str, origin: str) -> None:
        self._source = source
        self._origin = origin

    def get_source(self, fullname: str) -> str:
        return self._source

    def get_filename(self, fullname: str) -> str:
        return self._origin


def _suite_name(spec: dict[str, str], cases: list[tuple[str, str]]) -> str:
    suffix = "__" + "__".join(name for case in cases for name in case)
    return spec["module"].replace(".", "_") + suffix


def _load_saved(spec: dict[str, str], name: str, folder: Path) -> types.ModuleType:
    name = f"{name}__siblings.{name}"
    origin = str(Path(spec["relative"]).resolve())
    loader = _FrozenLoader(spec["source"], origin)
    module_spec = importlib.machinery.ModuleSpec(name, loader, origin=origin)
    module = importlib.util.module_from_spec(module_spec)
    bind_suite_package(module, folder)
    module.__file__ = origin
    sys.modules[name] = module
    if module_spec.loader is None:
        raise EOFError("cannot load suite")
    module_spec.loader.exec_module(module)
    return module


def _run_cases(module: types.ModuleType, cases: list[tuple[str, str]]) -> list[str]:
    tests = [getattr(module, class_name)(method_name) for class_name, method_name in cases]
    suite = unittest.TestSuite(tests)
    result = OracleResult()
    suite.run(result)
    return [_case_status(result, test) for test in tests]


class _BoundedCapture(io.StringIO):
    """Retain only the diagnostic tail while suite code writes output."""

    def write(self, text: str) -> int:
        tail = (self.getvalue() + text[-4000:])[-4000:]
        self.seek(0)
        self.truncate(0)
        super().write(tail)
        return len(text)


def _load_module_as_test(
    spec: dict[str, str], name: str, folder: Path
) -> tuple[types.ModuleType | None, str]:
    loaded: list[types.ModuleType] = []

    def import_module() -> None:
        loaded.append(_load_saved(spec, name, folder))

    result = unittest.TestResult()
    unittest.FunctionTestCase(import_module).run(result)
    if loaded:
        return loaded[0], ""
    outcomes = result.errors + result.failures
    detail = outcomes[0][1] if outcomes else "module import failed"
    return None, detail


def _execute(
    spec: dict[str, str], cases: list[tuple[str, str]], folder: Path
) -> tuple[list[str], str]:
    name = _suite_name(spec, cases)
    buffer = _BoundedCapture()
    previous_out = sys.stdout
    previous_err = sys.stderr
    sys.stdout = buffer
    sys.stderr = buffer
    try:
        module, import_error = _load_module_as_test(spec, name, folder)
        if module is None:
            return ["ERROR"] * len(cases), (buffer.getvalue() + import_error)[-4000:]
        try:
            statuses = _run_cases(module, cases)
        except SystemExit as exc:
            return ["ERROR"] * len(cases), f"oracle fixture exited: {exc}"
        except Exception as exc:
            raise VSetValidationError(
                ERR_ORACLE_EXECUTION_MISMATCH, f"oracle test execution failed: {exc}"
            ) from exc
    finally:
        sys.stdout = previous_out
        sys.stderr = previous_err
    return statuses, buffer.getvalue()[-4000:]


def _materialize(sources: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
    temp = tempfile.TemporaryDirectory(prefix="vset-suite-")
    root = Path(temp.name)
    for name, text in sources.items():
        (root / name).write_text(text, encoding="utf-8")
    return temp


def _stems(sources: dict[str, str]) -> set[str]:
    return {Path(name).stem for name in sources}


def _hide_shadowed(names: frozenset[str]) -> dict[str, types.ModuleType]:
    saved: dict[str, types.ModuleType] = {}
    for key in list(sys.modules):
        root = key.split(".", 1)[0]
        if root not in names:
            continue
        saved[key] = sys.modules.pop(key)
    return saved


def _restore_shadowed(saved: dict[str, types.ModuleType]) -> None:
    sys.modules.update(saved)


def _grade_open(
    proc: subprocess.Popen[str],
    spec: dict[str, str],
    cases: list[tuple[str, str]],
    bundle: tuple[dict[str, str], frozenset[str]],
) -> tuple[list[str], str]:
    sources, src_names = bundle
    before = set(sys.modules)
    hidden = _hide_shadowed(src_names)
    temp = _materialize(sources)
    folder = temp.name
    client = _Client(proc)
    local = _stems(sources) | {_suite_name(spec, cases) + "__siblings"}
    finder = _Finder(client, local, src_names)
    sys.meta_path.insert(0, finder)
    _push_path(folder)
    seen = _during_pause(lambda: pathguard.grade_view(folder))
    guard = pathguard.PathGuard(seen)
    sys.meta_path.insert(1, guard)
    hooks = None
    previous_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with suite_cleanups():
            hooks = bridge.install_patches(client)
            statuses, text = _execute(spec, cases, Path(folder))
        if client.protocol_failed:
            return ["ERROR"] * len(cases), "invalid oracle worker reply"
        return statuses, text
    finally:
        sys.dont_write_bytecode = previous_bytecode
        _release_grade(hooks, guard, finder, folder)
        _drop_new(before)
        _restore_shadowed(hidden)
        temp.cleanup()


def grade_cases(
    work: Path,
    spec: dict[str, str],
    cases: list[tuple[str, str]],
    bundle: tuple[dict[str, str], frozenset[str]],
) -> tuple[list[str], str]:
    """Grade one module load. ``setUpClass`` runs once for its methods."""

    _alarm_state["tripped"] = False
    values.reset_identity()
    try:
        proc = _start_child(_worker_argv(work))
    except OSError as exc:
        raise VSetValidationError(
            ERR_ORACLE_EXECUTION_MISMATCH, f"oracle runner failed: {exc}"
        ) from exc
    previous = _arm(_CHILD_TIMEOUT_S)
    previous_cwd = Path.cwd()
    os.chdir(work)
    changed = ""
    try:
        statuses, text = _grade_open(proc, spec, cases, bundle)
    except KeyboardInterrupt:
        if not _alarm_state["tripped"]:
            raise
        raise VSetValidationError(ERR_ORACLE_EXECUTION_MISMATCH, _TIMEOUT_MESSAGE) from None
    finally:
        _disarm(previous)
        _stop(proc)
        os.chdir(previous_cwd)
        changed = pathguard.drift_since_baseline()
    if changed:
        return ["ERROR"] * len(cases), "oracle import path changed"
    return statuses, text


def grade_test(
    work: Path,
    spec: dict[str, str],
    names: tuple[str, str],
    bundle: tuple[dict[str, str], frozenset[str]],
) -> tuple[str, str]:
    """Grade one id. Candidate calls run in ``work``; assertions run here."""

    statuses, text = grade_cases(work, spec, [names], bundle)
    return statuses[0], text


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
