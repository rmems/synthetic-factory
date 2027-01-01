# Run the domain packages

The Synth repositories own the Python implementations and family tests below.
Factory owns shared runtime code, catalogs, policy, admission and integration
tests. A core checkout runs without fetching the domains. To import an
external package or use its CLI, assemble a working copy first.

## Offline from local clones

Run these commands from a committed Factory checkout on Linux or WSL with Git
and Python 3.15. The parent passed to `--repos` contains the named Synth
clones with the commits in [the source lock](../config/domain-sources.json).
Use a new output directory each time.

```sh
python3.15 scripts/assemble_domains.py --repos .. --out ../factory-replay --test
cd ../factory-replay
python3.15 -c 'from pipelines.brw import generate_window; print(len(generate_window(count=1)))'
```

The example prints `1`. To install a single domain, add `--only synth-computer-use`
to the first command. Without local Git objects, explicitly select GitHub
instead of a local parent.

```sh
python3.15 scripts/assemble_domains.py --fetch --out ../factory-all --test
```

The command reads the lock from Factory HEAD. It checks out that commit into
a separate directory and adds the verified Python files at their original
paths. It reads Git objects, so branch names and uncommitted source edits
do not affect the result. Files added in the disposable checkout are untracked.
Make changes under `factory/pipelines` and `factory/tests` in the owning repo.
For development, explicitly use your edited sources in place of a commit.

```sh
python3.15 scripts/assemble_domains.py --working-tree ../synth-context --only synth-context --out ../context-dev --test
```

This mode requires the same set of modules and tests and reports a local
digest. It runs the selected working tree's Python code. Use it only with
trusted edits. CI always checks the pinned sources.

## Ownership and evidence

The initial extraction preserves 331 source files and 142 test and support
files from [Factory 94f7a20a](https://github.com/rmems/synthetic-factory/tree/94f7a20a1a437fe615a89a53b3aed39b3e8902cc).
Each group ran separately with the other extracted packages absent.

| Receiving PR | Packages | Tests run separately |
| --- | --- | ---: |
| [synth-agent-safety #5](https://github.com/rmems/synth-agent-safety/pull/5) | `azr`, `lrd`, `saf`, `ssr` | 161 |
| [synth-computer-use #4](https://github.com/rmems/synth-computer-use/pull/4) | `brw` | 48 |
| [synth-context #6](https://github.com/rmems/synth-context/pull/6) | `amc` | 10 |
| [synth-data-engineering #6](https://github.com/rmems/synth-data-engineering/pull/6) | `cei`, `csv_mill`, `db`, `dbm`, `dpr`, `gql`, `ntp`, `search`, `sir` | 498 |
| [synth-eval-quality #5](https://github.com/rmems/synth-eval-quality/pull/5) | `evh`, `ffpc`, `lef` | 138 |
| [synth-evidence #10](https://github.com/rmems/synth-evidence/pull/10) | `rag` | 52 |
| [synth-multiagent #6](https://github.com/rmems/synth-multiagent/pull/6) | `mac`, `maos` | 43 |
| [synth-ops #5](https://github.com/rmems/synth-ops/pull/5) | `cer`, `cst`, `dbc`, `dlk`, `ewr`, `gor`, `iac`, `irc`, `kcl`, `obs`, `pay`, `pkg`, `qbp`, `rlb`, `wsr` | 517 |
| [synth-planning #9](https://github.com/rmems/synth-planning/pull/9) | `srl` | 16 |
| [synth-repair #5](https://github.com/rmems/synth-repair/pull/5) | `acm`, `code_leftover3`, `crp`, `ffd`, `flk`, `lhc`, `lhc_w4cl`, `lll`, `mdb`, `pbc` | 384 |
| [synth-tool-use #6](https://github.com/rmems/synth-tool-use/pull/6) | `msd`, `tup` | 105 |

The combined run includes the cross-domain tests in [integration/tests](../integration/tests)
and [one pinned result per domain](../integration/tests/test_domain_parity.py).
The latter compares eight offline generator examples and three catalog reads.
The fingerprints use sorted compact JSON encoded as UTF-8. The baseline used
Python 3.15.2 on Linux. To reproduce it, run the parity test against a clean
checkout of the original Factory commit, with that checkout first on
`PYTHONPATH`.

```sh
original=94f7a20a1a437fe615a89a53b3aed39b3e8902cc
scratch=$(mktemp -d)
git clone -q --no-hardlinks --no-checkout . "$scratch/original"
git -C "$scratch/original" checkout -q --detach "$original"
cp integration/tests/test_domain_parity.py "$scratch/original/tests/"
(cd "$scratch/original" && python3.15 -m unittest discover -s tests -p test_domain_parity.py)
```

For the optional archive checks, fetch Factory's `origin/legacy-mill-lane`
before assembly. Three checks also read historical scripts as AST fixtures.
Use a private temporary directory. The commands below read the archived text
without running it.

```sh
export TMPDIR="$(mktemp -d)"
mkdir "$TMPDIR/code-mills" "$TMPDIR/crp-mills"
archive=813f93f1969c1c4421e5663492e9663739efa642
for name in code_review_preference_mill_leftover3.py crp-mill-leftover3.py; do
    git show "$archive:experiments/$name" > "$TMPDIR/code-mills/$name"
done
cp "$TMPDIR/code-mills/code_review_preference_mill_leftover3.py" "$TMPDIR/crp-mills/"
```

## Updating a pin

Land the receiving changes first. For a squash merge, use the resulting
commit on the receiving repo's main branch. Review the paths and update the
commit, module list, test list and source digest together. The digest covers
each sorted relative path under `factory/`, a NUL byte and the binary SHA-256
of that file. Only Python files in the two source directories participate.
To calculate the digest for a reviewed local commit, run this from Factory.

```sh
python3.15 - ../synth-context HEAD <<'PY'
from pathlib import Path
import sys
from scripts.assemble_domains import git, read_archive, source_digest

repo = Path(sys.argv[1])
commit = git(repo, "rev-parse", "--verify", sys.argv[2] + "^{commit}").decode().strip()
files = read_archive(git(repo, "archive", "--format=tar", commit + ":factory", "pipelines", "tests"))
print(commit, source_digest(files))
print(*sorted(files), sep="\n")
PY
```

Commit the reviewed lock on a feature branch, then repeat the combined
run. A failed checkout can leave a partial output directory. Always use a
fresh path for a retry. Keep the previous pins in history for replay.

## Boundaries

Factory still owns `actf` and `sbox` because the direct CLI and the
`leftover6` catalog use them. It also retains Tool World, Python repair
admission, the MoE and energy validators, and the sealed oracle code.
The payment package models retry behavior and belongs with operations.
No data moved. These checks establish source and example parity only.
Historical release reproduction, data rights and eligibility remain separate
reviews under [Factory #564](https://github.com/rmems/synthetic-factory/issues/564).
