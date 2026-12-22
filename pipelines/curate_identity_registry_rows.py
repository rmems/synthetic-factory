#!/usr/bin/env python3
"""Factory-row construction for the identity factory registry.

Hosted, legacy, and procedural rows are validated here in refusal order:
field-rule tables first, then the reviewed-rights assignment, then
kind-contract and preference-side checks. ``curate_identity_registry``
loads bytes and pins the resulting table.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from . import curate_identity_json as _identity_json
    from . import curate_identity_registry_evidence as _evidence
    from . import curate_identity_registry_fields as _fields
    from .rights_mapping import (
        CANONICAL_PROVIDERS,
        CHANNELS,
        HOSTED_FRONTIER_PROFILE_ID,
    )
    from .rights_policy import (
        PROVIDERS,
        RIGHTS_AUTHORIZATIONS,
        RIGHTS_CHANNELS,
    )
elif __package__:
    from . import _assert_direct_sibling

    _assert_direct_sibling("curate_identity_registry_rows")
    from . import curate_identity_json as _identity_json
    from . import curate_identity_registry_evidence as _evidence
    from . import curate_identity_registry_fields as _fields
    from .rights_mapping import (
        CANONICAL_PROVIDERS,
        CHANNELS,
        HOSTED_FRONTIER_PROFILE_ID,
    )
    from .rights_policy import (
        PROVIDERS,
        RIGHTS_AUTHORIZATIONS,
        RIGHTS_CHANNELS,
    )
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "curate_identity_registry_rows"
    )
    import curate_identity_json as _identity_json
    import curate_identity_registry_evidence as _evidence
    import curate_identity_registry_fields as _fields
    from rights_mapping import (
        CANONICAL_PROVIDERS,
        CHANNELS,
        HOSTED_FRONTIER_PROFILE_ID,
    )
    from rights_policy import (
        PROVIDERS,
        RIGHTS_AUTHORIZATIONS,
        RIGHTS_CHANNELS,
    )

IdentityCurationError = _identity_json.IdentityCurationError
INTENDED_USES = _fields.INTENDED_USES
PROJECT_TRAINING_POLICIES = _fields.PROJECT_TRAINING_POLICIES
RIGHTS_PROFILE_IDS = _fields.RIGHTS_PROFILE_IDS

CONTRACT_REQUIRE_STATE = _fields.CONTRACT_REQUIRE_STATE
CONTRACT_SHAPE_DESIGNED = _fields.CONTRACT_SHAPE_DESIGNED
ALLOWED_CONTRACTS = _fields.ALLOWED_CONTRACTS

REGISTRY_SCHEMA_VERSION = "factory-registry-v0.4"
PROCEDURAL_REGISTRY_SCHEMA_VERSION = "factory-registry-v0.3"
HOSTED_REGISTRY_SCHEMA_VERSION = "factory-registry-v0.2"
LEGACY_REGISTRY_SCHEMA_VERSION = "factory-registry-v0.1"
SUPPORTED_REGISTRY_SCHEMA_VERSIONS = frozenset(
    {LEGACY_REGISTRY_SCHEMA_VERSION, HOSTED_REGISTRY_SCHEMA_VERSION,
     PROCEDURAL_REGISTRY_SCHEMA_VERSION, REGISTRY_SCHEMA_VERSION}
)
_RIGHTS_ROW_FIELDS = (
    "provider",
    "channel",
    "rights_profile_id",
    "intended_use",
    "project_training_policy",
)
_REQUIRED_ROW_FIELDS = (
    "path_id",
    "payload_factory",
    "generator",
    "generator_version",
    *_RIGHTS_ROW_FIELDS,
    "record_kinds",
    "identity_authoritative",
    "publication_target",
    "training_ready_policy",
    "allowed_curation_lanes",
    "provenance_contract_by_kind",
)

_REVIEWED_GENERATOR_RIGHTS = MappingProxyType(
    {
        ('fable-5', 'fable-5'): ('anthropic', 'consumer', 'hosted-frontier-research-only-v1'),
        ('gpt-5.6-sol', 'gpt-5.6-sol'): ('openai', 'consumer', 'hosted-frontier-research-only-v1'),
        ('grok-4.6', 'grok-4.6'): ('xai', 'consumer', 'hosted-frontier-research-only-v1'),
        ('muse-spark-1.2', 'muse-spark-1.2'): ('meta', 'api', 'hosted-frontier-research-only-v1'),
        ('procedural-attested', '1'): ('procedural', 'local', 'procedural-local-attested-v1'),
        ('relay-reflex-simulator', '1'): ('simulator', 'local', 'simulator-local-oracle-v1'),
        ('deepseek-placeholder', 'pending-terms'): ('deepseek', 'api', 'deepseek-terms-placeholder-v1'),
        ('nemotron-placeholder', 'pending-terms'): ('nemotron', 'api', 'nemotron-terms-placeholder-v1'),
        ('nvidia-nemotron-3-nano-4b-bf16', 'dfaf35de3e30f1867dd8dbc38a7fc9fb52d3914f'): ('nvidia', 'local_vllm', 'open-weight-local-candidate-v1'),
        ('nvidia-nemotron-3.5-lightning-30b', 'a9904d24bcc1d289a1950fa9d2b978c47cf903b9'): ('nvidia', 'local_vllm', 'open-weight-local-candidate-v1'),
        ('muse-glimmer-30b', 'a4e59da52a7bc87ae7251dd5545c0dd437c44b68'): ('meta', 'local_vllm', 'open-weight-local-candidate-v1'),
        ('ibm-granite-4.2-30b', '9e668ce1c538387ef24d3644e9b0606647762636'): ('ibm', 'local_vllm', 'open-weight-local-candidate-v1'),
        ('nvidia-nemotron-3-nano-4b-ollama', 'sha256:4bc6e34d03fbad91da54a96ccf62d6fcba9d0efdf665219c2292cd1a42822394'): ('nvidia', 'local_ollama', 'open-weight-local-candidate-v1'),
        ('openrouter-deepseek-v4-pro', 'deepseek/deepseek-v4-pro-0813'): ('deepseek', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
        ('openrouter-deepseek-v4.1-flash', 'deepseek/deepseek-v4.1-flash-1017'): ('deepseek', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
        ('hyperagent-deepseek-v4.1-flash', 'deepseek/deepseek-v4.1-flash-1017'): ('deepseek', 'hyperagent', 'hyperagent-approved-candidate-v1'),
        ('hyperagent-web-deepseek-v4.1-flash', 'unresolved-web-model-revision'): ('deepseek', 'hyperagent', 'unknown-provenance-fail-closed-v1'),
        ('openrouter-nemotron-3.5-lightning', 'nvidia/nemotron-3.5-lightning'): ('nvidia', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
        ('openrouter-kimi-k3', 'moonshotai/kimi-k3'): ('moonshot', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
        ('openrouter-qwen3.8-flash', 'qwen/qwen3.8-flash'): ('alibaba', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
        ('openrouter-phi-4', 'microsoft/phi-4'): ('microsoft', 'openrouter_api', 'openrouter-distillable-candidate-v1'),
    }
)
if PROVIDERS != CANONICAL_PROVIDERS or RIGHTS_CHANNELS != CHANNELS:
    raise RuntimeError("loaded rights policy vocabulary drifted from sealed mapping")


class FactoryRow(NamedTuple):
    path_id: str
    payload_factory: str
    generator: str
    generator_version: str
    provider: str | None
    channel: str | None
    rights_profile_id: str
    intended_use: str
    project_training_policy: str
    record_kinds: frozenset[str]
    identity_authoritative: bool
    publication_target: str | None
    training_ready_policy: str
    allowed_curation_lanes: tuple[str, ...]
    provenance_contract_by_kind: Mapping[str, str]
    preference_side_kinds: frozenset[str] = frozenset()
    source_type: str = "hosted"
    generator_ownership: str | None = None
    generation_method: str | None = None
    source_license_evidence: Mapping[str, str] | None = None
    procedural_policy_sha256: str | None = None
    catalog_id: str | None = None
    catalog_sha256: str | None = None
    programs_sha256: str | None = None
    catalog_authorship: str | None = None
    generator_source_digest: str | None = None
    commit_sha: str | None = None
    module_digest: str | None = None
    model_id: str | None = None
    model_revision: str | None = None
    generation_surface: str | None = None
    runtime_tag: str | None = None
    model_channel_policy_sha256: str | None = None
    parity_policy_sha256: str | None = None


@dataclass(frozen=True)
class FactoryRegistry:
    """Reviewed factory table plus the exact bytes that pin a cleaned tree."""

    schema_version: str
    sha256: str
    raw_bytes: bytes
    by_path_id: Mapping[str, FactoryRow]
    rights_policy_sha256: str


_apply_field_rules = _fields.apply_field_rules
_PATH_RULES = _fields.PATH_RULES
_RIGHTS_VOCABULARY_RULES = _fields.RIGHTS_VOCABULARY_RULES
_MODEL_CHANNEL_RIGHTS_RULES = _fields.MODEL_CHANNEL_RIGHTS_RULES
_SHAPE_RULES = _fields.SHAPE_RULES
_PREFERENCE_SIDE_RULES = _fields.PREFERENCE_SIDE_RULES
_require_profile_evidence = _evidence.require_profile_evidence


def _is_normalized_token(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def generator_identity(raw: Mapping[str, Any], index: int) -> tuple[str, str]:
    values: list[str] = []
    for field in ("generator", "generator_version"):
        value = raw[field]
        if not _is_normalized_token(value):
            raise IdentityCurationError(
                f"factories[{index}].{field} must be a non-empty normalized string"
            )
        values.append(value)
    return values[0], values[1]


def legacy_generator_identity(
    raw: Mapping[str, Any], index: int
) -> tuple[str, str]:
    missing = [
        field for field in ("generator", "generator_version") if field not in raw
    ]
    if missing:
        raise IdentityCurationError(
            f"factories[{index}] missing fields: {missing}"
        )
    return generator_identity(raw, index)



_generator_identity = generator_identity
_legacy_generator_identity = legacy_generator_identity


def _reviewed_assignment(identity: tuple[str, str], index: int) -> tuple[str, str, str]:
    expected_assignment = _REVIEWED_GENERATOR_RIGHTS.get(identity)
    if expected_assignment is None:
        raise IdentityCurationError(
            f"factories[{index}] has unknown reviewed (generator, generator_version)"
        )
    return expected_assignment


def _require_reviewed_provider_channel(
    raw: Mapping[str, Any], expected_assignment: tuple[str, str, str], index: int
) -> None:
    actual = (raw["provider"], raw["channel"], raw["rights_profile_id"])
    if actual != expected_assignment:
        if expected_assignment[2] == HOSTED_FRONTIER_PROFILE_ID and actual[:2] == expected_assignment[:2]:
            raise IdentityCurationError(
                f"factories[{index}].rights_profile_id must be {HOSTED_FRONTIER_PROFILE_ID}"
            )
        raise IdentityCurationError(
            f"factories[{index}] generator/provider/channel assignment is not reviewed"
        )


def _require_reviewed_authorization(
    raw: Mapping[str, Any], expected_assignment: tuple[str, str, str], index: int
) -> None:
    _check_authorization(raw, RIGHTS_AUTHORIZATIONS.get(expected_assignment), index)


def _check_authorization(raw: Mapping, authorization, index: int) -> None:
    if authorization is None:
        raise IdentityCurationError(
            f"factories[{index}] rights fields are not authorized by loaded policy"
        )
    if (
        raw["intended_use"] != authorization.intended_use
        or raw["project_training_policy"] != authorization.project_training_policy
    ):
        raise IdentityCurationError(
            f"factories[{index}] rights fields drift from loaded policy"
        )


def _require_reviewed_rights(
    raw: Mapping[str, Any], identity: tuple[str, str], index: int
) -> None:
    """The row's rights fields must be the reviewed assignment the loaded policy authorizes."""

    expected_assignment = _reviewed_assignment(identity, index)
    _require_reviewed_provider_channel(raw, expected_assignment, index)
    _require_reviewed_authorization(raw, expected_assignment, index)
    _require_profile_evidence(raw, index)


_require_kind_contracts = _fields.require_kind_contracts
_require_preference_side_kinds = _fields.require_preference_side_kinds


def _hosted_factory_row(raw: Mapping[str, Any], identity: tuple[str, str]) -> FactoryRow:
    contracts = raw["provenance_contract_by_kind"]
    return FactoryRow(
        path_id=raw["path_id"],
        payload_factory=raw["payload_factory"],
        generator=identity[0],
        generator_version=identity[1],
        provider=raw["provider"],
        channel=raw["channel"],
        rights_profile_id=raw["rights_profile_id"],
        intended_use=raw["intended_use"],
        project_training_policy=raw["project_training_policy"],
        record_kinds=frozenset(raw["record_kinds"]),
        identity_authoritative=raw["identity_authoritative"],
        publication_target=raw["publication_target"],
        training_ready_policy=raw["training_ready_policy"],
        allowed_curation_lanes=tuple(raw["allowed_curation_lanes"]),
        provenance_contract_by_kind={str(key): str(value) for key, value in contracts.items()},
        preference_side_kinds=frozenset(raw.get("preference_side_kinds") or ()),
        catalog_authorship=raw.get("catalog_authorship"),
        generator_source_digest=raw.get("generator_source_digest"),
        commit_sha=raw.get("commit_sha"),
        module_digest=raw.get("module_digest"),
    )


def _validate_row_rights(raw, identity, index, archive_rules) -> None:
    if archive_rules is not None:
        # The sealed registry authenticates this generator assignment.
        route = (raw["provider"], raw["channel"], raw["rights_profile_id"])
        _check_authorization(raw, archive_rules.get(route), index)
        return
    _apply_field_rules(raw, _MODEL_CHANNEL_RIGHTS_RULES, index)
    _require_reviewed_rights(raw, identity, index)


def _parse_factory_row(raw: Any, index: int, *, archive_rules=None) -> FactoryRow:
    if not isinstance(raw, Mapping):
        raise IdentityCurationError(f"factories[{index}] must be an object")
    missing = [key for key in _REQUIRED_ROW_FIELDS if key not in raw]
    if missing:
        raise IdentityCurationError(f"factories[{index}] missing fields: {missing}")
    _apply_field_rules(raw, _PATH_RULES, index)
    identity = _generator_identity(raw, index)
    _validate_row_rights(raw, identity, index, archive_rules)
    _apply_field_rules(raw, _SHAPE_RULES, index)
    kinds = frozenset(raw["record_kinds"])
    _require_kind_contracts(raw, kinds, index)
    _require_preference_side_kinds(raw, kinds, index)
    row = _hosted_factory_row(raw, identity)
    source_type = raw.get("source_type", "hosted")
    if source_type not in {"hosted", "dedicated"}:
        raise IdentityCurationError(
            f"factories[{index}] source_type must be hosted or dedicated on a standard row"
        )
    return row._replace(source_type=source_type)


def _legacy_reviewed_authorization(
    generator: str, generator_version: str, index: int
):
    expected_assignment = _reviewed_assignment((generator, generator_version), index)
    provider, channel, profile_id = expected_assignment
    if profile_id != HOSTED_FRONTIER_PROFILE_ID:
        raise IdentityCurationError(
            f"factories[{index}] v0.1 rows cannot carry non-hosted rights profiles"
        )
    authorization = RIGHTS_AUTHORIZATIONS.get(
        (provider, channel, HOSTED_FRONTIER_PROFILE_ID)
    )
    if authorization is None:
        raise IdentityCurationError(
            f"factories[{index}] reviewed rights assignment is not authorized by policy"
        )
    return (provider, channel), authorization


def _legacy_registry_row(raw: Any, index: int) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise IdentityCurationError(f"factories[{index}] must be an object")
    unexpected = [field for field in _RIGHTS_ROW_FIELDS if field in raw]
    if unexpected:
        raise IdentityCurationError(
            f"factories[{index}] v0.1 rows must not declare rights fields: {unexpected}"
        )
    generator, generator_version = _legacy_generator_identity(raw, index)
    expected_assignment, authorization = _legacy_reviewed_authorization(
        generator, generator_version, index
    )
    augmented = dict(raw)
    augmented.update(
        provider=expected_assignment[0],
        channel=expected_assignment[1],
        rights_profile_id=HOSTED_FRONTIER_PROFILE_ID,
        intended_use=authorization.intended_use,
        project_training_policy=authorization.project_training_policy,
    )
    return augmented


def _source_policy():
    """The procedural route's separately sealed authority, bound lazily as before."""

    if __package__:
        from .code_repair import source_policy as policy
    else:
        from code_repair import source_policy as policy
    return policy


def _model_channel_policy():
    """The model-channel route's separately sealed catalog, bound lazily."""

    if __package__:
        from .model_channel import source_policy as policy
    else:
        from model_channel import source_policy as policy
    return policy


def _oracle_source_policy():
    """The oracle route's separately sealed authority, bound lazily like above."""

    if __package__:
        from .oracle_grounded import source_policy as policy
    else:
        from oracle_grounded import source_policy as policy
    return policy


def _is_procedural_row(raw: Any, schema_version: str) -> bool:
    if schema_version not in {REGISTRY_SCHEMA_VERSION, PROCEDURAL_REGISTRY_SCHEMA_VERSION}:
        return False
    return isinstance(raw, Mapping) and raw.get("source_type") == "procedural"


def _is_model_channel_row(raw: Any, schema_version: str) -> bool:
    if schema_version != REGISTRY_SCHEMA_VERSION:
        return False
    return isinstance(raw, Mapping) and raw.get("source_type") == "model_channel"


def _parity_policy():
    if __package__:
        from . import curate_parity_policy
    else:
        import curate_parity_policy
    return curate_parity_policy


def _parse_parity_row(raw, index, *, allow_historical=False):
    policy = _parity_policy()
    try:
        policy.validate_registry_row(raw, allow_historical=allow_historical)
    except policy.ParityPolicyError as exc:
        raise IdentityCurationError(f"factories[{index}]: {exc}") from exc
    row = _hosted_factory_row(raw, (raw["generator"], raw["generator_version"]))
    return row._replace(source_type="frontier_session", parity_policy_sha256=raw["parity_policy_sha256"],
                        catalog_id=raw["catalog_id"], catalog_sha256=raw["catalog_sha256"])



def _registry_row_for_validation(
    raw: Any, index: int, schema_version: str
) -> Any:
    if _parity_policy().claims_parity_route(raw):
        raise IdentityCurationError(f"factories[{index}] parity fields require v0.4 sealed route")
    if _source_policy().claims_procedural_route(raw):
        raise IdentityCurationError(f"factories[{index}] procedural fields require v0.3 route")
    if _model_channel_policy().claims_model_channel_route(raw):
        raise IdentityCurationError(
            f"factories[{index}] model-channel fields require v0.3 route"
        )
    if schema_version == LEGACY_REGISTRY_SCHEMA_VERSION:
        return _legacy_registry_row(raw, index)
    return raw


def _parse_procedural_row(raw: Any, index: int, *, allow_historical: bool = False) -> FactoryRow:
    if raw.get("record_kinds") == ["code_repair"]:
        return _parse_code_repair_procedural_row(raw, index, allow_historical=allow_historical)
    return _parse_oracle_procedural_row(raw, index, allow_historical=allow_historical)


def _procedural_factory(raw: Mapping[str, Any], policy_id: str) -> FactoryRow:
    return FactoryRow(
        path_id=raw["path_id"], payload_factory=raw["payload_factory"],
        generator=raw["generator"], generator_version=raw["generator_version"],
        provider=None, channel=None, rights_profile_id=policy_id,
        intended_use=raw["intended_use"], project_training_policy=raw["project_training_policy"],
        record_kinds=frozenset(raw["record_kinds"]), identity_authoritative=True,
        publication_target=None, training_ready_policy=raw["training_ready_policy"],
        allowed_curation_lanes=tuple(raw["allowed_curation_lanes"]),
        provenance_contract_by_kind=MappingProxyType(dict(raw["provenance_contract_by_kind"])),
        source_type="procedural", generator_ownership=raw["generator_ownership"],
        generation_method=raw["generation_method"],
        source_license_evidence=MappingProxyType(dict(raw["source_license_evidence"])),
        procedural_policy_sha256=raw["procedural_policy_sha256"], catalog_id=raw["catalog_id"],
        catalog_sha256=raw["catalog_sha256"], programs_sha256=raw["programs_sha256"],
    )


def _validated_model_channel_row(
    raw: Any, index: int, *, allow_historical: bool = False
) -> Mapping:
    policy = _model_channel_policy()
    try:
        policy.validate_registry_row(raw, allow_historical=allow_historical)
    except policy.SourcePolicyError as exc:
        raise IdentityCurationError(f"factories[{index}]: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise IdentityCurationError(f"factories[{index}] must be an object")
    missing = [key for key in _REQUIRED_ROW_FIELDS if key not in raw]
    if missing:
        raise IdentityCurationError(f"factories[{index}] missing fields: {missing}")
    return raw


def _parse_model_channel_row(
    raw: Any, index: int, *, allow_historical: bool = False, archive_rules=None
) -> FactoryRow:
    raw = _validated_model_channel_row(raw, index, allow_historical=allow_historical)
    _apply_field_rules(raw, _PATH_RULES, index)
    identity = _generator_identity(raw, index)
    _validate_row_rights(raw, identity, index, archive_rules)
    _apply_field_rules(raw, _SHAPE_RULES, index)
    kinds = frozenset(raw["record_kinds"])
    _require_kind_contracts(raw, kinds, index)
    _require_preference_side_kinds(raw, kinds, index)
    contracts = raw["provenance_contract_by_kind"]
    return FactoryRow(
        path_id=raw["path_id"],
        payload_factory=raw["payload_factory"],
        generator=identity[0],
        generator_version=identity[1],
        provider=raw["provider"],
        channel=raw["channel"],
        rights_profile_id=raw["rights_profile_id"],
        intended_use=raw["intended_use"],
        project_training_policy=raw["project_training_policy"],
        record_kinds=kinds,
        identity_authoritative=raw["identity_authoritative"],
        publication_target=raw["publication_target"],
        training_ready_policy=raw["training_ready_policy"],
        allowed_curation_lanes=tuple(raw["allowed_curation_lanes"]),
        provenance_contract_by_kind={str(key): str(value) for key, value in contracts.items()},
        source_type="model_channel",
        generator_ownership=raw["generator_ownership"],
        generation_method=raw["generation_method"],
        source_license_evidence=MappingProxyType(dict(raw["source_license_evidence"])),
        model_id=raw["model_id"],
        model_revision=raw["model_revision"],
        generation_surface=raw["generation_surface"],
        runtime_tag=raw["runtime_tag"],
        model_channel_policy_sha256=raw["model_channel_policy_sha256"],
    )


def _parse_code_repair_procedural_row(
    raw: Mapping[str, Any], index: int, *, allow_historical: bool = False
) -> FactoryRow:
    policy = _source_policy()
    try:
        profile = policy.registry_policy_id(raw, allow_historical=allow_historical)
    except policy.SourcePolicyError as exc:
        raise IdentityCurationError(f"factories[{index}]: {exc}") from exc
    return _procedural_factory(raw, profile)


def _parse_oracle_procedural_row(
    raw: Mapping[str, Any], index: int, *, allow_historical: bool = False
) -> FactoryRow:
    policy = _oracle_source_policy()
    try:
        policy.validate_registry_row(raw, allow_historical=allow_historical)
    except policy.SourcePolicyError as exc:
        raise IdentityCurationError(f"factories[{index}]: {exc}") from exc
    return _procedural_factory(raw, policy.POLICY["policy_id"])


# Public sibling interface: curate_identity_registry consumes these names while
# the underscored aliases above remain available for existing internal seams.
RIGHTS_ROW_FIELDS = _RIGHTS_ROW_FIELDS
REQUIRED_ROW_FIELDS = _REQUIRED_ROW_FIELDS
REVIEWED_GENERATOR_RIGHTS = _REVIEWED_GENERATOR_RIGHTS
apply_field_rules = _apply_field_rules
PATH_RULES = _PATH_RULES
RIGHTS_VOCABULARY_RULES = _RIGHTS_VOCABULARY_RULES
SHAPE_RULES = _SHAPE_RULES
PREFERENCE_SIDE_RULES = _PREFERENCE_SIDE_RULES
require_reviewed_rights = _require_reviewed_rights
require_kind_contracts = _require_kind_contracts
require_preference_side_kinds = _require_preference_side_kinds
hosted_factory_row = _hosted_factory_row
parse_factory_row = _parse_factory_row
legacy_registry_row = _legacy_registry_row
source_policy = _source_policy
is_procedural_row = _is_procedural_row
is_model_channel_row = _is_model_channel_row
registry_row_for_validation = _registry_row_for_validation
parse_procedural_row = _parse_procedural_row
parse_model_channel_row = _parse_model_channel_row
parity_policy = _parity_policy
parse_parity_row = _parse_parity_row

if __package__:
    from . import _expose_package_sibling

    _expose_package_sibling(__name__)
