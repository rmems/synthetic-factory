"""Exact generation token, cost, and serving-vendor aggregation."""
from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from ._contract import bind_import_twin, exact_fraction, json_number_from_fraction

_TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


def _plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _generation(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    generation = record.get("_generation")
    return generation if isinstance(generation, Mapping) else None


def _usage_mappings(records: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    usages = []
    for record in records:
        generation = _generation(record)
        usage = generation.get("usage") if generation is not None else None
        if isinstance(usage, Mapping):
            usages.append(usage)
    return usages


def _token_totals(usages: list[Mapping[str, Any]]) -> dict[str, int]:
    totals = {}
    for key in _TOKEN_KEYS:
        values = [
            usage[key]
            for usage in usages
            if _plain_int(usage.get(key)) and usage[key] >= 0
        ]
        if values:
            totals[key] = sum(values)
    return totals


def _cost_total(usages: list[Mapping[str, Any]]) -> Fraction | None:
    fractions = [
        fraction
        for usage in usages
        if (fraction := exact_fraction(usage.get("cost"))) is not None and fraction >= 0
    ]
    return sum(fractions, Fraction(0)) if fractions else None


def _serving_providers(records: list[Mapping[str, Any]]) -> list[str]:
    vendors = set()
    for record in records:
        generation = _generation(record)
        vendor = generation.get("serving_provider") if generation is not None else None
        if isinstance(vendor, str) and vendor:
            vendors.add(vendor)
    return sorted(vendors)


def generation_accounting(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate observable accounting without inventing absent measurements."""
    usages = _usage_mappings(records)
    result: dict[str, Any] = dict(_token_totals(usages))
    cost = _cost_total(usages)
    if cost is not None:
        result["cost"] = json_number_from_fraction(cost)
    vendors = _serving_providers(records)
    if vendors:
        result["serving_providers"] = vendors
    return result


bind_import_twin(__name__)
