"""Plain snapshots of namedtuples and simple parent objects.

``vset_oracle_codec`` imports this module. Codec helpers are loaded lazily
so the two files do not import each other at module scope.
"""

from __future__ import annotations

import sys
from importlib import import_module
from typing import TYPE_CHECKING

if __package__:  # pragma: no cover - package-child import path
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("vset_oracle_record")
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "vset_oracle_record"
    )

if __package__:
    from .vset_oracle_rebuild import live_collaborator, value_runtime
elif not TYPE_CHECKING:
    from vset_oracle_rebuild import live_collaborator, value_runtime


def _codec():
    # Resolve after the codec finishes importing this module.
    if __package__:
        return import_module(".vset_oracle_codec", __package__)
    return import_module("vset_oracle_codec")


class _Unplain:
    pass


_UNPLAIN = _Unplain()


def _plain_field(value: object) -> object:
    if value is None or type(value) in {bool, int, float, str, tuple}:
        return _codec().encode(value)
    return _UNPLAIN


def _tuple_subclass(value: object) -> bool:
    return isinstance(value, tuple) and value.__class__ is not tuple


def _name_tuple(fields: object) -> tuple[str, ...] | None:
    if not isinstance(fields, tuple) or not fields:
        return None
    names: list[str] = []
    for name in fields:
        if not isinstance(name, str):
            return None
        names.append(name)
    return tuple(names)


def _encoded_items(value: tuple[object, ...]) -> list[object] | None:
    encoded: list[object] = []
    for item in value:
        try:
            encoded.append(_codec().encode(item))
        except Exception:
            return None
    return encoded


def _namedtuple_record(value: object) -> dict[str, object] | None:
    if not _tuple_subclass(value):
        return None
    fields = _name_tuple(getattr(value, "_fields", None))
    if fields is None:
        return None
    items = _encoded_items(value)  # type: ignore[arg-type]
    if items is None:
        return None
    return {"namedtuple": type(value).__name__, "fields": list(fields), "items": items}


def _public_attr(value: object, key: str) -> object:
    try:
        return getattr(value, key)
    except Exception:
        return _UNPLAIN


def _field(value: object, key: str) -> object:
    if key.startswith("_"):
        return None
    item = _public_attr(value, key)
    if item is _UNPLAIN:
        return None
    if callable(item):
        return None
    return _plain_field(item)


def _collect_fields(value: object) -> dict[str, object] | None:
    fields: dict[str, object] = {}
    for key in dir(value):
        encoded = _field(value, key)
        if encoded is _UNPLAIN:
            return None
        if encoded is None:
            continue
        fields[key] = encoded
    return fields


def _object_record(value: object) -> dict[str, object] | None:
    if live_collaborator(value):
        return None
    if callable(value):
        return None
    fields = _collect_fields(value)
    if not fields:
        return None
    return {"record": fields}


def diagnostic_text(reply: dict[str, object], key: str) -> str:
    value = reply.get(key)
    if not isinstance(value, str):
        raise value_runtime().BadWorkerReply("invalid worker diagnostic text")
    return value


def receive(client: object, proc: object, ops: tuple[object, object, object, object]) -> object:
    """Read worker replies, relaying prints and logs before the final value."""

    read_reply, send, answer, relay = ops
    stdout = proc.stdout  # type: ignore[attr-defined]
    if stdout is None:
        raise EOFError("oracle worker exited")
    while True:
        reply = read_reply(stdout)  # type: ignore[operator]
        if not isinstance(reply, dict):
            return value_runtime().interpret_response(client, reply)
        if relay(reply):  # type: ignore[operator]
            continue
        if reply.get("kind") == "callback":
            send(proc, answer(client, reply))  # type: ignore[operator]
            continue
        return value_runtime().interpret_response(client, reply)


def data_record(value: object) -> dict[str, object] | None:
    """Field snapshot for a namedtuple or a simple data object."""

    recorded = _namedtuple_record(value)
    if recorded is not None:
        return recorded
    return _object_record(value)


if __package__:  # pragma: no cover - package-child import path
    _expose_package_sibling(__name__)
