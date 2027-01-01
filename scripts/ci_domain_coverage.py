"""Run domain tests with branch coverage for the shared Factory implementation."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from coverage import CoverageData

if __package__:
    from .assemble_domains import ROOT, assemble, git
else:
    from assemble_domains import ROOT, assemble, git


def factory_arcs(checkout: Path, data: CoverageData) -> dict:
    """Map measured branches back to tracked files in the combined report."""
    tracked = set(git(ROOT, "ls-files", "-z", "--", "*.py").decode().split("\0"))
    arcs = {}
    for measured in data.measured_files():
        relative = Path(measured).relative_to(checkout)
        if relative.as_posix() in tracked:
            arcs[str(ROOT / relative)] = data.arcs(measured) or []
    if not any(arcs.values()):
        raise ValueError("domain tests measured no tracked Factory branches")
    return arcs


def main(checkout: Path) -> None:
    tests = assemble(checkout, None, None)
    subprocess.run(
        [sys.executable, "-m", "coverage", "run", "-m", "unittest", "-q", "-b", *tests],
        cwd=checkout,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join((".", "tests"))),
        check=True,
    )
    data = CoverageData(basename=str(checkout / ".coverage"))
    data.read()
    shard = CoverageData(basename=str(ROOT / ".coverage.domains"))
    shard.add_arcs(factory_arcs(checkout, data))
    shard.write()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
