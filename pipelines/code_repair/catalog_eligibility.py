"""Authoritative eval exclusions and frozen split checks for python-repair-v2."""

from pathlib import Path

from . import catalog, catalog_check
from . import vocabulary as cv
from ._contract import bind_import_twin

if __name__.startswith("pipelines."):
    from ..task_gate.denylist import Denylist, load_denylist
    from ..task_gate.vocabulary import GateRefusal
else:
    from task_gate.denylist import Denylist, load_denylist
    from task_gate.vocabulary import GateRefusal

DENYLIST_SHA256 = "89337a1af94e81bc0a4fe8e7ac1dcbe35bef3e7e9bff0611a0bbf4202193b7cd"
SPLIT_POLICY_SHA256 = "89401d6eae3f971376aae4def58b491a1f7649e55319b1c6f7e2fa62455627aa"


def exclusions(path: Path | None = None) -> Denylist:
    denied = load_denylist(path)
    if denied.sha256 != DENYLIST_SHA256:
        raise ValueError(f"review the changed eval denylist before rebuilding: {denied.sha256}")
    return denied


def require_eligible(loaded: catalog.Catalog) -> None:
    try:
        denied = exclusions()
    except (GateRefusal, ValueError) as exc:
        raise cv.RepairRefusal(cv.FINDING_CATALOG_FIELD_INVALID, str(exc)) from exc
    cv.refuse_when(loaded.meta["denylist_sha256"] != denied.sha256, cv.FINDING_CATALOG_FIELD_INVALID,
                   "catalog lineage does not identify the reviewed denylist")
    cv.refuse_when(any(p.program_id in denied for p in loaded.programs),
                   cv.FINDING_CATALOG_FIELD_INVALID, "catalog contains an excluded program")
    cv.refuse_when(loaded.meta.get("split_policy_sha256") != SPLIT_POLICY_SHA256,
                   cv.FINDING_SPLIT_POLICY_INVALID, "v2 must retain the frozen split policy")
    findings = catalog_check.catalog_structure_findings(loaded)
    cv.refuse_when(bool(findings), cv.FINDING_CATALOG_FIELD_INVALID,
                   f"v2 group or split differs from the frozen assignment: {findings[:1]}")


bind_import_twin(__name__)
