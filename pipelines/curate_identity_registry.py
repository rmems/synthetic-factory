#!/usr/bin/env python3
"""Reviewed factory-registry loading for identity curation.

Split out of ``curate_identity.py`` (CodeScene: Lines of Code in a Single File)
by responsibility; every name is re-exported from ``curate_identity`` so
existing ``curate_identity.X`` call sites and test seams resolve unchanged.

Row construction lives in ``curate_identity_registry_rows``.  This module
reads the registry bytes, refuses ``training_ready: true``, and pins the
reviewed table.  The process cache name ``_DEFAULT_REGISTRY`` stays on the
identity facade so publication-boundary tests can inject a reviewed table.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("curate_identity_registry")
    from . import curate_identity_checks as _identity_checks
    from . import curate_identity_json as _identity_json
    from . import curate_identity_registry_rows as _rows
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "curate_identity_registry"
    )
    import curate_identity_checks as _identity_checks
    import curate_identity_json as _identity_json
    import curate_identity_registry_rows as _rows

IdentityCurationError = _identity_json.IdentityCurationError
FactoryRow = _rows.FactoryRow
FactoryRegistry = _rows.FactoryRegistry

CONTRACT_REQUIRE_STATE = _rows.CONTRACT_REQUIRE_STATE
CONTRACT_SHAPE_DESIGNED = _rows.CONTRACT_SHAPE_DESIGNED
ALLOWED_CONTRACTS = _rows.ALLOWED_CONTRACTS

FACTORY_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "FACTORY-REGISTRY.json"
REGISTRY_SCHEMA_VERSION = _rows.REGISTRY_SCHEMA_VERSION
HOSTED_REGISTRY_SCHEMA_VERSION = _rows.HOSTED_REGISTRY_SCHEMA_VERSION
LEGACY_REGISTRY_SCHEMA_VERSION = _rows.LEGACY_REGISTRY_SCHEMA_VERSION
SUPPORTED_REGISTRY_SCHEMA_VERSIONS = _rows.SUPPORTED_REGISTRY_SCHEMA_VERSIONS
CANONICAL_PROVIDERS = _rows.CANONICAL_PROVIDERS
CHANNELS = _rows.CHANNELS
HOSTED_FRONTIER_PROFILE_ID = _rows.HOSTED_FRONTIER_PROFILE_ID
INTENDED_USES = _rows.INTENDED_USES
PROJECT_TRAINING_POLICIES = _rows.PROJECT_TRAINING_POLICIES
PROVIDERS = _rows.PROVIDERS
RIGHTS_AUTHORIZATIONS = _rows.RIGHTS_AUTHORIZATIONS
RIGHTS_CHANNELS = _rows.RIGHTS_CHANNELS
RIGHTS_PROFILE_IDS = _rows.RIGHTS_PROFILE_IDS
_RIGHTS_ROW_FIELDS = _rows.RIGHTS_ROW_FIELDS
_REQUIRED_ROW_FIELDS = _rows.REQUIRED_ROW_FIELDS
_REVIEWED_GENERATOR_RIGHTS = _rows.REVIEWED_GENERATOR_RIGHTS

_apply_field_rules = _rows.apply_field_rules
_PATH_RULES = _rows.PATH_RULES
_RIGHTS_VOCABULARY_RULES = _rows.RIGHTS_VOCABULARY_RULES
_SHAPE_RULES = _rows.SHAPE_RULES
_PREFERENCE_SIDE_RULES = _rows.PREFERENCE_SIDE_RULES
generator_identity = _rows.generator_identity
legacy_generator_identity = _rows.legacy_generator_identity
_generator_identity = generator_identity
_legacy_generator_identity = legacy_generator_identity
_require_reviewed_rights = _rows.require_reviewed_rights
_require_kind_contracts = _rows.require_kind_contracts
_require_preference_side_kinds = _rows.require_preference_side_kinds
_hosted_factory_row = _rows.hosted_factory_row
_parse_factory_row = _rows.parse_factory_row
_legacy_registry_row = _rows.legacy_registry_row
_source_policy = _rows.source_policy
_is_procedural_row = _rows.is_procedural_row
_is_model_channel_row = _rows.is_model_channel_row
_registry_row_for_validation = _rows.registry_row_for_validation
_parse_procedural_row = _rows.parse_procedural_row
_parse_model_channel_row = _rows.parse_model_channel_row
RIGHTS_ROW_FIELDS = _rows.RIGHTS_ROW_FIELDS
REVIEWED_GENERATOR_RIGHTS = _rows.REVIEWED_GENERATOR_RIGHTS
parse_factory_row = _parse_factory_row
legacy_registry_row = _legacy_registry_row
is_procedural_row = _is_procedural_row
registry_row_for_validation = _registry_row_for_validation
parse_procedural_row = _parse_procedural_row

_DEFAULT_REGISTRY: FactoryRegistry | None = None


def registry_cache_value() -> FactoryRegistry | None:
    """Return this module's process-local registry cache."""

    return _DEFAULT_REGISTRY


def set_registry_cache(cached: FactoryRegistry) -> None:
    """Publish one freshly loaded registry into this module's process-local cache."""

    globals()["_DEFAULT_REGISTRY"] = cached


def _registry_payload(registry_path: Path) -> tuple[bytes, Mapping[str, Any]]:
    """Read the registry bytes and decode them strictly, refusing any training_ready: true."""

    try:
        raw_bytes = registry_path.read_bytes()
    except OSError as exc:
        raise IdentityCurationError(
            f"factory registry is unreadable: {registry_path}: {exc}"
        ) from exc
    try:
        payload = _identity_json.strict_json_loads(raw_bytes.decode("utf-8"))
    except ValueError as exc:
        raise IdentityCurationError(
            f"factory registry is not UTF-8 JSON: {registry_path}: {exc}"
        ) from exc
    if not isinstance(payload, Mapping):
        raise IdentityCurationError("factory registry must be a JSON object")
    _identity_json.reject_training_ready_true(payload)
    return raw_bytes, payload


def _require_registry_schema_version(payload: Mapping[str, Any]) -> str:
    schema_version = payload.get("schema_version")
    if (
        not isinstance(schema_version, str)
        or schema_version not in SUPPORTED_REGISTRY_SCHEMA_VERSIONS
    ):
        raise IdentityCurationError(
            "factory registry schema_version must be one of "
            f"{sorted(SUPPORTED_REGISTRY_SCHEMA_VERSIONS)}"
        )
    return schema_version


def _require_registry_factories(payload: Mapping[str, Any]) -> list[Any]:
    if payload.get("lookup_key") != "path_id":
        raise IdentityCurationError("factory registry lookup_key must be path_id")
    factories = payload.get("factories")
    if not isinstance(factories, list) or not factories:
        raise IdentityCurationError("factory registry factories must be a non-empty list")
    return factories


def _registry_rows(payload: Mapping[str, Any]) -> tuple[str, list[Any]]:
    schema_version = _require_registry_schema_version(payload)
    factories = _require_registry_factories(payload)
    return schema_version, factories


def _parse_loaded_registry_row(
    raw_row: Any, index: int, schema_version: str, *, archive_rules=None
) -> FactoryRow:
    allow_historical = archive_rules is not None
    if (
        schema_version == REGISTRY_SCHEMA_VERSION
        and _rows.parity_policy().claims_parity_route(raw_row)
    ):
        return _rows.parse_parity_row(raw_row, index, allow_historical=allow_historical)
    if _is_procedural_row(raw_row, schema_version):
        return _parse_procedural_row(raw_row, index, allow_historical=allow_historical)
    if _is_model_channel_row(raw_row, schema_version):
        return _parse_model_channel_row(raw_row, index, allow_historical=allow_historical, archive_rules=archive_rules)
    row_payload = _registry_row_for_validation(raw_row, index, schema_version)
    return _parse_factory_row(row_payload, index, archive_rules=archive_rules)


def _record_registry_row(by_path_id: dict[str, FactoryRow], row: FactoryRow) -> None:
    if row.path_id in by_path_id:
        raise IdentityCurationError(f"duplicate registry path_id: {row.path_id}")
    by_path_id[row.path_id] = row


def _registry_policy(registry_sha256: str, historical: bool):
    if TYPE_CHECKING or __package__:
        from .rights_policy import archived_rules, registry_rights_digest
    else:
        from rights_policy import archived_rules, registry_rights_digest

    try:
        digest = registry_rights_digest(registry_sha256)
        return digest, archived_rules(registry_sha256, digest) if historical else None
    except (OSError, ValueError) as exc:
        raise IdentityCurationError(f"invalid archived rights policy: {exc}") from exc


def load_registry(
    path: Path | None = None, *, allow_historical: bool = False
) -> FactoryRegistry:
    """Load reviewed registry bytes. Pin = SHA-256 of those exact bytes."""

    registry_path = Path(FACTORY_REGISTRY_PATH if path is None else path)
    raw_bytes, payload = _registry_payload(registry_path)
    registry_sha256 = _identity_checks.sha256_bytes(raw_bytes)
    # A caller-supplied expected digest alone cannot authorize historical rows.
    historical = allow_historical and registry_sha256 in _rows.parity_policy().REGISTRY_HISTORY
    policy_digest, archive_rules = _registry_policy(registry_sha256, historical)
    schema_version, factories = _registry_rows(payload)
    by_path_id: dict[str, FactoryRow] = {}
    for index, raw_row in enumerate(factories):
        _record_registry_row(
            by_path_id,
            _parse_loaded_registry_row(
                raw_row, index, schema_version, archive_rules=archive_rules
            ),
        )
    return FactoryRegistry(
        schema_version=schema_version,
        sha256=registry_sha256,
        raw_bytes=raw_bytes,
        by_path_id=by_path_id,
        rights_policy_sha256=policy_digest,
    )


def _facade_registry_cache():
    """The identity facade owns ``_DEFAULT_REGISTRY`` so tests can inject it."""

    for name in ("curate_identity", "pipelines.curate_identity"):
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "registry_cache_value"):
            return module
    return sys.modules[__name__]


def _bind_default_registry(cached: FactoryRegistry) -> FactoryRegistry:
    """Publish the cache onto the facade when load_registry imported it first."""

    set_registry_cache(cached)
    _facade_registry_cache().set_registry_cache(cached)
    return cached


def default_registry() -> FactoryRegistry:
    """Return the committed reviewed registry, loaded once per process."""

    holder = _facade_registry_cache()
    cached = holder.registry_cache_value()
    if cached is not None:
        return cached
    return _bind_default_registry(load_registry(FACTORY_REGISTRY_PATH))


def replay_registry_for(detail) -> FactoryRegistry:
    """Select only an independently pinned snapshot, never a caller-supplied path."""
    policy = _rows.parity_policy()
    pin = policy.historical_registry_digest(detail)
    if pin is None:
        return default_registry()
    folder = policy.POLICY_PATH.parent / "parity-history" / policy.REGISTRY_HISTORY[pin]
    registry = load_historical_registry(folder / "FACTORY-REGISTRY.json")
    if registry.sha256 != pin:
        raise ValueError("historical registry differs from sealed bytes")
    return registry


def load_historical_registry(path: Path) -> FactoryRegistry:
    """Load one explicitly preserved registry snapshot for replay, never live admission."""

    return load_registry(path, allow_historical=True)


if __package__:
    _expose_package_sibling(__name__)
