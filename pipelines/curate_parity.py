"""Authenticate native parity observations without conferring training rights."""
from __future__ import annotations

import copy
import sys
from collections.abc import Mapping
from typing import TYPE_CHECKING

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling
    _assert_direct_sibling("curate_parity")
    from . import curate_parity_policy as policy
    from .curate_identity_json import reject_training_ready_true, sha256_json
    from .curate_identity_materialize import exclude
    from .curate_identity_registry import default_registry
    from .curate_identity_sources import CurationResult
elif not TYPE_CHECKING:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)("curate_parity")
    import curate_parity_policy as policy
    from curate_identity_json import reject_training_ready_true, sha256_json
    from curate_identity_materialize import exclude
    from curate_identity_registry import default_registry
    from curate_identity_sources import CurationResult


# Both archived policy revisions shipped the same reviewed producer history.
# Restrict replay to that set plus each row's own producer. The family validator
# still checks the complete stamp, catalog, attestation and measurements.
_ARCHIVED_VERSIONS = {
    "hardware_parity": frozenset({
        "sha256:0678792200503ef3c9e1d9a717a481411c9ea34d0b8d25ad133840e784a910e6",
        "sha256:0c1df7ca83a2759b81efb1878fbd6600e9a89ca54011675fdab5017294bb2c14",
        "sha256:10adc613345266b99469f07324c07b6a7c8bac6189bf1c05d446dc92b4d1f7b8",
        "sha256:13d02b4bb48c2a568d14099230020fb1cfc8caa67a1a868b304014bf6ff2cde6",
        "sha256:3c960b490a83979b4fec2a48ffc9ca058f100c49ff68fe356d1dfe44598b74db",
        "sha256:86a54ae338155603aa1e5291f34f843ea2856f3fd7aa24be3fb770792a25f449",
        "sha256:9ea2564618adbb3b497667b65505151bbd0de8850002394ca43a3623c62e87f1",
        "sha256:c3d82abf99eaa9a808a320b4446d77e9e91e7cbdd0f10201a8636e46d7e6743c",
        "sha256:ebe175c583a73488c5fdc23fcacb51a60c3088743fdf0d788090b72a9168a600",
    }),
    "nir_equivalence": frozenset({
        "sha256:033a6a90bbc65a34d5f306c36e25cb411d91bf8206105ab0fe3fb6b200a0cb62",
        "sha256:03b7dc18c8b9b9927b8310d57949e03f600c35d236f09be5eabe2a521a226eaa",
        "sha256:04c48e47779b12d044d9eafec8efc6eec2855bc91c8b1b70a3e2e47aec957b8c",
        "sha256:1165884bb47c71b68db70b3f49e1d6a1357ae3fc92daebdc74085f54b1142d0a",
        "sha256:140cbcddedaea1da8469f4001041580720d87bb32dc4fb8bb96b5b933a052f0a",
        "sha256:1973de002f744fceeddff9c2e13bb4f8dcc9256ef2cdc2663d66cc6a03faa5f6",
        "sha256:56d7b4d76105bbefb36e5af93104ca83dfd71a0d2383dbd9430414e812f08172",
        "sha256:8d84d55ceadd54db186134e475cae59bfafa14b5216567332bea36584d11108d",
        "sha256:f8069de53c4955c474f3b15493c1e044a3444567d931773e6dfc664d7d2fa3d4",
    }),
}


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


def _require_archive_producer(record, kind, row):
    provenance = record.get("provenance")
    if _reviewed_archive_version(kind, provenance):
        return
    if isinstance(provenance, Mapping) and provenance.get("generator_version") != row.generator_version:
        # The original family diagnostic is part of the sealed exclusion mapping.
        family = "hardware" if kind == "hardware_parity" else "NIR"
        raise policy.ParityPolicyError(
            f"native parity: provenance identity does not match the {family} validator [ENVELOPE_MALFORMED]"
        )
    _require_sealed_provenance(record, row)


def _reviewed_archive_version(kind, provenance):
    if not isinstance(provenance, Mapping):
        return False
    version = provenance.get("generator_version")
    return isinstance(version, str) and version in _ARCHIVED_VERSIONS[kind]


def admit(record, row):
    kind = _record_kind(record)
    policy.require_row(row, kind)
    _require_payload_factory(record, row)
    reject_training_ready_true(record)
    # Archived exclusions include the original family validator's exact diagnostics.
    if row.parity_policy_sha256 == policy.POLICY_SHA256:
        _require_current_producer(kind, row)
        _require_sealed_provenance(record, row)
        _require_record_validation(record)
    else:
        _require_record_validation(record)
        _require_archive_producer(record, kind, row)
    return {"policy_sha256": row.parity_policy_sha256, "catalog_id": row.catalog_id,
            "catalog_sha256": row.catalog_sha256, "generator_version": row.generator_version,
            "source_type": "frontier_session", "intended_use": "research_only",
            "project_training_policy": "blocked", "training_ready_policy": "never"}


def curate(original, row, mapping):
    try:
        authority = admit(original, row)
    except ValueError as exc:
        return exclude(mapping, "identity.parity_invalid", details=[str(exc)])
    curated = copy.deepcopy(original)
    output_id = curated["id"]
    mapping.update(action="retained", reason_codes=["identity.preserved", "provenance.preserved"],
                   output_id=output_id, output_sha256=sha256_json(curated),
                   id_mappings=[{"owner_path": "/", "output_id": output_id}], provenance_mappings=[],
                   parity_authority=authority)
    return CurationResult("retained", curated, mapping)


def _claims_research_record(record, factory):
    if factory in policy.FACTORIES:
        return True
    if not isinstance(record, Mapping):
        return False
    kind = record.get("record_kind")
    return isinstance(kind, str) and kind in policy.KINDS


def _observation_registry(audit, obj):
    if audit.rights_audit.registry is not None:
        return audit.rights_audit.registry
    if audit.parity_proofs and (detail := audit.parity_proofs.get(sha256_json(obj))):
        if __package__:
            from .curate_parity_replay import observation_registry
        else:
            from curate_parity_replay import observation_registry
        return observation_registry(detail, obj)
    return default_registry()


def observe_research(audit, obj, where, factory):
    """Account validated native evidence without adding any eligible records."""
    if not _claims_research_record(obj, factory):
        return False
    audit.totals["parity_research_records"] += 1
    try:
        registry = _observation_registry(audit, obj)
        admit(obj, registry.by_path_id.get(factory))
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
