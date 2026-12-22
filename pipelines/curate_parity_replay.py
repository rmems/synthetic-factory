"""Gate-time replay authentication for native parity records."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import TYPE_CHECKING

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("curate_parity_replay")
    from . import curate_identity
    from .curate_identity_registry import replay_registry_for
    from . import curate_parity_policy as policy
    from .curate_gate_contract import GateError
    from .curate_gate_digest import record_sha256
    from .exact_json_compare import same_exact_json
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "curate_parity_replay"
    )
    import curate_identity
    from curate_identity_registry import replay_registry_for
    import curate_parity_policy as policy
    from curate_gate_contract import GateError
    from curate_gate_digest import record_sha256
    from exact_json_compare import same_exact_json


def _replayed_detail(entry, record):
    detail = entry.get("identity_detail")
    if not isinstance(detail, dict) or not isinstance(detail.get("source"), dict):
        raise GateError("native parity identity needs its complete source mapping")
    return _check_detail_replay(detail, record)


def _check_detail_replay(detail, record):
    source = curate_identity.hash_verified_manifest_source(detail["source"], 0)
    replayed = curate_identity.curate_record(source, registry=_replay_registry(detail))
    if replayed.action != "retained" or not same_exact_json(replayed.mapping, detail):
        raise GateError("native parity identity mapping differs from complete replay")
    if curate_identity.canonical_json(replayed.record) != curate_identity.canonical_json(record):
        raise GateError("native parity source or retained envelope differs from replay")
    return detail


def observation_registry(detail, record):
    """Bind the integrated audit to this output only, never to its whole lane."""
    try:
        _replayed_detail({"identity_detail": detail}, record)
    except GateError as exc:
        raise ValueError(str(exc)) from exc
    return _replay_registry(detail)


def _replay_registry(detail):
    authority = detail.get("parity_authority")
    if authority is None:
        return replay_registry_for(detail)
    if not isinstance(authority, Mapping):
        raise GateError("native parity mapping has no policy authority")
    selected = authority.get("policy_sha256")
    if selected == policy.POLICY_SHA256:
        return curate_identity.default_registry()
    folder, expected = policy.history_entry(selected, policy.historical_registry_digest(detail))
    registry = curate_identity.load_historical_registry(folder / "FACTORY-REGISTRY.json")
    if registry.sha256 != expected:
        raise GateError("historical parity registry differs from sealed bytes")
    return registry


def _check_outer(entry, detail):
    source = detail["source"]
    expected = {
        "source_path": source["path"], "source_line": source["line"],
        "source_hash": source["sha256"], "output_hash": detail["output_sha256"],
        "manifest_entry_sha256": record_sha256(detail),
    }
    for field in ("action", "reason_codes", "record_kind", "classification", "output_id",
                  "id_mappings", "provenance_mappings"):
        expected[field] = detail.get(field)
    actual = {field: entry.get(field) for field in expected}
    if not same_exact_json(actual, expected):
        raise GateError("native parity outer identity fields differ from replay")


def authenticate(entry, record, label):
    try:
        detail = _replayed_detail(entry, record)
        _check_outer(entry, detail)
    except ValueError as exc:
        raise GateError(f"{label}: {exc}") from exc
    return record_sha256(detail)


check_detail_replay = _check_detail_replay
replay_registry = _replay_registry


if __package__:
    _expose_package_sibling(__name__)
