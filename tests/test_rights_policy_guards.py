#!/usr/bin/env python3
"""Focused guard-branch tests for the fail-closed rights policy."""

# pylint: disable=missing-class-docstring,missing-function-docstring

from __future__ import annotations

import copy
import json
import unittest

from rights_policy_support import (
    RIGHTS_POLICY_SPEC,
    _policy_item,
    mutable_policy_document,
    rights_policy,
)
from rights_test_support import SpoofedString


@unittest.skipIf(RIGHTS_POLICY_SPEC is None, "rights policy runtime is not implemented")
class RightsPolicyGuardTests(unittest.TestCase):
    def test_state_protector_rejects_incompatible_classes(self):
        class HostileSlots:
            def __iter__(self):
                yield "value"

            def __bool__(self):
                raise RuntimeError("slot truthiness must not be evaluated")

        class MissingSetstate:
            __slots__ = ("value",)

        def discard_state(self, _state):
            """Accept and discard restored state; only the hook's presence matters."""

        NonTupleSlots = type(
            "NonTupleSlots",
            (),
            {"__slots__": "value", "__setstate__": discard_state},
        )

        class EmptySlots:
            __slots__ = ()

            def __setstate__(self, _state):
                """Accept and discard restored state; only the hook's presence matters."""

        class HostileNonTupleSlots:
            __slots__ = HostileSlots()

            def __setstate__(self, _state):
                """Accept and discard restored state; only the hook's presence matters."""

        incompatible_classes = (
            MissingSetstate,
            NonTupleSlots,
            EmptySlots,
            HostileNonTupleSlots,
        )
        for incompatible in incompatible_classes:
            with (
                self.subTest(incompatible=incompatible.__name__),
                self.assertRaisesRegex(TypeError, "frozen slotted dataclass"),
            ):
                rights_policy.protect_frozen_slots(incompatible)

    def test_loaded_policy_tree_is_immutable(self):
        original_version = rights_policy.RIGHTS_POLICY["mapping_version"]
        try:
            with self.assertRaises(TypeError):
                rights_policy.RIGHTS_POLICY["mapping_version"] = "rights-mapping-v2"
        finally:
            try:
                rights_policy.RIGHTS_POLICY["mapping_version"] = original_version
            except TypeError:
                pass

        profile = _policy_item(
            "profiles", rights_policy.HOSTED_FRONTIER_PROFILE_ID
        )
        original_use = profile["intended_use"]
        try:
            with self.assertRaises(TypeError):
                profile["intended_use"] = "other"
        finally:
            try:
                profile["intended_use"] = original_use
            except TypeError:
                pass

        rules = rights_policy.RIGHTS_POLICY["rules"]
        original_length = len(rules)
        try:
            with self.assertRaises(AttributeError):
                rules.append({})
        finally:
            while len(rules) > original_length:
                rules.pop()

    def test_shared_authorization_values_reject_base_object_mutation(self):
        authorization = next(iter(rights_policy.RIGHTS_AUTHORIZATIONS.values()))
        statuses = authorization.evidence_statuses
        attempts = (
            (
                authorization,
                "project_training_policy",
                "allowed",
            ),
            (statuses, "provider_training_status", "allowed"),
        )
        for target, field, replacement in attempts:
            original = object.__getattribute__(target, field)
            try:
                with (
                    self.subTest(target=type(target).__name__, field=field),
                    self.assertRaises((AttributeError, TypeError)),
                ):
                    object.__setattr__(target, field, replacement)
            finally:
                if object.__getattribute__(target, field) != original:
                    object.__setattr__(target, field, original)

        self.assertEqual(copy.deepcopy(authorization), authorization)

    def test_policy_validation_requires_hosted_provider_coverage(self):
        document = mutable_policy_document()
        document["rules"] = [
            rule
            for rule in document["rules"]
            if rule["id"] != "HOSTED_ANTHROPIC_CONSUMER"
        ]

        with self.assertRaisesRegex(
            rights_policy.RightsPolicyError,
            "hosted rules.*provider coverage",
        ):
            rights_policy.validate_rights_policy(document)

    def test_policy_validation_rejects_duplicate_authorized_combinations(self):
        document = mutable_policy_document()
        duplicate = copy.deepcopy(document["rules"][0])
        duplicate["id"] = "HOSTED_ANTHROPIC_CONSUMER_DUPLICATE"
        document["rules"].append(duplicate)

        with self.assertRaisesRegex(
            rights_policy.RightsPolicyError,
            "duplicate authorized combination",
        ):
            rights_policy.validate_rights_policy(document)

    def test_policy_validation_rejects_unknown_rule_route_values(self):
        for field, value in (
            ("providers", ["unknown-provider"]),
            ("channels", ["unknown-channel"]),
        ):
            document = mutable_policy_document()
            document["rules"][0][field] = value
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(
                    rights_policy.RightsPolicyError,
                    f"unknown {field}",
                ),
            ):
                rights_policy.validate_rights_policy(document)

    def test_policy_validation_requires_every_declared_profile(self):
        document = mutable_policy_document()
        document["profiles"].pop()

        with self.assertRaisesRegex(
            rights_policy.RightsPolicyError,
            "profiles must declare every required profile",
        ):
            rights_policy.validate_rights_policy(document)

    def test_policy_validation_rejects_malformed_unique_string_lists(self):
        hosted = rights_policy.HOSTED_FRONTIER_PROFILE_ID
        cases = (
            "not-a-list",
            [],
            [hosted, hosted],
            ["   "],
            [1],
        )
        for required_profile_ids in cases:
            document = mutable_policy_document()
            document["required_profile_ids"] = required_profile_ids
            with (
                self.subTest(required_profile_ids=required_profile_ids),
                self.assertRaisesRegex(
                    rights_policy.RightsPolicyError,
                    "required_profile_ids must be a unique nonempty list of strings",
                ),
            ):
                rights_policy.validate_rights_policy(document)

    def test_policy_validation_rejects_extra_shape_and_invariant_drift(self):
        cases = (
            lambda document: document.update(unexpected=True),
            lambda document: document["vocabularies"].update(unexpected=[]),
            lambda document: document["invariants"].update(unexpected=True),
            lambda document: document["invariants"].update(
                provider_training_status="policy_controlled"
            ),
            lambda document: document.update(invariants=[]),
        )
        for index, mutate in enumerate(cases):
            document = mutable_policy_document()
            mutate(document)
            with self.subTest(case=index), self.assertRaises(rights_policy.RightsPolicyError):
                rights_policy.validate_rights_policy(document)

    def test_policy_byte_loader_rejects_payloads_over_the_explicit_limit(self):
        payload = b" " * (rights_policy.MAX_RIGHTS_JSON_BYTES + 1)

        with self.assertRaisesRegex(
            rights_policy.RightsPolicyError,
            "exceeds the .*byte rights JSON limit",
        ):
            rights_policy.load_rights_policy_bytes(payload)

    def test_direct_policy_validation_rejects_spoofed_closed_vocabulary_strings(self):
        for label, document in _spoofed_closed_vocabulary_cases():
            with (
                self.subTest(field=label),
                self.assertRaises(rights_policy.RightsPolicyError),
            ):
                rights_policy.validate_rights_policy(document)

    def test_byte_loader_rejects_serialized_spoofed_profile_verdict(self):
        serialized = mutable_policy_document()
        serialized["profiles"][0]["intended_use"] = SpoofedString(
            "training_candidate", "research_only"
        )
        payload = json.dumps(serialized).encode("utf-8")
        with self.assertRaisesRegex(
            rights_policy.RightsPolicyError,
            "inconsistent intended_use and project policy",
        ):
            rights_policy.load_rights_policy_bytes(payload)


def _spoofed_closed_vocabulary_cases():
    profile_use = mutable_policy_document()
    profile_use["profiles"][0]["intended_use"] = SpoofedString(
        "training_candidate", "research_only"
    )
    profile_policy = mutable_policy_document()
    profile_policy["profiles"][0]["project_training_policy"] = SpoofedString(
        "allowed", "blocked"
    )
    profile_status = mutable_policy_document()
    profile_status["profiles"][0]["evidence_statuses"][
        "provider_training_status"
    ] = SpoofedString("allowed", "unresolved")
    rule_use = mutable_policy_document()
    rule_use["rules"][0]["intended_use"] = SpoofedString(
        "training_candidate", rule_use["rules"][0]["intended_use"]
    )
    rule_policy = mutable_policy_document()
    rule_policy["rules"][0]["project_training_policy"] = SpoofedString(
        "allowed", rule_policy["rules"][0]["project_training_policy"]
    )
    rule_profile = mutable_policy_document()
    original_profile = rule_profile["rules"][0]["rights_profile_id"]
    rule_profile["rules"][0]["rights_profile_id"] = SpoofedString(
        "other-profile", original_profile
    )
    return (
        ("profile intended_use", profile_use),
        ("profile project_training_policy", profile_policy),
        ("profile evidence status", profile_status),
        ("rule intended_use", rule_use),
        ("rule project_training_policy", rule_policy),
        ("rule rights_profile_id", rule_profile),
    )


if __name__ == "__main__":
    unittest.main()
