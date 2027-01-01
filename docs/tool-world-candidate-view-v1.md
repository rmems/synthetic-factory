# Tool-world candidate views v1

`tool-world-candidate-view/1` is an offline curation projection for #559
(RM-2603). It reads already recorded fictional runs. It preserves failed,
measurement and successful episodes, including plaintext error observations.
The original `RUN.json` and `candidates.jsonl` remain the evidence of record.
Every output is **unadmitted**, including a source whose curation decision is
`accept`.

## Reproduce the fixture

Use Linux and Python 3.15 from the repository root. The commit below pins
the checked-in fixture introduced in #421. Each command needs a new
destination outside `outputs/raw/`.

```bash
tmp=$(mktemp -d)
pin=fdf392206e7425736c80d265504e3ef2c9e4c050
run=tests/fixtures/tool-world-run
just write-tw-export "$run" "$tmp/first" "$pin"
python3 pipelines/tool_world_cli.py export "$run" --out "$tmp/second" --source-commit "$pin" --json
cmp "$tmp/first/episodes.jsonl" "$tmp/second/episodes.jsonl"
cmp "$tmp/first/EXPORT.json" "$tmp/second/EXPORT.json"
```

Export uses the default pinned catalog in the current checkout.
For multiple cleared runs from the **same source revision**, append their
directories after the pin in the recipe or after the first run in the CLI.
The operator supplies the source revision. The exporter checks its syntax
(40 lowercase hex digits, nonzero) but cannot authenticate a Git checkout
from these manifests. The original `oracle.repo_commit` stores the pack
SHA-256. It never supplies the source commit.

## What the files mean

* `episodes.jsonl` contains one object per unique episode. The original
  `training_view` fields stay intact, including the representative's ID,
  metadata and ordered steps. Additional fields are `family` (`tool-world`),
  `license` (pack SPDX declaration), `candidate_only: true`, `admitted: false`
  and `provenance`. The license records a declaration only.
* `provenance.sources` retains every contributing record ID, source commit,
  run ID, run and episode seeds, variant, curation decision, license, pack and
  task IDs, and hashes of the input JSONL, catalog, policy, pack, task spec,
  declared tools and actions. The recorded replay digest binds the ordered
  calls, observation digests and fault IDs. Look up the input by
  `candidates_sha256` and `record_id` to recover the candidate record. The tool schema digest comes from
  the exporter checkout’s declarations, since the producer did not record it.
* `EXPORT.json` records `format`, `source_commit`, `input_records`, `episodes`,
  `duplicates` and `episodes_sha256` for the complete JSONL. Its flags are
  `candidate_only: true`, `admitted: false` and `self_certified_training_ready: false`.
  It appears atomically after both files have been written and closed.
  Discard incomplete output if
  the command fails. A retry requires another fresh destination. Use a destination whose parent
  directories stay in place during the export. The writer requires Linux directory
  descriptors, `/proc/self/fd` and atomic `renameat2(RENAME_NOREPLACE)` support.
  Sibling exports can share newly created parents. Each export reserves its
  own fresh directory and checks atomic rename support inside it before
  writing either payload. The parent needs to allow directory creation.
  Unsupported renames return `DESTINATION_UNAVAILABLE`. After a failure the
  exporter leaves the reservation in place and reports its path. The name
  may now refer to a different directory. Verify ownership before any manual
  cleanup. If probe cleanup also fails, the original refusal is reported first.

The line format uses sorted keys, ASCII escapes, comma-space and colon-space
separators, exact decimal tokens and one LF, including the final line.
Content identity is the exact line for `goal`, `steps`, `outcome` and
`reward` alone. Rows sort by that line. Its SHA-256 is `content_sha256`.
Sources sort by their own exact lines. The first supplies the representative.
Changing a run path or reversing inputs has no effect. Conflicting licenses
and repeated identical input files are refused.

The exporter validates strict run bytes, inventory and draw, the pinned
catalog and scripted policy, episode shape, decisions, tool calls and
observation hashes. It checks the opening call and intent against the variant
plan before any captures. Later decision bases receive syntax checks only.
The exporter also checks the projected verdict against predicate results
and verifies the recorded fault schedule and recovery markers. Fault kind
comes from the entry selected for each call, even when IDs repeat.

For each explicit navigation the exporter checks the normalized error or
the resolved URL and pinned page title, including retries. While reference
numbers are known it checks the entire navigation snapshot, plus subsequent
snapshot and find replies until a possible page change. Click, submit and
back can allocate unknown references. The exporter counts valid
MCP requests and worker spawns to check reply framing, fixed errors and
spawn acknowledgments. A schema change requires a notice followed by the
method reply, including any argument error under the new declaration.
Timeout reports must match the suite, case and failure counts. Reads of
unchanged pack files must match the declared content, including any bounded
prefix. After a possible edit to that path or worker spawn, truncated reads
are checked for path, count, prefix length and marker or the missing-file
error. Static checks cannot verify arbitrary page changes or worker effects.

The exporter instantiates the pinned declarations without
stepping the environment. It refuses observations truncated by the
output-length bound, where the recorded event has `truncated: true` and
the full text needed for the digest is unavailable; bounded
`truncated_output` reads remain structurally checked as described above. The
exporter checks the syntax of
`final_state_digest` and checks predicates derivable from the trace and MCP
receipts. Verify mutable state and other predicates separately with
`python pipelines/tool_world_cli.py replay tests/fixtures/tool-world-run --json`
(substitute the actual run directory). Static consistency cannot establish independent
replay or detect coordinated rewrites of a candidate and all its evidence.

## Verification and remaining work

The fixture at seed `20261009` has 42 distinct episodes (12 accept, 30 measure).
The expected JSONL SHA-256 is
`4f88c0e492ff7171170a385a37605abb49b43350729a5454c731ca24e1c87967`.
The deduplication test relabels an existing toy trace with another seed
identity to check ordering and retention of both sources.

**Published MCP pilot byte comparison is untested.** No cleared, pinned
`mcp-tool-use-episodes` pilot bytes accompany this fixture. The candidate
flags and grouped lineage are explicit v1 additions. Preserve error text
verbatim and compare each shared episode against separately pinned pilot
bytes before claiming parity. #559's historical observation differences
remain unverified here.

This is separate from raw snapshot publication in `export_hf.py`.
[Design §14](tool-world-families-design.md#14-sequencing) still requires
registry and sealed policy work. #562 coordinates lineage, #565 owns
independent admission, and #566 covers execution and import. This projection
provides no rights decision, split approval, training permission or release.
