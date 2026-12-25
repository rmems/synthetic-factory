"""Production timestamps for offline distillation replay."""

import sys

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("distillation_timestamps")
    from .oracle_grounded import distill_contract as oc
    from .oracle_grounded.distill_vocabulary import is_timestamp
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "distillation_timestamps"
    )
    from oracle_grounded import distill_contract as oc
    from oracle_grounded.distill_vocabulary import is_timestamp


def resolve_produced_at(value: str | None) -> str:
    if value is None:
        return oc.utc_now_iso()
    if not is_timestamp(value):
        raise oc.ContractError("produced_at must be an ISO-8601 timestamp with timezone")
    if not value.endswith("Z") and int(value[-2:]) > 59:
        raise oc.ContractError("produced_at timezone offset minutes must be between 00 and 59")
    return value


if __package__:
    _expose_package_sibling(__name__)
