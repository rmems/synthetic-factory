"""Validate optional production timestamps for offline distillation replay."""

from . import envelope
from .import_twins import bind_import_twin


def resolve_produced_at(value: str | None) -> str:
    if value is None:
        return envelope.utc_now_iso()
    if not isinstance(value, str) or not envelope.ISO_8601_RE.fullmatch(value):
        raise envelope.ContractError("produced_at must be an ISO-8601 timestamp with timezone")
    return value


bind_import_twin(__name__)
