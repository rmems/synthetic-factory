#!/usr/bin/env python3
"""Shared fixtures and harnesses for rights-policy test modules."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINES = ROOT / "pipelines"
MAPPING = ROOT / "schemas" / "rights-policy-v1.mapping.json"

if str(PIPELINES) not in sys.path:
    sys.path.insert(0, str(PIPELINES))


RIGHTS_POLICY_SPEC = importlib.util.find_spec("rights_policy")
if RIGHTS_POLICY_SPEC is not None:
    import rights_classifier
    import rights_policy
else:  # The first RED is a missing behavior, not an import-time test error.
    rights_classifier = None
    rights_policy = None


def digest(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def mutable_policy_document():
    """Return a mutable copy decoded from the committed policy bytes."""
    return json.loads(rights_policy.RIGHTS_POLICY_BYTES)


def plain_policy_value(value):
    """Convert the exported immutable tree to ordinary JSON containers."""
    if isinstance(value, Mapping):
        return {key: plain_policy_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [plain_policy_value(item) for item in value]
    return value


@contextmanager
def mutated_loaded_policy():
    """Attempt mutation, then restore mutable implementations for test isolation."""
    profile = _policy_item(
        "profiles", rights_policy.HOSTED_FRONTIER_PROFILE_ID
    )
    rule = _policy_item("rules", "HOSTED_ANTHROPIC_CONSUMER")
    original_profile = plain_policy_value(profile)
    original_rule = plain_policy_value(rule)
    try:
        _assert_policy_mutations_rejected(profile, rule)
        yield
    finally:
        _restore_policy(profile, rule, original_profile, original_rule)


def _policy_item(collection: str, identifier: str):
    item = next(
        (
            candidate
            for candidate in rights_policy.RIGHTS_POLICY[collection]
            if candidate["id"] == identifier
        ),
        None,
    )
    if item is None:
        raise AssertionError(f"missing policy test fixture {identifier}")
    return item


def _assert_policy_mutations_rejected(profile, rule):
    attempts = (
        (
            "profile verdict",
            lambda: profile.update(
                intended_use="training_candidate",
                project_training_policy="allowed",
            ),
        ),
        (
            "profile evidence statuses",
            lambda: profile["evidence_statuses"].update(
                {field: "allowed" for field in rights_policy.EVIDENCE_STATUS_FIELDS}
            ),
        ),
        (
            "rule verdict",
            lambda: rule.update(
                intended_use="training_candidate",
                project_training_policy="allowed",
                reason_codes=["UNKNOWN_PROVENANCE"],
            ),
        ),
    )
    for label, mutate in attempts:
        try:
            mutate()
        except (AttributeError, TypeError):
            continue
        raise AssertionError(f"loaded policy mutation unexpectedly succeeded: {label}")


def _restore_policy(profile, rule, original_profile, original_rule):
    try:
        profile.clear()
        profile.update(original_profile)
        rule.clear()
        rule.update(original_rule)
    except (AttributeError, TypeError):
        pass


def required_next(items, description: str):
    try:
        return next(items)
    except StopIteration as exc:
        raise AssertionError(f"missing required {description}") from exc


class RightsPolicyHarness:
    SOURCE_BYTES = b'{"id":"record-1"}\n'
    REGISTRY_BYTES = b'{"schema_version":"factory-registry-v0.1"}\n'
    SOURCE_SHA256 = digest(SOURCE_BYTES)
    REGISTRY_SHA256 = digest(REGISTRY_BYTES)

    @classmethod
    def route(cls, provider="anthropic", channel="consumer", profile=None):
        return rights_classifier.RightsRoute(
            provider=provider,
            channel=channel,
            rights_profile_id=(
                profile
                if profile is not None
                else rights_policy.HOSTED_FRONTIER_PROFILE_ID
            ),
        )

    def classify(self, provider="anthropic", channel="consumer", profile=None):
        return rights_classifier.classify_rights(
            self.route(provider, channel, profile),
            source_sha256=self.SOURCE_SHA256,
            factory_registry_sha256=self.REGISTRY_SHA256,
        )

    def verification(self, *, route=None, policy_bytes=None):
        return rights_classifier.RightsVerification(
            expected_route=self.route() if route is None else route,
            policy_bytes=policy_bytes,
        )

    @staticmethod
    def write_bytes(directory: str, name: str, payload: bytes) -> Path:
        path = Path(directory) / name
        path.write_bytes(payload)
        return path


