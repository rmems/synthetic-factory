"""Model-channel commands: generate, discover-openrouter, launch specs.

Exit codes: 0 on success, 2 on a coded refusal or usage error.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import generate, hyperagent, hyperagent_web, openai_client, openrouter
from . import ollama as ollama_mod
from . import source_policy as policy
from . import vllm as vllm_mod
from ._contract import bind_import_twin, dumps_exact_json, load_strict_json

if __name__.startswith("pipelines."):
    from ..operator_paths import confine_named, operator_path
else:
    from operator_paths import confine_named, operator_path

_GENERATE_PATHS = {
    "task": "--task",
    "out": "--out",
    "openrouter_snapshot": "--openrouter-snapshot",
    "hyperagent_evidence": "--hyperagent-evidence",
    "hyperagent_output": "--hyperagent-output",
    "runtime_json": "--runtime-json",
}
_DISCOVER_PATHS = {"snapshot": "--snapshot"}
_WEB_PATHS = {
    "task": "--task",
    "records_jsonl": "--records-jsonl",
    "manifest": "--manifest",
    "out": "--out",
    "hyperagent_evidence": "--hyperagent-evidence",
    "provider_evidence": "--provider-evidence",
}
_GENERATE_DESTINATIONS = frozenset({"out"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="model_channel_cli.py", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    gen = commands.add_parser("generate", help="bounded task into candidate records")
    gen.add_argument("--path-id", required=True)
    gen.add_argument("--task", type=Path, required=True)
    gen.add_argument("--endpoint", default=None)
    gen.add_argument("--out", type=Path, required=True)
    gen.add_argument("--api-key", default=None)
    gen.add_argument("--openrouter-snapshot", type=Path, default=None)
    gen.add_argument("--hyperagent-evidence", type=Path, default=None)
    gen.add_argument("--hyperagent-output", type=Path, default=None)
    gen.add_argument("--runtime-json", type=Path, default=None)
    gen.add_argument("--produced-at", default=None)
    gen.add_argument("--json", action="store_true")

    disc = commands.add_parser(
        "discover-openrouter",
        help="list models in a distillable snapshot (not an admit-list)",
    )
    disc.add_argument("--snapshot", type=Path, required=True)
    disc.add_argument("--json", action="store_true")

    spec = commands.add_parser("vllm-spec", help="print the pinned local vLLM launch spec")
    spec.add_argument("--path-id", required=True)
    spec.add_argument("--runtime-version", required=True)
    spec.add_argument("--device", required=True)
    spec.add_argument("--container-image", default=None)
    spec.add_argument("--container-digest", default=None)
    spec.add_argument("--json", action="store_true")

    ospec = commands.add_parser("ollama-spec", help="print the pinned local Ollama launch spec")
    ospec.add_argument("--path-id", required=True)
    ospec.add_argument("--ollama-version", required=True)
    ospec.add_argument("--device", required=True)
    ospec.add_argument("--num-ctx", type=int, default=None)
    ospec.add_argument("--json", action="store_true")

    web = commands.add_parser(
        "ingest-hyperagent-web",
        help="validate native Hyperagent website JSONL and manifest artifacts",
    )
    web.add_argument("--task", type=Path, required=True)
    web.add_argument("--records-jsonl", type=Path, required=True)
    web.add_argument("--manifest", type=Path, required=True)
    web.add_argument("--hyperagent-evidence", type=Path, required=True)
    web.add_argument("--provider-evidence", type=Path, default=None)
    web.add_argument("--out", type=Path, required=True)
    web.add_argument("--produced-at", default=None)
    web.add_argument("--json", action="store_true")
    return parser


def _print(payload: Any, as_json: bool) -> None:
    if as_json:
        sys.stdout.write(dumps_exact_json(payload) + "\n")
        return
    if isinstance(payload, dict):
        sys.stdout.write(json.dumps(payload, indent=2, allow_nan=False) + "\n")
        return
    sys.stdout.write(str(payload) + "\n")


def _input_object(path: Path, *, argument: str) -> dict:
    try:
        confined = operator_path(path, argument=argument)
    except argparse.ArgumentTypeError as exc:
        raise ValueError(str(exc)) from exc
    payload = load_strict_json(confined.read_bytes())
    if not isinstance(payload, dict):
        raise TypeError(f"{confined} must contain a JSON object")
    return payload


def _confine_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.command == "generate":
        confined = confine_named(
            parser, args, _GENERATE_PATHS, _GENERATE_DESTINATIONS
        )
    elif args.command == "discover-openrouter":
        confined = confine_named(parser, args, _DISCOVER_PATHS)
    elif args.command == "ingest-hyperagent-web":
        confined = confine_named(parser, args, _WEB_PATHS, _GENERATE_DESTINATIONS)
    else:
        return
    for name, value in confined.items():
        setattr(args, name, value)


def _run_generate(args: argparse.Namespace) -> int:
    task = _input_object(args.task, argument="--task")
    runtime = None
    if args.runtime_json is not None:
        runtime = _input_object(args.runtime_json, argument="--runtime-json")
    attempted = 1
    rejected: list[str] = []
    accepted: list[dict[str, Any]] = []
    try:
        record = generate.generate_candidate(
            args.path_id,
            task,
            endpoint=args.endpoint,
            api_key=args.api_key,
            runtime=runtime,
            openrouter_snapshot=args.openrouter_snapshot,
            hyperagent_evidence=args.hyperagent_evidence,
            hyperagent_output=args.hyperagent_output,
            generated_at=args.produced_at,
        )
        accepted.append(record)
    except (
        generate.GenerateError,
        policy.SourcePolicyError,
        openrouter.OpenRouterError,
        hyperagent.HyperagentError,
        openai_client.OpenAIClientError,
        vllm_mod.VLLMSpecError,
        ollama_mod.OllamaSpecError,
    ) as exc:
        rejected.append(str(exc))
    summary = generate.write_run(
        args.out,
        path_id=args.path_id,
        records=accepted,
        attempted=attempted,
        rejected=rejected,
        produced_at=args.produced_at or record_stamp(accepted),
    )
    _print(summary, args.json)
    return 0 if accepted else 2


def record_stamp(accepted: list[dict[str, Any]]) -> str:
    if accepted:
        meta = accepted[0].get("meta") or {}
        stamp = meta.get("generated_at")
        if isinstance(stamp, str) and stamp:
            return stamp
    return generate.utc_now()


def _web_attempted(path: Path) -> int:
    try:
        return sum(1 for line in path.read_bytes().splitlines() if line.strip())
    except OSError:
        return 0


def _run_web_ingest(args: argparse.Namespace) -> int:
    task = _input_object(args.task, argument="--task")
    row = policy.reviewed_row(hyperagent_web.WEB_ROW_PATH_ID)
    accepted: list[dict[str, Any]] = []
    rejected: list[str] = []
    attempted = _web_attempted(args.records_jsonl)
    try:
        approval = hyperagent_web.load_approval(args.hyperagent_evidence)
        accepted = hyperagent_web.ingest_web_artifacts(
            task=task,
            records_jsonl=args.records_jsonl,
            manifest_path=args.manifest,
            row=row,
            approval=approval,
            provider_evidence_path=args.provider_evidence,
        )
    except (
        hyperagent_web.HyperagentWebError,
        generate.GenerateError,
        hyperagent.HyperagentError,
    ) as exc:
        rejected.append(str(exc))
    summary = generate.write_run(
        args.out,
        path_id=row["path_id"],
        records=accepted,
        attempted=attempted,
        rejected=rejected,
        produced_at=args.produced_at or record_stamp(accepted),
    )
    _print(summary, args.json)
    return 0 if accepted else 2


def _run_discover(args: argparse.Namespace) -> int:
    snapshot = openrouter.load_snapshot(args.snapshot, argument="--snapshot")
    admitted = {row["model_id"] for row in policy.reviewed_rows()
                if row["channel"] == "openrouter_api"}
    listing = []
    for item in snapshot["data"]:
        model_id = item.get("id") if isinstance(item, Mapping) else None
        listing.append(
            {
                "id": model_id,
                "in_reviewed_pilot": model_id in admitted,
                "distillable_catalog_member": True,
            }
        )
    payload = {
        "source_url": snapshot.get("source_url"),
        "retrieved_at": snapshot.get("retrieved_at"),
        "count": len(listing),
        "models": listing,
        "authority": "snapshot_membership_not_hardcoded_allow_list",
    }
    _print(payload, args.json)
    return 0


def _run_vllm_spec(args: argparse.Namespace) -> int:
    spec = vllm_mod.launch_spec(
        args.path_id,
        runtime_version=args.runtime_version,
        device=args.device,
        container_image=args.container_image,
        container_digest=args.container_digest,
    )
    _print(spec, args.json)
    return 0


def _run_ollama_spec(args: argparse.Namespace) -> int:
    spec = ollama_mod.launch_spec(
        args.path_id,
        ollama_version=args.ollama_version,
        device=args.device,
        num_ctx=args.num_ctx,
    )
    _print(spec, args.json)
    return 0


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _confine_args(parser, args)
    try:
        if args.command == "generate":
            return _run_generate(args)
        if args.command == "discover-openrouter":
            return _run_discover(args)
        if args.command == "vllm-spec":
            return _run_vllm_spec(args)
        if args.command == "ollama-spec":
            return _run_ollama_spec(args)
        if args.command == "ingest-hyperagent-web":
            return _run_web_ingest(args)
    except (OSError, TypeError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    parser.error(f"unknown command {args.command}")


if __name__ == "__main__":
    raise SystemExit(run())


bind_import_twin(__name__)
