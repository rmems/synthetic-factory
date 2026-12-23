"""Receive assembled bytes from the Rust builder and commit the verified seed catalog."""

import argparse
import json
import sys
from pathlib import Path

from pipelines import compose_destination
from pipelines.code_repair import catalog
from pipelines.code_repair.catalog_metadata import V2_FORMAT
from pipelines.repair_catalog_v2_inputs import V1, exclusions

FILES = ("programs.jsonl", "LICENSE.upstream", "CATALOG.json")


def verify_catalog(directory: Path) -> None:
    built = catalog.load_catalog(directory)
    denied = exclusions()
    identity = (built.catalog_id, built.meta.get("format"), built.meta.get("denylist_sha256"))
    if identity != ("python-repair-v2", V2_FORMAT, denied.sha256):
        raise ValueError("catalog identity or denylist pin differs from the reviewed build")
    if any(p.program_id in denied or p.split == "held_out" for p in built.programs):
        raise ValueError("assembled catalog contains excluded programs")


def publish(destination: Path, files: dict[str, str]) -> None:
    pinned = compose_destination.create_pinned_destination(V1, destination)
    try:
        for name in FILES:
            compose_destination.write_pinned_new_bytes(pinned, name, files[name].encode("utf-8"))
        pinned.begin_commit()
        verify_catalog(Path("/proc/self/fd") / str(pinned.destination_descriptor))
        pinned.finish()
    except BaseException:
        pinned.cleanup()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new directory outside outputs/raw")
    publish(parser.parse_args().destination, json.load(sys.stdin.buffer))
