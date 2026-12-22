#!/usr/bin/env python3
"""Rights-export blockers for composed and identity-cleaned trees.

Raw run trees without curation markers stay structural. Curated trees require
complete manifest evidence, including when a manifest is missing or malformed.
Research-only retained records cannot become training-ready.
"""

from __future__ import annotations

import hashlib
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("training_audit_rights")
    from .curate_identity_json import sha256_json
    from .curate_identity_registry import FactoryRegistry, replay_registry_for
    from .curate_parity_policy import historical_registry_digest
    from .rights_mapping import RightsPolicyError
    from .rights_record import (
        ENVELOPE_FIELD,
        invalid_envelope_blocker,
        missing_envelope_blocker,
        research_only_blocker,
        training_export_blockers,
    )
    from .training_audit_rights_coverage import (
        _require_compose_coverage,
        _require_identity_coverage,
    )
    from .training_audit_rights_manifest import (
        _compose_source,
        _load_identity_manifest,
        _load_jsonl_objects,
        _missing_rights_manifest,
        _record_payloads,
        _retained_entries,
        compose_manifest_path,
        identity_manifest_path,
    )
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "training_audit_rights"
    )
    from curate_identity_json import sha256_json
    from curate_identity_registry import FactoryRegistry, replay_registry_for
    from curate_parity_policy import historical_registry_digest
    from rights_mapping import RightsPolicyError
    from rights_record import (
        ENVELOPE_FIELD,
        invalid_envelope_blocker,
        missing_envelope_blocker,
        research_only_blocker,
        training_export_blockers,
    )
    from training_audit_rights_coverage import (
        _require_compose_coverage,
        _require_identity_coverage,
    )
    from training_audit_rights_manifest import (
        _compose_source,
        _load_identity_manifest,
        _load_jsonl_objects,
        _missing_rights_manifest,
        _record_payloads,
        _retained_entries,
        compose_manifest_path,
        identity_manifest_path,
    )

_DEFECT_MISSING = "missing"
_DEFECT_INVALID = "invalid"


def _identity_detail(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    if "source" in entry:
        return entry
    stages = entry.get("stages", ())
    if not isinstance(stages, (list, tuple)):
        raise RightsPolicyError("compose stages must be a sequence")
    details = [stage.get("detail") for stage in stages
               if isinstance(stage, Mapping) and stage.get("lane") == "identity"]
    detail = details[0] if details else {}
    if not isinstance(detail, Mapping):
        raise RightsPolicyError("identity detail must be an object")
    return detail


def _replay_envelope(mapping: Mapping, registry, *, composed: bool):
    if __package__:
        from .compose_curated_rights import replay_composed_identity
        from .curate_identity import replay_identity_mapping
    else:
        from compose_curated_rights import replay_composed_identity
        from curate_identity import replay_identity_mapping
    if composed:
        return replay_composed_identity(mapping, registry=registry)
    replay = replay_identity_mapping(mapping, registry)
    return replay.mapping.get(ENVELOPE_FIELD)


def _outer_source(entry: Mapping) -> tuple[object, object, object]:
    if "source" in entry:
        source = entry["source"]
        if not isinstance(source, Mapping):
            raise RightsPolicyError("identity source must be an object")
        return source.get("path"), source.get("line"), entry.get("output_id")
    return entry.get("source_path"), entry.get("source_line"), entry.get("output_id")


def _require_bound_identity_proof(entry: Mapping, mapping: Mapping) -> None:
    source = mapping.get("source")
    if not isinstance(source, Mapping):
        raise RightsPolicyError("identity proof lacks source coordinates")
    inner = (source.get("path"), source.get("line"), mapping.get("output_id"))
    if inner != _outer_source(entry):
        raise ValueError("identity proof is not bound to the audited entry")


def _envelopes_match(entry: Mapping, envelope: Mapping, expected: object) -> bool:
    digest = sha256_json(expected)
    return (
        sha256_json(envelope) == digest
        and sha256_json(entry.get(ENVELOPE_FIELD, envelope)) == digest
    )


def _entry_defect(entry: Mapping, registry) -> str | None:
    mapping = _identity_detail(entry)
    envelope = mapping.get(ENVELOPE_FIELD)
    if not isinstance(envelope, Mapping):
        return _DEFECT_MISSING
    try:
        expected = _replay_envelope(mapping, registry, composed="source" not in entry)
        _require_bound_identity_proof(entry, mapping)
    except ValueError:
        return _DEFECT_INVALID
    if not _envelopes_match(entry, envelope, expected):
        return _DEFECT_INVALID
    exportable, _ = training_export_blockers(envelope)
    return None if exportable else "research"


def _entry_audit(
    entries: Sequence[Mapping[str, Any]], registry: FactoryRegistry
) -> tuple[list[str], FactoryRegistry | None]:
    counts = Counter(_entry_defect(entry, registry) for entry in _retained_entries(entries))
    render = {
        _DEFECT_MISSING: missing_envelope_blocker,
        _DEFECT_INVALID: invalid_envelope_blocker,
        "research": research_only_blocker,
    }
    blockers = [formatter(counts[kind]) for kind, formatter in render.items() if counts[kind]]
    authenticated = not counts[_DEFECT_INVALID] and not counts[_DEFECT_MISSING]
    return blockers, registry if authenticated else None


def _identity_tree_audit(path: Path, payload: bytes, files: Mapping[str, bytes]) -> RightsAudit:
    # Import at use time: identity attaches rights while constructing its mappings.
    if __package__:
        from .curate_identity import validate_identity_tree
    else:
        from curate_identity import validate_identity_tree
    entries = _load_identity_manifest(payload)
    pinned = historical_registry_digest(entries[0])
    verified = validate_identity_tree(
        path.parent, expected_registry_digest=replay_registry_for(entries[0]).sha256,
        expected_manifest_digest=hashlib.sha256(payload).hexdigest(),
    )
    _require_identity_coverage(entries, files)
    blockers, authority = _entry_audit(entries, verified)
    if pinned is not None and not blockers:
        blockers.append(research_only_blocker(len(_retained_entries(entries))))
    return RightsAudit(tuple(blockers), hashlib.sha256(payload).hexdigest(), registry=authority)


def _compose_registry(entries) -> FactoryRegistry:
    details = [_identity_detail(entry) for entry in _retained_entries(entries)]
    pins = {historical_registry_digest(detail) for detail in details}
    if len(pins) > 1:
        raise RightsPolicyError("composed entries have mixed registry pins")
    return replay_registry_for(details[0] if details else {})


@dataclass(frozen=True)
class RightsAudit:
    """A rights decision bound to one captured manifest byte sequence."""

    blockers: tuple[str, ...]
    manifest_sha256: str | None = None
    source_run: Path | None = None
    compose_sha256: str | None = None
    registry: FactoryRegistry | None = None


def _captured_manifest_audit(run_dir: Path, path: Path, files, composed: bool) -> RightsAudit:
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if composed:
        source_run, compose_digest = _compose_source(run_dir)
        entries = _load_jsonl_objects(payload)
        records = _record_payloads(run_dir) if files is None else files
        _require_compose_coverage(entries, records, source_run)
        blockers, registry = _entry_audit(entries, _compose_registry(entries))
        return RightsAudit(tuple(blockers), digest, source_run, compose_digest, registry)
    records = _record_payloads(run_dir) if files is None else files
    return _identity_tree_audit(path, payload, records)


def capture_rights_audit(run_dir: Path, files: Mapping[str, bytes] | None = None) -> RightsAudit:
    """Capture and audit rights evidence once, before scanning record payloads."""
    run_dir = Path(run_dir)
    compose_path = compose_manifest_path(run_dir)
    identity_path = identity_manifest_path(run_dir)
    path = compose_path or identity_path
    if path is None:
        blockers = (missing_envelope_blocker(1),) if _missing_rights_manifest(run_dir) else ()
        return RightsAudit(blockers)
    try:
        return _captured_manifest_audit(run_dir, path, files, compose_path is not None)
    except (OSError, ValueError):
        return RightsAudit((invalid_envelope_blocker(1),))


def collect_rights_blockers(run_dir: Path) -> list[str]:
    """Return rights blockers without exposing the captured audit metadata."""
    return list(capture_rights_audit(run_dir).blockers)


if __package__:
    _expose_package_sibling(__name__)
