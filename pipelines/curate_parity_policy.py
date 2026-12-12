"""Independently sealed native parity authority for research-only assembly."""
from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling
    _assert_direct_sibling("curate_parity_policy")
    from . import curate_identity_json as _json
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)("curate_parity_policy")
    import curate_identity_json as _json

POLICY_PATH = Path(__file__).resolve().parents[1] / "schemas/parity-source-policy-v1.json"
# Reviewed together with the producer closure; update only after combined source freeze.
POLICY_SHA256 = "99007b6686e87b1e79b4367534127456b3440fd84d4b46ebf3421df9c0adb00c"
KINDS = frozenset({"hardware_parity", "nir_equivalence"})
FACTORIES = frozenset({"hardware-parity-spike-trajectories", "nir-cross-runtime-equivalence"})
# One sealed policy can outlive several registry revisions. Store its bytes once.
HISTORY = {
    "045b64943d9ae472939c05c52108817785b77c9ea71f80fe3d0602f1d7bccf2b": {
        "7e6ef2611b857b3f56745d382ee911ab508638845d3c2a7ab5e7ba21d294da94":
            "c39669bc27ddec33c044a25209b62f057aebf542",
        "b05757594353fb9c07575edce2b5b34895e321724d0c869a6f5f2a4bb1393e66":
            "db679c2785958aefe85ecf2042da043cf78a9253",
    },
    "88af083ff8c4ab5e1b40f173f85074e50d09e67ca64137e95a75cab2802bd3c3": {
        "de327a1550c049b4890e246ecbb1ebf44591a357f235c85f0b3c7641e87df6ea":
            "3b231f459d513e673529df0631ac9c66d313ea0b",
    },
}
REGISTRY_HISTORY = {pin: commit for entries in HISTORY.values() for pin, commit in entries.items()}


class ParityPolicyError(ValueError):
    """Parity research authority or source validation failed."""


def load_policy(path=POLICY_PATH):
    return _load_sealed_policy(path, POLICY_SHA256)


def _load_sealed_policy(path, expected_digest):
    try:
        payload = Path(path).read_bytes()
        if hashlib.sha256(payload).hexdigest() != expected_digest:
            raise ParityPolicyError("parity policy differs from independently reviewed bytes")
        return _json.strict_json_loads(payload.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ParityPolicyError(f"parity policy unreadable or invalid: {exc}") from exc


def historical_registry_digest(detail):
    """Read an allowlisted registry pin from an identity mapping."""
    binding = detail.get("registry")
    digest = binding.get("sha256") if isinstance(binding, Mapping) else None
    return digest if isinstance(digest, str) and digest in REGISTRY_HISTORY else None


def history_entry(policy_digest, registry_digest):
    """Resolve only explicitly sealed historical parity registry snapshots."""
    if not isinstance(policy_digest, str) or policy_digest not in HISTORY:
        raise ParityPolicyError("unreviewed historical parity policy")
    registries = HISTORY[policy_digest]
    if not isinstance(registry_digest, str) or registry_digest not in registries:
        raise ParityPolicyError("unreviewed historical parity policy and registry combination")
    commit = registries[registry_digest]
    return POLICY_PATH.parent / "parity-history" / commit, registry_digest


def _reviewed_policy(policy_digest):
    if policy_digest == POLICY_SHA256:
        return load_policy()
    if not isinstance(policy_digest, str) or policy_digest not in HISTORY:
        raise ParityPolicyError("unreviewed historical parity policy")
    folder = POLICY_PATH.parent / "parity-history" / next(iter(HISTORY[policy_digest].values()))
    return _load_sealed_policy(folder / POLICY_PATH.name, policy_digest)


def reviewed_row(kind, policy_digest=None):
    policy_digest = POLICY_SHA256 if policy_digest is None else policy_digest
    for row in _reviewed_policy(policy_digest)["rows"]:
        if row["record_kinds"] == [kind]:
            return dict(row, parity_policy_sha256=policy_digest)
    raise ParityPolicyError("unreviewed native parity kind")


def _representation(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_registry_row(raw, *, allow_historical=False):
    if not isinstance(raw, Mapping):
        raise ParityPolicyError("parity registry row must be an object")
    _require_current_digest(raw, allow_historical)
    expected = reviewed_row(_single_kind(raw), raw.get("parity_policy_sha256"))
    if _representation(dict(raw)) != _representation(expected):
        raise ParityPolicyError("parity registry row drifts from independently sealed policy")


def _require_current_digest(raw, allow_historical):
    if raw.get("parity_policy_sha256") != POLICY_SHA256 and not allow_historical:
        raise ParityPolicyError("live parity registry requires the current sealed policy")


def _single_kind(raw):
    kinds = raw.get("record_kinds")
    if not isinstance(kinds, list) or len(kinds) != 1:
        raise ParityPolicyError("parity registry requires exactly one reviewed kind")
    return kinds[0]


def claims_parity_route(raw):
    if not isinstance(raw, Mapping):
        return False
    return (
        raw.get("source_type") == "frontier_session"
        or "parity_policy_sha256" in raw
        or _canonical_parity_path(raw)
        or _declares_parity_kind(raw)
    )


def _canonical_parity_path(raw):
    """The row's path_id is one of the sealed factory paths."""
    path = raw.get("path_id")
    return isinstance(path, str) and path in FACTORIES


def _declares_parity_kind(raw):
    """The row names at least one record kind this policy covers."""
    kinds = raw.get("record_kinds")
    return isinstance(kinds, list) and any(
        kind in KINDS for kind in kinds if isinstance(kind, str)
    )


def require_row(row, kind):
    if row is None:
        raise ParityPolicyError("native parity source directory has no reviewed authority")
    expected = reviewed_row(kind, row.parity_policy_sha256)
    actual = {key: getattr(row, key, None) for key in expected}
    actual["record_kinds"] = sorted(actual["record_kinds"])
    actual["allowed_curation_lanes"] = list(actual["allowed_curation_lanes"])
    actual["provenance_contract_by_kind"] = dict(actual["provenance_contract_by_kind"])
    validate_registry_row(actual, allow_historical=True)


if __package__:
    _expose_package_sibling(__name__)
