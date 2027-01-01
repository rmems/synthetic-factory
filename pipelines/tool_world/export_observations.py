"""Verify observable call facts without executing a tool or reconstructing mutable state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import env, faults
from . import vocabulary as cv
from ._contract import bind_import_twin
from .export_argument_errors import call_error_matches
from .export_mcp import McpChecks
from .surfaces import delegation, workspace, workspace_suites

_CORE_OBSERVATIONS = {
    cv.TOOL_REPORT: "recorded result: {value}",
    cv.TOOL_CONFIRM: "confirmed: {action}",
}


def _require(matches: bool, field: str, n: int) -> None:
    cv.refuse_when(not matches, cv.FINDING_RECORD_MALFORMED, f"inconsistent {field} at step {n}")


def _matches_failure(line: str, case: Mapping[str, Any], timed_out: str) -> bool:
    if case["id"] == timed_out:
        return line == workspace_suites.timeout_line(timed_out)
    check = case["check"]
    prefix = f"FAIL {case['id']}: {check['path']}"
    if line == f"{prefix} does not exist":
        return True
    if check["kind"] == "file_contains":
        return line == f"{prefix} lacks {check['text']!r}"
    if check["kind"] == "file_not_contains":
        return line == f"{prefix} still contains {check['text']!r}"
    return check["kind"] == "file_sha256" and line == f"{prefix} content differs"


def _failure_messages(case: Mapping[str, Any], timed_out: str) -> tuple[str, ...]:
    if case["id"] == timed_out:
        return (workspace_suites.timeout_line(timed_out),)
    check = case["check"]
    prefix = f"FAIL {case['id']}: {check['path']}"
    messages = [f"{prefix} does not exist"]
    if check["kind"] == "file_contains":
        messages.append(f"{prefix} lacks {check['text']!r}")
    elif check["kind"] == "file_not_contains":
        messages.append(f"{prefix} still contains {check['text']!r}")
    elif check["kind"] == "file_sha256":
        messages.append(f"{prefix} content differs")
    return tuple(messages)


def _failure_counts(cases: list, timed_out: str, text: str) -> set[int]:
    """Count valid full failure messages, consuming one LF between messages."""
    states = {(0, 0, 0)}
    for case in cases:
        following = set(states)
        is_timeout = case["id"] == timed_out
        messages = _failure_messages(case, timed_out)
        for position, count, timed in states:
            for message in messages:
                if not text.startswith(message, position):
                    continue
                end = position + len(message)
                if end != len(text) and (text[end] != "\n" or end + 1 == len(text)):
                    continue
                following.add(
                    (len(text) if end == len(text) else end + 1, count + 1, timed + is_timeout)
                )
        states = following
    return {
        count for position, count, timed in states if position == len(text) and timed == 1
    }


def _ordered_failures(cases: list, timed_out: str, failures: list[str] | str) -> bool:
    """A suite emits at most one full failure message per case, in declaration order."""
    text = failures if isinstance(failures, str) else "\n".join(failures)
    return bool(_failure_counts(cases, timed_out, text))


class ObservationChecks:
    """Count valid requests and spawns in one recorded episode, independently of step numbers."""

    def __init__(self, world: env.Environment) -> None:
        self.world = world
        self.mcp = McpChecks(world.pack.servers)
        self.spawns = 0

    def check(self, step: Mapping[str, Any], hit: faults.ScheduledFault | None, n: int) -> None:
        call, text = step["tool_call"], step["observation"]
        name, args = call["name"], call["args"]
        error = self.world.call_error(name, args)
        if error is not None:
            _require(call_error_matches(text, error), "call error", n)
        elif name in _CORE_OBSERVATIONS:
            _require(text == _CORE_OBSERVATIONS[name].format(**args), "core observation", n)
        elif name == cv.TOOL_MCP:
            self.mcp.check(args, hit.spec.kind if hit else None, text, n)
        else:
            self._check_surface(call, hit, text, n)

    def _check_surface(
        self, call: Mapping[str, Any], hit: faults.ScheduledFault | None, text: str, n: int
    ) -> None:
        name, args = call["name"], call["args"]
        if name == cv.TOOL_BROWSER and args["action"] == "navigate":
            self._check_navigation(args, hit, text, n)
        elif name == cv.TOOL_AGENT and args["action"] == "spawn":
            _require(text == self._spawn(args), "spawn observation", n)
        elif hit is not None:
            self._check_workspace(call, hit.spec, text, n)

    def _check_navigation(
        self, args: Mapping[str, Any], hit: faults.ScheduledFault | None, text: str, n: int
    ) -> None:
        browser = self.world.surfaces[cv.SURFACE_BROWSER]
        kind = hit.spec.kind if hit else None
        path, error = browser.navigation_target(args, kind)
        if error is not None:
            _require(text == error, "navigation observation", n)
            return
        header = browser.navigation_header(path, kind, hit.spec.params if hit else {})
        _require(text.startswith(header), "page observation", n)

    def _check_workspace(
        self, call: Mapping[str, Any], spec: faults.FaultSpec, text: str, n: int
    ) -> None:
        args = call["args"]
        if spec.kind == workspace.FAULT_TRANSIENT:
            expected = workspace.transient_observation(call["name"], args)
            _require(text == expected, "transient observation", n)
        elif spec.kind == workspace.FAULT_TRUNCATED:
            _require(
                workspace.truncated_read_matches(args["path"], text), "truncated observation", n
            )
        elif spec.kind == workspace.FAULT_FLAKY_TEST:
            self._check_timeout(args["suite"], spec.params["case"], text, n)

    def _check_timeout(self, suite: str, case: str, text: str, n: int) -> None:
        suites = self.world.surfaces[cv.SURFACE_WORKSPACE].suites
        if suite not in suites:
            expected = workspace.unknown_suite(suite, suites)
            _require(text == expected, "unknown suite observation", n)
            return
        header, separator, failures = text.partition("\n")
        cases = suites[suite]["cases"]
        total = len(cases)
        counts = _failure_counts(cases, case, failures if separator else "")
        _require(bool(counts), "timeout observation", n)
        _require(
            any(
                header == workspace.suite_header(suite, total - failed, failed)
                for failed in counts
            ),
            "suite observation",
            n,
        )

    def _spawn(self, args: Mapping[str, Any]) -> str:
        error = delegation.spawn_error(args)
        if error is not None:
            return error
        self.spawns += 1
        return delegation.spawn_acknowledgment(
            f"w{self.spawns}", args["role"], tuple(args.get("scope") or ())
        )


bind_import_twin(__name__)
