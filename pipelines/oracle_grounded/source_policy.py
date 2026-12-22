"""Independently sealed oracle source authority; no hosted policy vocabulary.

The deterministic scenario generator is project-owned: no hosted provider or
channel certifies its output, so the hosted rights route (research_only /
blocked for every authorized assignment) can never carry it to training.
Like the code-repair procedural route, this module seals the single reviewed
oracle row: the policy JSON bytes pinned by POLICY_SHA256 below, refreshed
only with a reviewed generator/policy change. Catalog rebuilds update the
reviewed JSON pins and POLICY_SHA256 in the same review. Caller-supplied JSON
cannot authorize a new source or generator. The snapshot loaded at import
remains immutable for the process lifetime.

Pin semantics (recompute on any reviewed change):
- catalog_sha256: SHA-256 over every pipelines/oracle_grounded/*.py except this
  module, the base oracle-grounded-v1.schema.json, and every family schema under
  schemas/oracle-grounded/, plus the explicit Rust runtime manifests, lockfile,
  build script and production modules in NATIVE_SOURCE_NAMES. Members are
  sorted by repository-relative path.
  Each member is framed by its path and byte length before its bytes, so a byte
  redistribution across two adjacent modules cannot preserve the digest while
  the module boundary moves. This module is the trust anchor that seals the
  policy carrying the digest, so including it would make the value a
  self-referential cycle with no stable fixpoint; it is the seal, not part of
  what is sealed.
- programs_sha256: SHA-256 over the pipeline entry points and the reviewed
  shared staging-quarantine helpers in PROGRAM_NAMES, framed the same way.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .import_twins import bind_import_twin

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / "schemas/procedural-oracle-policy-v1.json"
# Independent trust anchor: update only with the reviewed generator/policy change.
POLICY_SHA256 = "3a5e8d6a3588dd586ce164dec5af2e9c9e125dd015580f5903a29c5c592a48f5"
# Deserialization only: admission_checks still requires the current reviewed_row.
HISTORICAL_POLICY_SHA256 = "cec001aec01c13ce0acd217fcb418c93acb331d5e23fea828b4b971a7b2797fe"
PROCEDURAL_FIELDS = frozenset({
    "source_type", "generator_ownership", "generation_method", "source_license_evidence",
    "procedural_policy_sha256", "catalog_id", "catalog_sha256", "programs_sha256",
})


class SourcePolicyError(ValueError):
    """An oracle authority differs from the reviewed source policy."""


def framed_digest(members: Iterable[tuple[str, bytes]]) -> str:
    """SHA-256 over ``(name, bytes)`` members with unambiguous framing.

    Each member contributes its UTF-8 name, a NUL separator, its byte length in
    decimal, another NUL, then its exact bytes. Concatenating raw bytes alone
    lets a byte move across a member boundary without changing the digest, so
    the module partition the pin is supposed to authenticate would be
    forgeable (CWE-354). Length framing makes the boundary part of the hashed
    content. Callers pass members already in their reviewed order.
    """
    digest = hashlib.sha256()
    for name, payload in members:
        digest.update(name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b"\x00")
        digest.update(payload)
    return digest.hexdigest()


# Explicit runtime source domain: do not include documentation, tests, or build
# artifacts. These files execute the reviewed native measurement authority --
# sf-oracle plus the two parity-lane adapter binaries (the `nir-rs` runtime
# adapter and the `silicon-bridge` UART transport).
NATIVE_SOURCE_NAMES = (
    "Cargo.toml", "Cargo.lock", "rust/sf-oracle/Cargo.toml", "rust/sf-oracle/build.rs",
    "rust/sf-oracle/src/encoder.rs", "rust/sf-oracle/src/identity.rs",
    "rust/sf-oracle/src/main.rs", "rust/sf-oracle/src/neuron.rs",
    "rust/sf-oracle/src/protocol.rs",
    "rust/nir-rs/Cargo.toml", "rust/nir-rs/src/main.rs",
    "rust/nir-rs/src/meta.rs", "rust/nir-rs/src/codec.rs",
    "rust/nir-rs/src/decode.rs", "rust/nir-rs/src/exec.rs",
    "rust/nir-rs/src/step.rs",
    "rust/silicon-bridge/Cargo.toml", "rust/silicon-bridge/src/main.rs",
)


def catalog_digest(package: Path) -> str:
    """Seal implementation and executable schema bytes from one source tree."""
    root = package.parent.parent
    domain = [path for path in package.glob("*.py") if path.name != Path(__file__).name]
    domain.extend(root / name for name in NATIVE_SOURCE_NAMES)
    domain.append(root / "schemas/oracle-grounded-v1.schema.json")
    domain.extend((root / "schemas/oracle-grounded").glob("*.schema.json"))
    members = sorted(domain, key=lambda path: path.relative_to(root).as_posix())
    return framed_digest(
        (path.relative_to(root).as_posix(), path.read_bytes()) for path in members
    )


def programs_digest(pipelines: Path, names: Sequence[str]) -> str:
    """The reviewed digest for entry points and named transaction helpers."""
    return framed_digest((name, (pipelines / name).read_bytes()) for name in names)


# The reviewed entry points and shared transaction helper implementation.
PROGRAM_NAMES = (
    "oracle_generate.py", "oracle_validate.py",
    "oracle_validate_manifest.py", "oracle_validate_manifest_records.py",
    "oracle_validate_tree.py", "oracle_validate_records.py",
    "oracle_record_stages.py",
    "oracle_record_envelope.py",
    "oracle_record_generator.py",
    # Delegation changes must extend the seal, not just the facade imports.
    "oracle_generate_fs.py",
    "oracle_generate_parents.py",
    "oracle_generate_prepare.py",
    "oracle_generate_publish.py",
    "oracle_generate_records.py",
    "oracle_record_envelope_part1.py",
    "oracle_record_envelope_part2.py",
    "oracle_record_stages_part1.py",
    "oracle_record_stages_part2.py",
    "oracle_record_stages_part3.py",
    "oracle_validate_manifest_part1.py",
    "oracle_validate_manifest_part2.py",
    "oracle_validate_manifest_part3.py",
    "oracle_validate_manifest_part4.py",
    "oracle_validate_manifest_records_part1.py",
    "oracle_validate_manifest_records_part2.py",
    "oracle_validate_manifest_records_part3.py",
    "oracle_record_stages_part4.py",
    "oracle_record_stages_part5.py",
    "oracle_record_stages_part6.py",
    "oracle_checks_facade.py",
    "oracle_validate_snapshot.py",
    "oracle_validate_snapshot_part1.py",
    "oracle_validate_snapshot_part2.py",
    "oracle_validate_capture.py",
    "oracle_validate_capture_part1.py",
    "oracle_validate_capture_part2.py",
    "oracle_validate_run.py",
    "compose_destination_rename.py",
    "compose_destination_directory.py", "compose_contract.py",
)


def verify_source_bytes() -> None:
    """Recompute the sealed source and license digests from installed files.

    ``validate_registry_row`` only proves the registry repeats the strings in
    the sealed policy. Without this check a dirty or mispackaged checkout can
    differ from the reviewed generation semantics while the registry still
    grants identity authority, because the recomputation otherwise lives only
    in tests. Every admission request rechecks the bytes.
    """
    for message, actual, expected in _source_digest_checks():
        if actual != expected:
            raise SourcePolicyError(message)


def _source_digest_checks():
    try:
        catalog = catalog_digest(ROOT / POLICY["catalog_relative_path"])
        programs = programs_digest(ROOT / "pipelines", PROGRAM_NAMES)
        license_digest = hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest()
    except OSError as exc:
        raise SourcePolicyError(f"oracle source package unreadable: {exc}") from exc
    return (
        ("oracle source package differs from the reviewed catalog digest", catalog, POLICY["catalog_sha256"]),
        ("oracle pipeline entry points differ from the reviewed digest", programs, POLICY["programs_sha256"]),
        ("oracle source license differs from the reviewed digest", license_digest,
         POLICY["source_license_evidence"]["license_sha256"]),
    )


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType(dict(zip(value, map(_freeze, value.values()))))
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def _reject_duplicate_object_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate object key: {key!r}")
        result[key] = value
    return result


def load_policy(path: Path = POLICY_PATH) -> Mapping[str, Any]:
    """Read exact trusted bytes; alternate paths have no independent authority."""
    return _load_sealed_policy(path, POLICY_SHA256)


def _load_sealed_policy(path: Path, expected_digest: str) -> Mapping[str, Any]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_object_keys)
    except (OSError, ValueError) as exc:
        raise SourcePolicyError(f"oracle policy unreadable or invalid: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise SourcePolicyError("oracle policy differs from independently reviewed bytes")
    return _freeze(value)


POLICY = load_policy()


_REVIEWED_ROW_KEYS = (
    "path_id", "generator", "generator_version", "generator_ownership",
    "generation_method", "catalog_id", "catalog_sha256", "programs_sha256",
    "intended_use", "project_training_policy", "publication_target",
)


def reviewed_row() -> dict[str, Any]:
    """Fresh registry representation of the sealed, single approved route."""
    return _policy_row(POLICY, POLICY_SHA256)


def _policy_row(policy: Mapping[str, Any], policy_digest: str) -> dict[str, Any]:
    result = {key: policy[key] for key in _REVIEWED_ROW_KEYS}
    result.update(
        source_type="procedural", payload_factory=policy["path_id"],
        source_license_evidence=dict(policy["source_license_evidence"]),
        procedural_policy_sha256=policy_digest, record_kinds=["oracle"],
        identity_authoritative=True, training_ready_policy="compose_eligible",
        allowed_curation_lanes=["curate_identity"],
        provenance_contract_by_kind={"oracle": "synthetic_shape_implies_designed"},
    )
    return result


def _expected_registry_row(digest: object) -> dict[str, Any]:
    if digest != HISTORICAL_POLICY_SHA256:
        return reviewed_row()
    path = ROOT / "schemas/procedural-oracle-history" / f"{HISTORICAL_POLICY_SHA256}.json"
    return _policy_row(_load_sealed_policy(path, HISTORICAL_POLICY_SHA256), HISTORICAL_POLICY_SHA256)


def validate_registry_row(raw: Any, *, allow_historical: bool = False) -> None:
    """Parse sealed rows; current admission independently rejects historical rows."""
    if not isinstance(raw, Mapping):
        raise SourcePolicyError("oracle registry row must be an object")
    if raw.get("identity_authoritative") is not True:
        raise SourcePolicyError("oracle registry row must be identity-authoritative")
    digest = raw.get("procedural_policy_sha256") if allow_historical else None
    if dict(raw) != _expected_registry_row(digest):
        raise SourcePolicyError("oracle registry row drifts from independently sealed policy")


def claims_oracle_route(raw: Any) -> bool:
    """Identify this authority's single row without touching hosted rows."""
    if not isinstance(raw, Mapping):
        return False
    route = (raw.get("source_type"), raw.get("path_id"), raw.get("payload_factory"))
    return route == ("procedural", "oracle-grounded", "oracle-grounded")


bind_import_twin(__name__)
