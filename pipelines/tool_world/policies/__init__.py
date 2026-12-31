"""Solvers that propose actions to the environment; none of them authors an observation."""

from __future__ import annotations

from .._contract import bind_import_twin
from . import scripted

# Make plan inspection public without changing the source-pinned solver bytes.
from .scripted import _plan as variant_plan

__all__ = ["scripted", "variant_plan"]

bind_import_twin(__name__)
