"""Authenticate native parity observations without conferring training rights."""
from __future__ import annotations

import copy
import sys
from collections.abc import Mapping

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling
    _assert_direct_sibling("curate_parity")
    from . import curate_parity_policy as policy
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)("curate_parity")
    import curate_parity_policy as policy


def _identity_dependencies():
    if __package__:
        from . import curate_identity_json as json_module
        from . import curate_identity_materialize as materialize
        from . import curate_identity_registry as registry
        from . import curate_identity_sources as sources
    else:
        import curate_identity_json as json_module
        import curate_identity_materialize as materialize
        import curate_identity_registry as registry
        import curate_identity_sources as sources
    return json_module, materialize, registry, sources


def _current_stamps(kind):
    if __package__:
        from . import hardware_parity_provenance, nir_equivalence_provenance
    else:
        import hardware_parity_provenance
        import nir_equivalence_provenance
    module = {"hardware_parity": hardware_parity_provenance,
              "nir_equivalence": nir_equivalence_provenance}[kind]
    return module.catalog_provenance_stamps()


def _record_kind(record):
    if not isinstance(record, Mapping):
        raise policy.ParityPolicyError("native parity record must be an object")
    kind = record.get("record_kind")
    if not isinstance(kind, str) or kind not in policy.KINDS:
        raise policy.ParityPolicyError("native parity kind is missing or invalid")
    return kind


def _require_payload_factory(record, row):
    metadata = record.get("meta")
    if not isinstance(metadata, Mapping) or metadata.get("factory") != row.payload_factory:
        raise policy.ParityPolicyError("native parity payload factory differs from source directory")


def _require_current_producer(kind, row):
    stamps = _current_stamps(kind)
    if (stamps["generator_version"], stamps["catalog_digest"]) != (row.generator_version, row.catalog_sha256):
        raise policy.ParityPolicyError("current parity producer differs from reviewed source authority")


def _require_record_validation(record):
    if __package__:
        from .check_records import check_record
    else:
        from check_records import check_record
    errors = check_record(record, "native parity")[0]
    if errors:
        raise policy.ParityPolicyError("; ".join(errors))


def _require_sealed_provenance(record, row):
    provenance = record.get("provenance")
    if not isinstance(provenance, Mapping):
        raise policy.ParityPolicyError("parity provenance is missing")
    expected = {"generator": row.generator, "generator_version": row.generator_version,
                "catalog_digest": row.catalog_sha256}
    if any(provenance.get(key) != value for key, value in expected.items()):
        raise policy.ParityPolicyError("parity producer differs from sealed policy")


def _require_producer(record, kind, row):
    _require_sealed_provenance(record, row)
    if row.parity_policy_sha256 == policy.POLICY_SHA256:
        _require_current_producer(kind, row)


def admit(record, row):
    json_module, _, _, _ = _identity_dependencies()
    kind = _record_kind(record)
    policy.require_row(row, kind)
    _require_payload_factory(record, row)
    json_module.reject_training_ready_true(record)
    _require_producer(record, kind, row)
    _require_record_validation(record)
    return {"policy_sha256": row.parity_policy_sha256, "catalog_id": row.catalog_id,
            "catalog_sha256": row.catalog_sha256, "generator_version": row.generator_version,
            "source_type": "frontier_session", "intended_use": "research_only",
            "project_training_policy": "blocked", "training_ready_policy": "never"}


def curate(original, row, mapping):
    json_module, materialize, _, sources = _identity_dependencies()
    try:
        authority = admit(original, row)
    except ValueError as exc:
        return materialize.exclude(mapping, "identity.parity_invalid", details=[str(exc)])
    curated = copy.deepcopy(original)
    output_id = curated["id"]
    mapping.update(action="retained", reason_codes=["identity.preserved", "provenance.preserved"],
                   output_id=output_id, output_sha256=json_module.sha256_json(curated),
                   id_mappings=[{"owner_path": "/", "output_id": output_id}], provenance_mappings=[],
                   parity_authority=authority)
    return sources.CurationResult("retained", curated, mapping)


def _claims_research_record(record, factory):
    if factory in policy.FACTORIES:
        return True
    if not isinstance(record, Mapping):
        return False
    kind = record.get("record_kind")
    return isinstance(kind, str) and kind in policy.KINDS


def observe_research(audit, obj, where, factory):
    """Account validated native evidence without adding any eligible records."""
    _, _, registry, _ = _identity_dependencies()
    if not _claims_research_record(obj, factory):
        return False
    audit.totals["parity_research_records"] += 1
    try:
        admit(obj, registry.default_registry().by_path_id.get(factory))
    except ValueError as exc:
        audit.record_errors.append(f"{where}: {exc}")
        audit.totals["invalid_parity_records"] += 1
        return True
    audit.totals["observed_parity_records"] += 1
    kind = audit.observe_record(obj, where, factory)
    audit.kinds[kind] += 1
    audit.factories[factory]["by_kind"][kind] += 1
    return True


def is_native(entry, record):
    kinds = (entry.get("record_kind"), record.get("record_kind"))
    return any(isinstance(kind, str) and kind in policy.KINDS for kind in kinds)

if __package__:
    _expose_package_sibling(__name__)
