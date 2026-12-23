"""Receive assembled bytes from the Rust builder and commit the verified seed catalog."""

import argparse
import json
import sys
from pathlib import Path

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("build_repair_catalog_v2")
    from . import compose_destination
    from .code_repair import catalog
    from .repair_catalog_v2_inputs import V1
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "build_repair_catalog_v2"
    )
    import compose_destination
    from code_repair import catalog
    from repair_catalog_v2_inputs import V1

FILES = ("programs.jsonl", "LICENSE.upstream", "CATALOG.json")


def verify_catalog(directory: Path) -> None:
    built = catalog.load_catalog(directory)
    if built.catalog_id != "python-repair-v2":
        raise ValueError("assembled the wrong catalog")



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

if __package__:
    _expose_package_sibling(__name__)
