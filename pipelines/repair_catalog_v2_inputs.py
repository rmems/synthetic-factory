"""Read the pinned Python inputs for the Rust python-repair-v2 catalog builder."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

if __package__:
    from . import _assert_direct_sibling, _expose_package_sibling

    _assert_direct_sibling("repair_catalog_v2_inputs")
    from .code_repair import catalog, catalog_build, lineage
    from .code_repair.catalog_eligibility import exclusions
else:
    getattr(sys.modules.get("pipelines"), "_join_package_sibling", lambda name: None)(
        "repair_catalog_v2_inputs"
    )
    from code_repair import catalog, catalog_build, lineage
    from code_repair.catalog_eligibility import exclusions

ROOT = Path(__file__).resolve().parents[1]
V1 = ROOT / "catalogs/python-repair-v1"
EXCERPT = ROOT / "rust/repair-catalog/inputs/a10n.py.txt"
EXCERPT_SHA256 = "42b0f09239a3365a5cea23848e881b14e428977fd2b02f1e5685ba265df697ee"
BOLTONS = catalog_build.Upstream(
    "mahmoud/boltons", "c23dbdadb6fecdf505eb4231559561913b84c13f", "BSD-3-Clause", "",
)


def second_source(policy: lineage.SplitPolicy) -> tuple[dict, str]:
    raw = EXCERPT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != EXCERPT_SHA256:
        raise ValueError("boltons source excerpt differs from the reviewed bytes")
    text = raw.decode("utf-8")
    notice = text.split("\n\n", 1)[0] + "\n"
    path, function = "boltons/strutils.py", "a10n"
    program_id = catalog_build.program_id_for(BOLTONS, path, function)
    examples = catalog.examples_of(text, function)
    digest = lineage.structure_digest(text)
    member = lineage.Member(program_id, path, digest)
    group = lineage.group_ids((member,))[program_id]
    oracle = (
        "def reference(word):\n"
        "    middle = len(word) - 2\n"
        "    return word if middle <= 0 else '{}{}{}'.format(word[0], middle, word[-1])\n"
    )
    return {
        "program_id": program_id,
        "family": "strings",
        "upstream": {
            "repository": BOLTONS.repository, "commit": BOLTONS.commit, "license": BOLTONS.license,
            "path": path, "function": function, "line_span": [333, 349],
            "file_sha256": "a9453a1eafa8037929ff12fa3496faebe55114c5625186668d238593b8e51389",
        },
        "module": {"text": text, "sha256": EXCERPT_SHA256},
        "public": {"example_count": len(examples), "examples_sha256": catalog.examples_sha256(examples)},
        "hidden": {
            "reference": {
                "kind": "reviewed_expression", "function": "reference",
                "source": oracle, "sha256": catalog.sha256_text(oracle),
            },
            "cases": [
                {"args": "('x',)", "want": "'x'"},
                {"args": "('xy',)", "want": "'xy'"},
                {"args": "('xyz',)", "want": "'x1z'"},
                {"args": "('abcdefghijkl',)", "want": "'a10l'"},
            ],
            "input_policy": "reviewed-boundaries-v1",
        },
        "structure": {"group_id": group, "ast_digest": digest},
        "split": lineage.bucket_split(lineage.anchor_for(group, program_id), policy),
    }, notice


def inputs() -> dict:
    denied = exclusions()
    parent = catalog.load_catalog(V1)
    if parent.split_policy is None:
        raise ValueError("frozen v1 split policy is missing")
    extra, notice = second_source(parent.split_policy)
    return {
        "denied": sorted(denied.program_ids), "denylist_sha256": denied.sha256,
        "extra": extra, "notice": notice, "parent": parent.meta,
    }


if __name__ == "__main__":
    print(json.dumps(inputs()))

if __package__:
    _expose_package_sibling(__name__)
