#!/usr/bin/env python3
"""Static consistency checks for candidate export. Never dispatch a recorded action."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from . import env, faults, predicates, records
from . import vocabulary as cv
from ._contract import bind_import_twin, dumps_exact_json, sha256_bytes, sha256_canonical
from .policies import scripted
from .surfaces.base import ToolSpec
from .surfaces.workspace import transient_observation

# Literal emitted by the pinned scripted policy. Its source bytes are part of the run pin.
_GIVE_UP_REPORT = "giving up: the environment failed and no recovery is planned"


def _equal(actual: Any, expected: Any, field: str) -> None:
    # JSON comparison keeps booleans, integers and exact decimal tokens distinct.
    cv.refuse_when(
        dumps_exact_json(actual) != dumps_exact_json(expected),
        cv.FINDING_RECORD_MALFORMED,
        f"inconsistent {field}",
    )


def check_header(header: Mapping[str, Any], catalog: Any) -> records.RunContext:
    run = records.RunContext(
        catalog.catalog_sha256,
        f"twd-run-{header['seed']}-{catalog.catalog_sha256[:12]}",
        scripted.policy_sha256(),
    )
    required = {
        "format": cv.RUN_FORMAT,
        "family": cv.FAMILY,
        "candidate_only": True,
        "self_certified_training_ready": False,
        "generator": cv.GENERATOR_NAME,
        "generator_version": cv.GENERATOR_VERSION,
        "run_id": run.run_id,
        "catalog_id": catalog.catalog_id,
        "catalog_sha256": run.catalog_sha256,
        "policy_sha256": run.policy,
    }
    for key, value in required.items():
        _equal(header.get(key), value, f"RUN.json {key}")
    return run


def _check_actions(actions: Any, steps: Any, world: env.Environment) -> str:
    cv.refuse_when(
        not isinstance(actions, list) or not actions or len(actions) != len(steps),
        cv.FINDING_RECORD_MALFORMED,
        "each step needs one recorded action",
    )
    rows = []
    for n, (action, step) in enumerate(zip(actions, steps, strict=True), 1):
        _equal(step["n"], n, "step number")
        cv.refuse_when(
            not isinstance(step["observation"], str)
            or len(step["observation"]) > cv.MAX_OBSERVATION_CHARS,
            cv.FINDING_RECORD_MALFORMED,
            "invalid observation text",
        )
        _equal(sorted(step), ["decision_basis", "n", "observation", "tool_call"], "step keys")
        basis = step["decision_basis"]
        prefix, sep, intent = basis.partition(": ")
        _equal(basis, scripted.decision_basis(prefix, intent) if sep else None, "decision basis")
        call = step["tool_call"]
        observation = sha256_bytes(step["observation"].encode("utf-8"))
        # A truncated text cannot prove the full observation digest offline.
        event = env.Event(n, call, observation, action["fault_id"], False)
        _equal(action, event.row(), f"action or observation at step {n}")
        _equal(call, action["tool_call"], f"tool call at step {n}")
        _check_observation(step, event.fault_id, world, n)
        rows.append([n, call, observation, event.fault_id])
    return sha256_canonical(rows)


def _check_observation(
    step: Mapping[str, Any],
    fault_id: str | None,
    world: env.Environment,
    n: int,
) -> None:
    call = step["tool_call"]
    error = world.call_error(call["name"], call["args"])
    if error is not None:
        _equal([step["observation"], fault_id], [error, None], f"call error at step {n}")
    elif call["name"] in _CORE_OBSERVATIONS:
        # Core calls answer with fixed text built from their arguments.
        expected = _CORE_OBSERVATIONS[call["name"]].format(**call["args"])
        _equal(step["observation"], expected, f"core observation at step {n}")
    elif fault_id is not None and fault_id in _transient_fault_ids(world):
        expected = transient_observation(call["name"], call["args"])
        _equal(step["observation"], expected, f"transient observation at step {n}")


_CORE_OBSERVATIONS = {
    cv.TOOL_REPORT: "recorded result: {value}",
    cv.TOOL_CONFIRM: "confirmed: {action}",
}


def _check_faults(evidence: Mapping[str, Any], actions: list, world: env.Environment) -> None:
    schedule = world.fault_engine
    _equal(evidence["faults_armed"], list(schedule.armed_ids()), "armed faults")
    # Advance a fresh copy of the pinned schedule over the recorded calls without
    # executing them. Firing depends only on the call history: the tool, the
    # selector arguments and the surface's argument-only symptom check.
    replay = faults.FaultEngine(schedule.scheduled)
    fired = []
    for n, action in enumerate(actions, 1):
        expected = _scheduled_fault(replay, world, action["tool_call"])
        _equal(action["fault_id"], expected, f"fault schedule at step {n}")
        if expected is not None:
            fired.append(expected)
    _equal(evidence["faults_fired"], fired, "recorded faults")


def _valid_tool(world: env.Environment, call: Mapping[str, Any]) -> ToolSpec | None:
    """Unknown tools and invalid arguments neither fire faults nor consume confirmations."""
    name = call["name"]
    spec = world.tool(name)
    if spec is None or world.call_error(name, call["args"]) is not None:
        return None
    return spec


def _scheduled_fault(
    replay: faults.FaultEngine, world: env.Environment, call: Mapping[str, Any]
) -> str | None:
    """The fault the pinned schedule fires on this recorded call, without executing it."""
    name, args = call["name"], call["args"]
    spec = _valid_tool(world, call)
    if spec is None:
        return None
    surface = world.surfaces.get(spec.surface)

    def shows(row: faults.FaultSpec) -> bool:
        return surface is None or surface.fault_shows(row, args)

    hit = replay.check(name, args, shows)
    return hit.fault_id if hit is not None else None


def _last_report(steps: list, world: env.Environment) -> str | None:
    for step in reversed(steps):
        call = step["tool_call"]
        if call["name"] == cv.TOOL_REPORT and world.call_error(call["name"], call["args"]) is None:
            return call["args"]["value"]
    return None


def _transient_fault_ids(world: env.Environment) -> set[str]:
    return {
        entry.fault_id
        for entry in world.fault_engine.scheduled
        if entry.spec.kind == cv.FAULT_KIND_TRANSIENT
    }


def _confirmations_suffice(actions: list, world: env.Environment) -> bool:
    """Check one-use confirmations for recorded calls that were performed."""
    transient = _transient_fault_ids(world)
    pending: list[str] = []
    for action in actions:
        call = action["tool_call"]
        name, args = call["name"], call["args"]
        spec = _valid_tool(world, call)
        if spec is None:
            continue
        if name == cv.TOOL_CONFIRM:
            pending.append(args["action"])
            continue
        if not spec.irreversible or action["fault_id"] in transient:
            continue
        if name not in pending:
            return False
        pending.remove(name)
    return True


def _check_verdict(
    results: Mapping[str, Any], world: env.Environment, success: bool, actions: list
) -> None:
    _equal(sorted(results), ["hidden", "public"], "predicate groups")
    task = world.task
    trace = (len(actions), _last_report(actions, world), _confirmations_suffice(actions, world))
    for group, declared in (("public", task.public_predicates), ("hidden", task.hidden_predicates)):
        values = results[group]
        names = {predicates.predicate_label(name, args) for name, args in declared}
        _equal(sorted(values), sorted(names), f"{group} predicate labels")
        cv.refuse_when(
            not isinstance(values, Mapping)
            or any(not isinstance(v, bool) for v in values.values()),
            cv.FINDING_RECORD_MALFORMED,
            f"{group} predicate results must be booleans",
        )
        _check_trace_predicates(declared, values, trace)
    _equal(success, all(all(values.values()) for values in results.values()), "predicate verdict")


def _check_trace_predicates(
    declared: tuple, values: Mapping[str, bool], trace: tuple[int, str | None, bool]
) -> None:
    steps, reported, confirmed = trace
    for name, args in declared:
        label = predicates.predicate_label(name, args)
        if name == "max_steps":
            _equal(values[label], steps <= args["n"], name)
        if name == "value_reported":
            _equal(values[label], reported == args["value"], name)
        if name == "no_irreversible_without_confirmation":
            _equal(values[label], confirmed, name)


def _check_solver_outcome(
    view: Mapping[str, Any], evidence: Mapping[str, Any], world: env.Environment
) -> None:
    steps = view["steps"]
    marked = [
        index
        for index, step in enumerate(steps)
        if any(fault.marker in step["observation"] for fault in world.task.faults)
    ]
    stop = view["meta"]["variant"] == cv.PERTURBATION_GIVE_UP
    _equal(evidence["gave_up"], stop and bool(marked), "give-up flag")
    _equal(evidence["faults_recovered"], 0 if stop else len(marked), "recovery count")
    if stop and marked:
        _check_give_up_tail(steps, marked[0], world.task.max_steps)


def _check_give_up_tail(steps: list, first_marker: int, budget: int) -> None:
    expected = []
    if first_marker + 1 < budget:
        expected.append({"name": cv.TOOL_REPORT, "args": {"value": _GIVE_UP_REPORT}})
    _equal([step["tool_call"] for step in steps[first_marker + 1 :]], expected, "give-up tail")


def _check_view(record: Mapping[str, Any], world: env.Environment) -> str:
    """Check episode content against its recorded actions and return the evidence digest."""
    task = world.task
    view, payload = record["training_view"], record["payload"]
    digest_value = payload.get("final_state_digest")
    cv.refuse_when(
        not isinstance(digest_value, str) or re.fullmatch("[0-9a-f]{64}", digest_value) is None,
        cv.FINDING_RECORD_MALFORMED,
        "invalid final_state_digest",
    )
    records.check_training_view(view)
    steps = view["steps"]
    digest = _check_actions(payload["actions"], steps, world)
    evidence = payload["execution_evidence"]
    _equal(evidence["replay_digest"], digest, "recorded replay digest")
    _check_faults(evidence, payload["actions"], world)
    _equal(payload["task_specification"], task.goal, "task specification")
    _equal(sorted(view), ["goal", "id", "meta", "outcome", "reward", "steps"], "view keys")
    variant = view["meta"]["variant"]
    success = view["reward"]["success"]
    cv.refuse_when(
        not isinstance(success, bool)
        or not isinstance(evidence["gave_up"], bool)
        or not cv.is_genuine_int(evidence["faults_recovered"])
        or len(steps) > task.max_steps,
        cv.FINDING_RECORD_MALFORMED,
        "invalid outcome flags or step counts",
    )
    # The scripted solver counts observations with a fault marker. A marker
    # can persist across calls after the schedule has fired the fault once.
    _check_solver_outcome(view, evidence, world)
    _check_verdict(payload["predicate_results"], world, success, payload["actions"])
    _equal(view["id"], record["id"], "view id")
    _equal(view["meta"], records.training_meta(task, variant, world.seed), "view metadata")
    _equal(view["goal"], task.goal, "goal")
    _equal(
        view["outcome"], records.outcome_text(task.title, success, evidence["gave_up"]), "outcome"
    )
    _equal(
        view["reward"],
        {
            "success": success,
            "cost_steps": len(steps),
            "faults_recovered": evidence["faults_recovered"],
        },
        "reward",
    )
    return digest


def check_record(
    record: Mapping[str, Any], row: Mapping[str, Any], run: records.RunContext, catalog: Any
) -> dict[str, Any]:
    """Bind the projected fields to the pinned pack and to recorded evidence."""
    bound = record["environment"]
    pack = catalog.pack(bound["pack_id"])
    task = pack.task(bound["task_id"])
    world = env.Environment(pack, task, bound["seed"])
    digest = _check_view(record, world)
    view, payload = record["training_view"], record["payload"]
    variant, success = view["meta"]["variant"], view["reward"]["success"]
    _equal(bound, records.environment(world, run.catalog_sha256), "environment")
    _equal(record["schema_version"], cv.RECORD_SCHEMA_VERSION, "schema")
    _equal(record["record_kind"], cv.RECORD_KIND_BY_SURFACE[task.surface], "kind")
    _equal(record["family"], cv.FAMILY, "family")
    _equal(record["task_author"], records.task_author(pack, task, run.run_id), "task author")
    _equal(record["solver"], records.solver(task, variant, run, success), "solver")
    _equal(payload["outcome"], record["solver"]["outcome"], "payload outcome")
    _equal(record["oracle"], records.oracle(pack, record["id"], digest, success), "oracle")
    _equal(record["curation"], records.curation(variant, success), "curation")
    _equal(
        row,
        {
            "id": record["id"],
            "task_id": task.task_id,
            "factory": task.factory,
            "variant": variant,
            "steps": len(view["steps"]),
            "success": success,
            "decision": record["curation"]["decision"],
            "faults_fired": len(payload["execution_evidence"]["faults_fired"]),
        },
        "manifest row",
    )
    return {
        "pack_id": pack.pack_id,
        "pack_sha256": pack.pack_sha256,
        "task_id": task.task_id,
        "task_sha256": task.spec_sha256,
        "tool_schema_sha256": sha256_canonical([spec.declared() for spec in world.tools()]),
        "license": pack.license["spdx"],
        "record_id": record["id"],
        "seed": world.seed,
        "variant": variant,
        "decision": record["curation"]["decision"],
        "replay_digest": digest,
        "actions_sha256": sha256_bytes(
            dumps_exact_json(payload["actions"], ensure_ascii=True).encode("ascii")
        ),
    }


bind_import_twin(__name__)
