"""Validate optional production timestamps for offline distillation replay."""

from . import distill_vocabulary, envelope
from .import_twins import bind_import_twin


def resolve_produced_at(value: str | None) -> str:
    if value is None:
        return envelope.utc_now_iso()
    if not distill_vocabulary.is_timestamp(value):
        raise envelope.ContractError("produced_at must be an ISO-8601 timestamp with timezone")
    return value


bind_import_twin(__name__)
