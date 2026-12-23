"""Publish the Rust builder's validated catalog through Factory's pinned directory writer."""

import argparse
import json
import subprocess
from pathlib import Path

from pipelines import compose_destination
from pipelines.repair_catalog_v2_inputs import ROOT, V1

FILES = ("programs.jsonl", "LICENSE.upstream", "CATALOG.json")


def build(destination: Path) -> None:
    command = ["cargo", "run", "--locked", "--quiet", "--manifest-path", "rust/repair-catalog/Cargo.toml"]
    result = subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE)
    publish(destination, json.loads(result.stdout))


def publish(destination: Path, files: dict[str, str]) -> None:
    pinned = compose_destination.create_pinned_destination(V1, destination)
    try:
        for name in FILES:
            compose_destination.write_pinned_new_bytes(pinned, name, files[name].encode("utf-8"))
        pinned.begin_commit()
        pinned.finish()
    except BaseException:
        pinned.cleanup()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new directory outside outputs/raw")
    build(parser.parse_args().destination)
