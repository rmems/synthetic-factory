"""Verify observable call facts without executing a tool or reconstructing mutable state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import env, faults
from . import vocabulary as cv
from ._contract import bind_import_twin
from .surfaces import delegation, mcp, workspace, workspace_suites
from .surfaces.base import canonical_text

_CORE_OBSERVATIONS = {
    cv.TOOL_REPORT: "recorded result: {value}",
    cv.TOOL_CONFIRM: "confirmed: {action}",
}


def _require(matches: bool, field: str, n: int) -> None:
    cv.refuse_when(not matches, cv.FINDING_RECORD_MALFORMED, f"inconsistent {field} at step {n}")


class ObservationChecks:
    """Count valid requests and spawns in one recorded episode, independently of step numbers."""

    def __init__(self, world: env.Environment) -> None:
        self.world = world
        self.requests = 0
        self.initialized: set[str] = set()
        self.drifted: set[str] = set()
        self.spawns = 0

    def check(self, step: Mapping[str, Any], hit: faults.ScheduledFault | None, n: int) -> None:
        call, text = step["tool_call"], step["observation"]
        name, args = call["name"], call["args"]
        error = self.world.call_error(name, args)
        if error is not None:
            _require(text == error, "call error", n)
        elif name in _CORE_OBSERVATIONS:
            _require(text == _CORE_OBSERVATIONS[name].format(**args), "core observation", n)
        elif name == cv.TOOL_MCP:
            self._check_mcp(args, hit.spec.kind if hit else None, text, n)
        elif name == cv.TOOL_AGENT and args["action"] == "spawn":
            _require(text == self._spawn(args), "spawn observation", n)
        elif hit is not None:
            self._check_fault(call, hit.spec, text, n)

    def _check_fault(
        self, call: Mapping[str, Any], spec: faults.FaultSpec, text: str, n: int
    ) -> None:
        args = call["args"]
        if spec.surface == cv.SURFACE_BROWSER:
            browser = self.world.surfaces[cv.SURFACE_BROWSER]
            path, error = browser.navigation_target(args, spec.kind)
            if error is not None:
                _require(text == error, "navigation observation", n)
            else:
                url = browser.site.origin + browser.site.redirected_path(path)
                _require(text.startswith(f"url: {url}\n"), "page observation", n)
        elif spec.kind == workspace.FAULT_TRANSIENT:
            expected = workspace.transient_observation(call["name"], args)
            _require(text == expected, "transient observation", n)
        elif spec.kind == workspace.FAULT_TRUNCATED:
            _require(
                workspace.truncated_read_matches(args["path"], text), "truncated observation", n
            )
        elif spec.kind == workspace.FAULT_FLAKY_TEST:
            # Other failures depend on file contents. Only this timeout is fixed.
            if args["suite"] in self.world.surfaces[cv.SURFACE_WORKSPACE].suites:
                line = workspace_suites.timeout_line(spec.params["case"])
                _require(f"\n{line}\n" in text + "\n", "timeout observation", n)

    def _spawn(self, args: Mapping[str, Any]) -> str:
        error = delegation.spawn_error(args)
        if error is not None:
            return error
        self.spawns += 1
        return delegation.spawn_acknowledgment(
            f"w{self.spawns}", args["role"], tuple(args.get("scope") or ())
        )

    def _check_mcp(self, args: Mapping[str, Any], kind: str | None, text: str, n: int) -> None:
        self.requests += 1
        server = args["server"]
        if kind == mcp.FAULT_SCHEMA_DRIFT and server not in self.drifted:
            self.drifted.add(server)
            notice, _, text = text.partition("\n")
            _require(notice == mcp.TOOLS_CHANGED and bool(text), "drift observation", n)
        body = self._fixed_response(args, kind)
        if body is not None:
            _require(text == canonical_text(body), "MCP observation", n)

    def _fixed_response(self, args: Mapping[str, Any], kind: str | None) -> dict[str, Any] | None:
        server, method = args["server"], args["method"]
        if kind == mcp.FAULT_SERVER_RESTART:
            self.initialized.discard(server)
        error = mcp.transport_error(self.requests, kind)
        if error is not None:
            return error
        if method == "initialize":
            self.initialized.add(server)
        elif server not in self.initialized:
            return mcp.uninitialized_error(self.requests)
        elif method == "tools/list" and kind == mcp.FAULT_EMPTY_FIRST_PAGE:
            if args.get("params", {}).get("cursor") is None:
                return mcp.empty_page(self.requests)
        return None


bind_import_twin(__name__)
