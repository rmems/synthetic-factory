"""Production timestamps for offline distillation replay."""

import sys

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("distillation_timestamps")
    from .oracle_grounded import distill_contract as oc
    from .oracle_grounded.distill_vocabulary import is_timestamp
else:
    # Join an in-progress qualified import without changing the sealed package registry.
    package = sys.modules.get("pipelines")
    local_sibling = getattr(package, "_local_package_sibling", None)
    load_sibling = getattr(package, "_load_package_sibling", None)
    if local_sibling and load_sibling:
        name = "distillation_timestamps"
        if local_sibling(name, allow_initializing=True) is not None:
            load_sibling(name)
            sibling = local_sibling(name)
            if sibling is not None:
                sys.modules[name] = sibling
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
