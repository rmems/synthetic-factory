"""Forward parent patches and callbacks into the candidate child.

Assertions stay in this process. ``unittest.mock.patch`` therefore mutates
modules here, while candidate code runs elsewhere. Module writes, stdlib
patches, and values that are not JSON cross the boundary; the child can call
those values back, and it still cannot report a pass.
"""

from __future__ import annotations

import contextlib
import functools
import importlib.machinery
import json
import logging
import operator
import sys
import types
import unittest.mock
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, cast

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_bridge")
    from . import vset_oracle_shape as shape
    from . import vset_oracle_values as values
    from .vset_oracle_codec import encode as _encode
    from .vset_oracle_rebuild import exception_chain as _exception_chain
    from .vset_oracle_record import diagnostic_text as _diagnostic_text
    from .vset_oracle_record import live_collaborator as _live_collaborator
    from .vset_oracle_record import receive as _receive_replies
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_bridge"
    )
    import vset_oracle_shape as shape
    import vset_oracle_values as values
    from vset_oracle_codec import encode as _encode
    from vset_oracle_rebuild import exception_chain as _exception_chain
    from vset_oracle_record import diagnostic_text as _diagnostic_text
    from vset_oracle_record import live_collaborator as _live_collaborator
    from vset_oracle_record import receive as _receive_replies

_REPLY_LIMIT = 1_000_000
_SPAN_MAX = 256
_PATCH_CLASS = cast(shape.PatchHooks, type(unittest.mock.patch.object(sys, "stdout")))


class _ModuleClient(Protocol):
    def set_attr(self, oid: int, name: str, value: object) -> None: ...
    def delete_attr(self, oid: int, name: str) -> None: ...


class RemoteModule(types.ModuleType):
    """Candidate module whose attribute writes reach the child."""

    def __init__(self, name: str, client: _ModuleClient) -> None:
        super().__init__(name)
        self._vset_client = client
        self._vset_remote = True
        self._vset_live = False
        self._vset_oid = 0

    def __setattr__(self, name: str, value: object) -> None:
        if not self.__dict__.get("_vset_live"):
            super().__setattr__(name, value)
            return
        if name.startswith("_vset_"):
            super().__setattr__(name, value)
            return
        self._vset_client.set_attr(self._vset_oid, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        live = self.__dict__.get("_vset_live")
        if live and not name.startswith("_vset_"):
            self._vset_client.delete_attr(self._vset_oid, name)
        try:
            super().__delattr__(name)
        except AttributeError:
            if live:
                return
            raise


def remote_module(spec: importlib.machinery.ModuleSpec, client: _ModuleClient) -> RemoteModule:
    return RemoteModule(spec.name, client)


def _read_line(stdout: object) -> object:
    line = stdout.readline(_REPLY_LIMIT)  # type: ignore[attr-defined]
    if not line:
        raise values.BadWorkerReply("oracle worker exited")
    if len(line) >= _REPLY_LIMIT:
        raise _invalid_span()
    return json.loads(line)


def _invalid_span() -> EOFError:
    return values.BadWorkerReply("oracle worker reply is too large")


def _integer(value: object, error: EOFError) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise error
    return value


def _span_bounds(count: int) -> int:
    if not 1 <= count <= _SPAN_MAX:
        raise _invalid_span()
    return count


def _span_count(count: object) -> int:
    return _span_bounds(_integer(count, _invalid_span()))


def _span_piece(stdout: object) -> str:
    match _read_line(stdout):
        case {"data": str(data)}:
            return data
    raise _invalid_span()


def _join_span(stdout: object, count: object) -> object:
    parts = [_span_piece(stdout) for _ in range(_span_count(count))]
    return json.loads("".join(parts))


def _read_reply(stdout: object) -> object:
    try:
        message = _read_line(stdout)
        if isinstance(message, dict) and message.get("kind") == "span":
            return _join_span(stdout, message.get("n"))
        return message
    except (ValueError, RecursionError, OSError) as exc:
        raise values.BadWorkerReply("invalid worker JSON") from exc


def _send(proc: object, payload: dict[str, object]) -> None:
    if proc.poll() is not None:  # type: ignore[attr-defined]
        raise values.BadWorkerReply("oracle worker exited")
    stdin = proc.stdin  # type: ignore[attr-defined]
    if stdin is None:
        raise values.BadWorkerReply("oracle worker exited")
    try:
        stdin.write(json.dumps(payload) + "\n")
        stdin.flush()
    except OSError as exc:
        raise values.BadWorkerReply("cannot send worker request") from exc


def exchange(client: object, payload: dict[str, object]) -> object:
    """Send one request, answering any callbacks the child makes while it runs."""

    proc = client.proc  # type: ignore[attr-defined]
    _send(proc, payload)
    return _receive(client, proc)


def _relay(reply: dict[str, object]) -> bool:
    kind = reply.get("kind")
    if kind == "stdout":
        sys.stdout.write(_diagnostic_text(reply, "text"))
        return True
    if kind == "log":
        logging.getLogger(_diagnostic_text(reply, "name")).log(
            _integer(reply.get("level"), values.BadWorkerReply("invalid worker log level")),
            _diagnostic_text(reply, "msg"),
        )
        return True
    return False


def _receive(client: object, proc: object) -> object:
    return _receive_replies(client, proc, (_read_reply, _send, _answer, _relay))


def _answer(client: object, message: dict[str, object]) -> dict[str, object]:
    invoke = _callback_request(client, message)
    try:
        result = invoke()
    except Exception as exc:  # noqa: BLE001 - transport arbitrary callback errors to the child
        return {
            "cb_result": True,
            "ok": False,
            "type": type(exc).__name__,
            "chain": _exception_chain(exc),
            "args": [_encode(arg) for arg in exc.args],
            "message": str(exc),
        }
    return {"cb_result": True, "ok": True, "value": _encode(result)}


def _positional(client: object, message: dict[str, object]) -> list[object]:
    args = message.get("args")
    if not isinstance(args, list):
        raise values.BadWorkerReply("invalid callback arguments")
    return [values.interpret(client, item) for item in args]


def _named(client: object, message: dict[str, object]) -> dict[str, object]:
    kwargs = message.get("kwargs")
    if not isinstance(kwargs, dict):
        raise values.BadWorkerReply("invalid callback keywords")
    return {str(key): values.interpret(client, item) for key, item in kwargs.items()}


_MOCK_SETTINGS = {
    "configure_mock",
    "attach_mock",
    "mock_add_spec",
    "reset_mock",
    "side_effect",
    "return_value",
}
_PROTOCOL = {
    "__iter__",
    "__next__",
    "__len__",
    "__getitem__",
    "__contains__",
}


def _closed_name(name: str) -> bool:
    if name in _PROTOCOL:
        return False
    return name.startswith(("_", "assert_")) or name in _MOCK_SETTINGS


def _read_collaborator(target: object, name: str) -> object:
    if _closed_name(name):
        raise AttributeError(name)
    # Protocol dunders stay open on every callback. Generators and map/filter/zip
    # are not live collaborators, and their other attributes stay closed.
    if name not in _PROTOCOL and not _live_collaborator(target):
        raise AttributeError(name)
    return getattr(target, name)


def _write_collaborator(target: object, name: str, value: object) -> None:
    if not _live_collaborator(target):
        raise AttributeError(name)
    if _closed_name(name):
        raise AttributeError(name)
    setattr(target, name, value)


def _callback_target(message: dict[str, object]) -> object:
    key = _integer(message.get("cb"), values.BadWorkerReply("invalid callback key"))
    try:
        return values.take_callback(key)
    except KeyError as exc:
        raise values.BadWorkerReply("unknown callback key") from exc


def _callback_request(client: object, message: dict[str, object]) -> Callable[[], object]:
    target = _callback_target(message)
    op = message.get("op")
    if op == "call":
        args = _positional(client, message)
        kwargs = _named(client, message)
        return functools.partial(operator.call, cast(Callable[..., object], target), *args, **kwargs)
    attr = message.get("attr")
    if not isinstance(attr, str):
        raise values.BadWorkerReply("invalid callback attribute")
    if op == "get":
        return functools.partial(_read_collaborator, target, attr)
    if op == "set":
        value = values.interpret(client, message.get("value"))
        return functools.partial(_write_collaborator, target, attr, value)
    raise values.BadWorkerReply("invalid callback operation")


def install_patches(client: object) -> tuple[shape.PatchMethods, shape.PatchMethods]:
    """Mirror stdlib ``mock.patch`` targets into the child for one test."""

    patch_cls = _PATCH_CLASS
    saved = (patch_cls.__enter__, patch_cls.__exit__)

    def enter(self: object) -> object:
        entered = saved[0](self)
        try:
            _mirror(client, self, True)
        except Exception:
            saved[1](self, None, None, None)
            raise
        return entered

    def leave(self: object, exc_type: object, exc: object, tb: object) -> object:
        # A disconnected worker must not prevent local patch restoration.
        with contextlib.suppress(Exception):
            _mirror(client, self, False)
        return saved[1](self, exc_type, exc, tb)

    patch_cls.__enter__ = enter
    patch_cls.__exit__ = leave
    return saved, shape.install_dict_patches(client)


def restore_patches(saved: tuple[shape.PatchMethods, shape.PatchMethods]) -> None:
    attr, mapping = saved
    _PATCH_CLASS.__enter__ = attr[0]
    _PATCH_CLASS.__exit__ = attr[1]
    shape.restore_dict_patches(mapping)


def _child_module(name: str) -> bool:
    root = name.split(".", 1)[0]
    return root in sys.stdlib_module_names


def _mirror(client: object, patcher: object, install: bool) -> None:
    name = _module_name(patcher)
    if name is None or not _child_module(name):
        return
    # Prints already relay to the parent's current sys.stdout.
    if name == "sys" and patcher.attribute in {"stdout", "stderr"}:  # type: ignore[attr-defined]
        return
    token = id(patcher)
    if not install:
        client.unpatch_module(token)  # type: ignore[attr-defined]
        return
    # patch() leaves self.new as DEFAULT and stores the mock on the target.
    target = patcher.target  # type: ignore[attr-defined]
    current = getattr(target, patcher.attribute)  # type: ignore[attr-defined]
    client.patch_module(name, patcher.attribute, current, token)  # type: ignore[attr-defined]


def _module_name(patcher: object) -> str | None:
    target = getattr(patcher, "target", None)
    if getattr(target, "_vset_remote", False):
        return None
    if not isinstance(target, types.ModuleType):
        return None
    name = getattr(target, "__name__", None)
    if isinstance(name, str) and name:
        return name
    return None


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
