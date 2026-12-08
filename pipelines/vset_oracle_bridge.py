"""Forward parent patches and callbacks into the candidate child.

Assertions stay in this process. ``unittest.mock.patch`` therefore mutates
modules here, while candidate code runs elsewhere. Module writes, stdlib
patches, and values that are not JSON cross the boundary; the child can call
those values back, and it still cannot report a pass.
"""

from __future__ import annotations

import importlib.machinery
import json
import logging
import sys
import types
import unittest.mock
from typing import Any, cast

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_bridge")
    from .vset_oracle_codec import encode as _encode
    from .vset_oracle_rebuild import exception_chain as _exception_chain
    from .vset_oracle_record import live_collaborator as _live_collaborator
    from .vset_oracle_record import receive as _receive_replies
    from . import vset_oracle_shape as shape
    from . import vset_oracle_values as values
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_bridge"
    )
    from vset_oracle_codec import encode as _encode
    from vset_oracle_rebuild import exception_chain as _exception_chain
    from vset_oracle_record import live_collaborator as _live_collaborator
    from vset_oracle_record import receive as _receive_replies
    import vset_oracle_shape as shape
    import vset_oracle_values as values

_REPLY_LIMIT = 1_000_000
_SPAN_MAX = 256


class RemoteModule(types.ModuleType):
    """Candidate module whose attribute writes reach the child."""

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
        if live:
            if not name.startswith("_vset_"):
                self._vset_client.delete_attr(self._vset_oid, name)
        try:
            super().__delattr__(name)
        except AttributeError:
            if live:
                return
            raise


def remote_module(spec: importlib.machinery.ModuleSpec, client: object) -> RemoteModule:
    module = RemoteModule(spec.name)
    module._vset_client = client
    module._vset_remote = True
    module._vset_live = False
    module._vset_oid = 0
    return module


def _read_line(stdout: object) -> object:
    line = stdout.readline(_REPLY_LIMIT)  # type: ignore[attr-defined]
    if not line:
        raise EOFError("oracle worker exited")
    if len(line) >= _REPLY_LIMIT:
        raise EOFError("oracle worker reply is too large")
    return json.loads(line)


def _span_int(count: object) -> int:
    if isinstance(count, bool):
        raise EOFError("oracle worker reply is too large")
    if not isinstance(count, int):
        raise EOFError("oracle worker reply is too large")
    return count


def _span_bounds(count: int) -> int:
    if count < 1:
        raise EOFError("oracle worker reply is too large")
    if count > _SPAN_MAX:
        raise EOFError("oracle worker reply is too large")
    return count


def _span_count(count: object) -> int:
    return _span_bounds(_span_int(count))


def _span_piece(stdout: object) -> str:
    piece = _read_line(stdout)
    if not isinstance(piece, dict):
        raise EOFError("oracle worker reply is too large")
    data = piece.get("data")
    if not isinstance(data, str):
        raise EOFError("oracle worker reply is too large")
    return data


def _join_span(stdout: object, count: object) -> object:
    parts = [_span_piece(stdout) for _ in range(_span_count(count))]
    return json.loads("".join(parts))


def _read_reply(stdout: object) -> object:
    message = _read_line(stdout)
    if isinstance(message, dict) and message.get("kind") == "span":
        return _join_span(stdout, message.get("n"))
    return message


def _send(proc: object, payload: dict[str, object]) -> None:
    if proc.poll() is not None:  # type: ignore[attr-defined]
        raise EOFError("oracle worker exited")
    stdin = proc.stdin  # type: ignore[attr-defined]
    if stdin is None:
        raise EOFError("oracle worker exited")
    stdin.write(json.dumps(payload) + "\n")
    stdin.flush()


def exchange(client: object, payload: dict[str, object]) -> object:
    """Send one request, answering any callbacks the child makes while it runs."""

    proc = client.proc  # type: ignore[attr-defined]
    _send(proc, payload)
    return _receive(client, proc)


def _relay(reply: dict[str, object]) -> bool:
    kind = reply.get("kind")
    if kind == "stdout":
        sys.stdout.write(str(reply.get("text", "")))
        return True
    if kind == "log":
        logging.getLogger(str(reply.get("name", ""))).log(
            int(reply.get("level", 0)),  # type: ignore[arg-type]
            str(reply.get("msg", "")),
        )
        return True
    return False


def _receive(client: object, proc: object) -> object:
    return _receive_replies(client, proc, (_read_reply, _send, _answer, _relay))


def _answer(client: object, message: dict[str, object]) -> dict[str, object]:
    try:
        encoded = _encode(_invoke(client, message))
    except Exception as exc:
        return {
            "cb_result": True,
            "ok": False,
            "type": type(exc).__name__,
            "chain": _exception_chain(exc),
            "args": [_encode(arg) for arg in exc.args],
            "message": str(exc),
        }
    return {"cb_result": True, "ok": True, "value": encoded}


def _positional(client: object, message: dict[str, object]) -> list[object]:
    args = message.get("args")
    if not isinstance(args, list):
        return []
    return [values.interpret(client, item) for item in args]


def _named(client: object, message: dict[str, object]) -> dict[str, object]:
    kwargs = message.get("kwargs")
    if not isinstance(kwargs, dict):
        return {}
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
    if name.startswith("_"):
        return True
    if name.startswith("assert_"):
        return True
    return name in _MOCK_SETTINGS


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


def _invoke(client: Any, message: dict[str, object]) -> Any:
    target = cast(Any, values.take_callback(int(message["cb"])))  # type: ignore[arg-type]
    op = message.get("op")
    if op == "get":
        return _read_collaborator(target, str(message.get("attr")))
    if op == "set":
        _write_collaborator(target, str(message.get("attr")), values.interpret(client, message.get("value")))
        return None
    if op != "call":
        raise TypeError("oracle callback is not readable")
    return target(*_positional(client, message), **_named(client, message))


class _ContextProxy:
    """Public patch proxy whose context transitions use the instrumented patcher."""

    def __init__(self, patcher: Any) -> None:
        self._patcher = patcher

    def __call__(self, *args: object, **kwargs: object) -> object:
        return self._patcher(*args, **kwargs)

    def __getattr__(self, name: str) -> object:
        return getattr(self._patcher, name)

    def __enter__(self) -> object:
        return self._patcher.__enter__()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> object:
        return self._patcher.__exit__(exc_type, exc, tb)


def _instrument_module_patch(client: Any, patcher: Any) -> Any:
    raw_enter = patcher.__enter__
    raw_exit = patcher.__exit__

    def enter() -> object:
        entered = raw_enter()
        try:
            _mirror(client, patcher, True)
        except Exception:
            raw_exit(None, None, None)
            raise
        return entered

    def leave(*args: object) -> object:
        _mirror(client, patcher, False)
        return raw_exit(*args)

    patcher.__enter__ = enter
    patcher.__exit__ = leave
    return patcher


def _instrument_dict_patch(client: Any, patcher: Any) -> Any:
    raw_enter = patcher.__enter__
    raw_exit = patcher.__exit__
    enter_saved = (lambda _patcher: raw_enter(), None)
    leave_saved = (None, lambda _patcher, *args: raw_exit(*args))

    def enter() -> object:
        return shape.enter_environ(enter_saved, client, patcher)

    def leave(*args: object) -> object:
        return shape.leave_environ(leave_saved, client, patcher, args)

    patcher.__enter__ = enter
    patcher.__exit__ = leave
    return patcher


def _proxied_factory(factory: Any, instrument: Any) -> Any:
    def build(*args: object, **kwargs: object) -> _ContextProxy:
        return _ContextProxy(instrument(factory(*args, **kwargs)))

    return build


def install_patches(client: Any) -> Any:
    """Mirror stdlib ``mock.patch`` targets into the child for one test."""

    real_patch = unittest.mock.patch
    def module_patch(patcher):
        return _instrument_module_patch(client, patcher)

    def dict_patch(patcher):
        return _instrument_dict_patch(client, patcher)

    def patched(*args: object, **kwargs: object) -> _ContextProxy:
        return _ContextProxy(module_patch(real_patch(*args, **kwargs)))

    patched.object = _proxied_factory(real_patch.object, module_patch)
    patched.dict = _proxied_factory(real_patch.dict, dict_patch)
    patched.multiple = _proxied_factory(real_patch.multiple, module_patch)
    patched.stopall = real_patch.stopall
    patched.TEST_PREFIX = real_patch.TEST_PREFIX
    unittest.mock.patch = patched
    return real_patch


def restore_patches(saved: Any) -> None:
    unittest.mock.patch = saved


def _child_module(name: str) -> bool:
    root = name.split(".", 1)[0]
    return root in sys.stdlib_module_names


def _mirror(client: object, patcher: object, install: bool) -> None:
    name = _module_name(patcher)
    if name is None or not _child_module(name):
        return
    # Prints already relay to the parent's current sys.stdout.
    if name == "sys":
        if patcher.attribute in {"stdout", "stderr"}:  # type: ignore[attr-defined]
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
    if isinstance(name, str):
        if name != "":
            return name
    return None


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
