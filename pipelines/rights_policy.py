#!/usr/bin/env python3
"""Strict loading and semantic validation for rights-policy v1."""

from __future__ import annotations

import sys
from itertools import product
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("rights_policy")
    from . import rights_mapping as _rights_mapping
    from .rights_policy_profiles import validate_policy_document as _validate_policy_document
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "rights_policy"
    )
    import rights_mapping as _rights_mapping
    from rights_policy_profiles import validate_policy_document as _validate_policy_document


CANONICAL_PROVIDERS = _rights_mapping.CANONICAL_PROVIDERS
CHANNELS = _rights_mapping.CHANNELS
EVIDENCE_STATUSES = _rights_mapping.EVIDENCE_STATUSES
EVIDENCE_STATUS_FIELDS = _rights_mapping.EVIDENCE_STATUS_FIELDS
DEEPSEEK_PLACEHOLDER_PROFILE_ID = _rights_mapping.DEEPSEEK_PLACEHOLDER_PROFILE_ID
HOSTED_FRONTIER_PROFILE_ID = _rights_mapping.HOSTED_FRONTIER_PROFILE_ID
HOSTED_FRONTIER_PROVIDERS = _rights_mapping.HOSTED_FRONTIER_PROVIDERS
INTENDED_USES = _rights_mapping.INTENDED_USES
OPEN_WEIGHT_LOCAL_PROFILE_ID = _rights_mapping.OPEN_WEIGHT_LOCAL_PROFILE_ID
OPENROUTER_DISTILLABLE_PROFILE_ID = (
    _rights_mapping.OPENROUTER_DISTILLABLE_PROFILE_ID
)
HYPERAGENT_APPROVED_PROFILE_ID = _rights_mapping.HYPERAGENT_APPROVED_PROFILE_ID
MAPPING_PATH = _rights_mapping.MAPPING_PATH
MAPPING_VERSION = _rights_mapping.MAPPING_VERSION
MAX_RIGHTS_JSON_BYTES = _rights_mapping.MAX_RIGHTS_JSON_BYTES
NEMOTRON_PLACEHOLDER_PROFILE_ID = _rights_mapping.NEMOTRON_PLACEHOLDER_PROFILE_ID
PLACEHOLDER_PROFILE_IDS = _rights_mapping.PLACEHOLDER_PROFILE_IDS
POLICY_DOCUMENT_TYPE = _rights_mapping.POLICY_DOCUMENT_TYPE
POLICY_VERSION = _rights_mapping.POLICY_VERSION
PROCEDURAL_PROFILE_ID = _rights_mapping.PROCEDURAL_PROFILE_ID
PROJECT_TRAINING_POLICIES = _rights_mapping.PROJECT_TRAINING_POLICIES
REQUIRED_PROFILE_IDS = _rights_mapping.REQUIRED_PROFILE_IDS
SIMULATOR_PROFILE_ID = _rights_mapping.SIMULATOR_PROFILE_ID
UNBLOCK_TERMS_SNAPSHOT_FIELD = _rights_mapping.UNBLOCK_TERMS_SNAPSHOT_FIELD
UNKNOWN_PROVENANCE_PROFILE_ID = _rights_mapping.UNKNOWN_PROVENANCE_PROFILE_ID
RightsPolicyError = _rights_mapping.RightsPolicyError
freeze_json = _rights_mapping.freeze_json
parse_strict_json_bytes = _rights_mapping.parse_strict_json_bytes
policy_error = _rights_mapping.policy_error
protect_frozen_slots = _rights_mapping.protect_frozen_slots
reject_unpaired_surrogates = _rights_mapping.reject_unpaired_surrogates
require_nonempty_string = _rights_mapping.require_nonempty_string
require_rights_json_size = _rights_mapping.require_rights_json_size
require_unique_strings = _rights_mapping.require_unique_strings
sha256_digest = _rights_mapping.sha256_digest


_POLICY_LABEL = "rights policy"


def _validate_policy_unicode(document: object, where: str) -> None:
    try:
        reject_unpaired_surrogates(document)
    except ValueError as exc:
        raise RightsPolicyError(
            f"{where}: invalid rights policy Unicode: {exc}"
        ) from exc


def validate_rights_policy(document: object, *, where: str = _POLICY_LABEL) -> dict:
    """Validate policy identity, catalogues, profiles, and authorizing rules."""
    _validate_policy_unicode(document, where)
    return _validate_policy_document(document, where)


def load_rights_policy_bytes(payload: bytes, *, where: str = "rights policy bytes") -> dict:
    """Strictly decode and validate rights-policy JSON bytes."""
    if not isinstance(payload, bytes):
        raise policy_error(where, "policy input must be bytes")
    require_rights_json_size(payload, where=where)
    try:
        document = parse_strict_json_bytes(payload)
    except (ValueError, RecursionError) as exc:
        raise RightsPolicyError(f"{where}: invalid rights policy JSON: {exc}") from exc
    return validate_rights_policy(document, where=where)


def _load_rights_policy(path: Path) -> tuple[dict, bytes]:
    try:
        payload = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise RightsPolicyError(f"{path}: rights policy is unreadable: {exc}") from exc
    return load_rights_policy_bytes(payload, where=str(path)), payload


def load_rights_policy(path: str | Path | None = None) -> dict:
    """Load an explicit policy path, failing closed on bytes or semantics."""
    try:
        policy_path = Path(path) if path is not None else MAPPING_PATH
    except TypeError as exc:
        raise policy_error(_POLICY_LABEL, "policy path must be string or Path") from exc
    document, _ = _load_rights_policy(policy_path)
    return document


class _EvidenceStatuses(NamedTuple):
    research_retention_status: str
    research_evaluation_status: str
    redistribution_status: str
    provider_training_status: str
    weight_publication_status: str


class RightsAuthorization(NamedTuple):
    """One fully compiled verdict containing no mutable policy nodes."""

    intended_use: str
    project_training_policy: str
    evidence_statuses: _EvidenceStatuses
    reason_codes: tuple[str, ...]

    @property
    def research_retention_status(self) -> str:
        """Return the sealed research-retention evidence status."""
        return self.evidence_statuses.research_retention_status

    @property
    def research_evaluation_status(self) -> str:
        """Return the sealed research-evaluation evidence status."""
        return self.evidence_statuses.research_evaluation_status

    @property
    def redistribution_status(self) -> str:
        """Return the sealed redistribution evidence status."""
        return self.evidence_statuses.redistribution_status

    @property
    def provider_training_status(self) -> str:
        """Return the sealed provider-training evidence status."""
        return self.evidence_statuses.provider_training_status

    @property
    def weight_publication_status(self) -> str:
        """Return the sealed weight-publication evidence status."""
        return self.evidence_statuses.weight_publication_status


def _compile_authorizations(document: dict) -> MappingProxyType:
    profiles = {profile["id"]: profile for profile in document["profiles"]}
    compiled = {}
    for rule in document["rules"]:
        profile = profiles[rule["rights_profile_id"]]
        statuses = profile["evidence_statuses"]
        authorization = RightsAuthorization(
            intended_use=rule["intended_use"],
            project_training_policy=rule["project_training_policy"],
            evidence_statuses=_EvidenceStatuses(
                research_retention_status=statuses["research_retention_status"],
                research_evaluation_status=statuses["research_evaluation_status"],
                redistribution_status=statuses["redistribution_status"],
                provider_training_status=statuses["provider_training_status"],
                weight_publication_status=statuses["weight_publication_status"],
            ),
            reason_codes=tuple(rule["reason_codes"]),
        )
        for provider, channel in product(rule["providers"], rule["channels"]):
            compiled[(provider, channel, rule["rights_profile_id"])] = authorization
    return MappingProxyType(compiled)


_RIGHTS_POLICY_DOCUMENT, RIGHTS_POLICY_BYTES = _load_rights_policy(MAPPING_PATH)
RIGHTS_POLICY_SHA256 = sha256_digest(RIGHTS_POLICY_BYTES)
PROVIDERS = frozenset(_RIGHTS_POLICY_DOCUMENT["vocabularies"]["providers"])
RIGHTS_CHANNELS = frozenset(_RIGHTS_POLICY_DOCUMENT["vocabularies"]["channels"])
RIGHTS_PROFILE_IDS = frozenset(
    profile["id"] for profile in _RIGHTS_POLICY_DOCUMENT["profiles"]
)
RIGHTS_AUTHORIZATIONS = _compile_authorizations(_RIGHTS_POLICY_DOCUMENT)
REASON_CODES = frozenset(item["id"] for item in _RIGHTS_POLICY_DOCUMENT["reason_codes"])
RIGHTS_POLICY = freeze_json(_RIGHTS_POLICY_DOCUMENT)

# Authenticate each registry-policy pair independently of the installed mapping.
_PRE_HYPERAGENT = "sha256:fce93b33c38456cd6c314a8b7c0773adb4944ea64a7c5b7411d9a864a25e46be"
_ARCHIVED_REGISTRIES = {
    "7e6ef2611b857b3f56745d382ee911ab508638845d3c2a7ab5e7ba21d294da94": _PRE_HYPERAGENT,
    "de327a1550c049b4890e246ecbb1ebf44591a357f235c85f0b3c7641e87df6ea": _PRE_HYPERAGENT,
    "b05757594353fb9c07575edce2b5b34895e321724d0c869a6f5f2a4bb1393e66":
        "sha256:2145d061cd7673f9a720ea2e781f206f63178793164db13646010e7015601c71",
}


def archived_registry(digest: str) -> bool:
    return digest.removeprefix("sha256:") in _ARCHIVED_REGISTRIES


def _archived_bytes(registry_digest: str) -> bytes:
    if TYPE_CHECKING or __package__:
        from .curate_parity_policy import REGISTRY_HISTORY
    else:
        from curate_parity_policy import REGISTRY_HISTORY
    if registry_digest not in _ARCHIVED_REGISTRIES:
        raise policy_error(_POLICY_LABEL, "registry has no archived rights mapping")
    folder = MAPPING_PATH.parent / "parity-history" / REGISTRY_HISTORY[registry_digest]
    payload = (folder / MAPPING_PATH.name).read_bytes()
    if sha256_digest(payload) != _ARCHIVED_REGISTRIES[registry_digest]:
        raise policy_error(_POLICY_LABEL, "archived rights mapping differs from sealed bytes")
    return payload


def registry_rights_digest(registry_digest: str) -> str:
    """Authenticate the mapping even for native records with no hosted route."""
    if registry_digest in _ARCHIVED_REGISTRIES:
        return sha256_digest(_archived_bytes(registry_digest))
    return RIGHTS_POLICY_SHA256


def archived_rules(registry_digest: str, policy_digest: str) -> MappingProxyType:
    """Evaluate the authenticated historical route without consulting live rules."""
    raw = _archived_bytes(registry_digest)
    if sha256_digest(raw) != policy_digest:
        raise policy_error(_POLICY_LABEL, "archived rights policy binding differs")
    document = parse_strict_json_bytes(raw)
    if not isinstance(document, dict):
        raise policy_error(_POLICY_LABEL, "archived rights policy must be an object")
    return _compile_authorizations(document)


def archived_authorization(registry_digest: str, policy_digest: str, route) -> RightsAuthorization:
    authorization = archived_rules(registry_digest, policy_digest).get(route)
    if authorization is None:
        raise policy_error(_POLICY_LABEL, "route missing from archived rights policy")
    return authorization


if __package__:
    _expose_package_sibling(__name__)
