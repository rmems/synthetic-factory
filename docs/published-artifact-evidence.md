# Published artifact evidence

Read-only check on **2026-12-22 UTC**, against factory base
`db679c2785958aefe85ecf2042da043cf78a9253`. This is the evidence behind the
[README inventory](../README.md#what-this-has-produced), not a new release or
training authorization. Hub listings and pinned payloads were read, JSONL rows
counted, and the hashes below computed from downloaded bytes. No candidate code,
generator, model, or oracle was executed. Stored replay claims were inspected,
not independently reproduced. Parquet viewer projections were listed but not
independently decoded or checked against JSONL.

## Published bytes

Each link selects the inspected immutable Hub revision. Counts refer to JSONL
rows, including unsuccessful/rejected rows where present; a `train` filename is
not a training permission.

| Dataset (`rmems/`) and pinned tree | Rows | Payload SHA-256 |
| --- | ---: | --- |
| [python-function-repair-20261006](https://huggingface.co/datasets/rmems/python-function-repair-20261006/tree/6332b5539127f0f89476b8c91306b63b92fb9fb9) (`6332b5539127f0f89476b8c91306b63b92fb9fb9`) | 132 | `743327ef7a490561bbb59f893a8da0a4122e8ee3fda686e331c9867c11b69cdd` |
| [execution-verified-repair-trajectories](https://huggingface.co/datasets/rmems/execution-verified-repair-trajectories/tree/6fbad1985168ec17a0e3ed40c9a2f3a0088bfaa3) (`6fbad1985168ec17a0e3ed40c9a2f3a0088bfaa3`) | 207 / 20 / 16 | `see split hashes below` |
| [oracle-grounded-neuromorphic-20261006](https://huggingface.co/datasets/rmems/oracle-grounded-neuromorphic-20261006/tree/74069264295a6a573b2a9e4a8bd1679a8b00f85e) (`74069264295a6a573b2a9e4a8bd1679a8b00f85e`) | 150 | `six hashes in provenance.json` |
| [mcp-tool-use-episodes](https://huggingface.co/datasets/rmems/mcp-tool-use-episodes/tree/b67cbbc7ec697240afedf535aa4ed81a3dd78e1f) (`b67cbbc7ec697240afedf535aa4ed81a3dd78e1f`) | 17 | `05f57796b47c793f53c23a49c38893c021a4683352077713a86f1f69767611c5` |
| [browser-tool-use-episodes](https://huggingface.co/datasets/rmems/browser-tool-use-episodes/tree/10fd7ac57ede998154e3a4a99666a58b5c594fab) (`10fd7ac57ede998154e3a4a99666a58b5c594fab`) | 25 | `b1bc1cd5bc1745ca0078d0020da268614916b106bb73f7dd7f69db173abc9100` |
| [workspace-tool-use-episodes](https://huggingface.co/datasets/rmems/workspace-tool-use-episodes/tree/2a28babb98da733a6ae4301c4093f7bbd5fdabd1) (`2a28babb98da733a6ae4301c4093f7bbd5fdabd1`) | 14 | `a2238136cb7b23be6f64b494516771bdbc1a3cd7eb4fb7f810705b4c81acda8a` |
| [delegation-planning-trajectories](https://huggingface.co/datasets/rmems/delegation-planning-trajectories/tree/9cca2794ad70df336492ba0a2dfd73fa300cbf4b) (`9cca2794ad70df336492ba0a2dfd73fa300cbf4b`) | 7 | `cc862cfa0e49c232270bd649920bdede9d51c2e9fbaa8ec2ae9a8e2cad822238` |
| [agent-trajectory-preference-pairs](https://huggingface.co/datasets/rmems/agent-trajectory-preference-pairs/tree/11c32db2a205c8ca2b53d09d6734730a40413cc0) (`11c32db2a205c8ca2b53d09d6734730a40413cc0`) | 46 | `187f2addceaff6eae7f4d635b8615f344983310602f95e36a8f37706f199f8a4` |

Execution-repair split SHA-256 values (`data/<split>.jsonl`):

- `train`: `ee617ef4500c44f924a50eff58f0cb80f5f65edf913a965d2cc485f0397e3965`
- `validation`: `2cb0b7b02203c034d1fc30c5dd5a0f66327ce60b551013f2ce8d731c308a2bc2`
- `heldout`: `5c508bbe6fac0af012830fc9d0529eb37172f7d40ff64729de2adb8c50b9bc68`

The tool-world hashes above cover each repository's `data/train.jsonl`.

## Python repair: source, permission, replay

The pinned [provenance](https://huggingface.co/datasets/rmems/python-function-repair-20261006/blob/6332b5539127f0f89476b8c91306b63b92fb9fb9/provenance.json)
names TheAlgorithms/Python at `2067ce6dfb3b0426a88c7a40531e355a5c703cff`.
Its catalog pins match the factory base's Git blobs (not Windows checkout line
endings):

- `catalogs/python-repair-v1/CATALOG.json`: `2402fe1d85a9a4a978ef4cc5e4491859cdf302b9c4b33415a66a4c00a5311f98`
- `catalogs/python-repair-v1/programs.jsonl`: `fbd012638c92cbad072553405c545e5f8dc26bc677100a11e693d61b7bf9d904`
- `catalogs/python-repair-v1/LICENSE.upstream`: `4395a1dc4bda1d6054c45b4d1230c709c7398e6d66f1d0aff4b22d95973bea56`

The last file exactly matches the pinned upstream MIT notice, fetched from
[LICENSE.md at the pinned commit](https://github.com/TheAlgorithms/Python/blob/2067ce6dfb3b0426a88c7a40531e355a5c703cff/LICENSE.md).
These source receipts do not establish record quality or training readiness.

The raw payload's 132 lines and SHA-256 match `provenance.json` and
[evidence/RUN.json](https://huggingface.co/datasets/rmems/python-function-repair-20261006/blob/6332b5539127f0f89476b8c91306b63b92fb9fb9/evidence/RUN.json).
The run reports 150 draws, 18 duplicate-mutant skips, and 4 catalog programs
excluded from the draw pool for having no mutation sites. It records 110
accepted / 22 rejected outcomes and 115 validated / 17 provisional oracle statuses.

[evidence/REPLAY.json](https://huggingface.co/datasets/rmems/python-function-repair-20261006/blob/6332b5539127f0f89476b8c91306b63b92fb9fb9/evidence/REPLAY.json)
contains 97 `replayed` entries with `REPLAY_PASSED` and 35 `not_replayed`
entries, agreeing with its summary: 97 passed, 0 failed, 35 not replayed out of
132. The excluded rows are 22 rejected and 13 accepted/provisional records.
`status: passed` describes the replayed subset only.
The [release status](https://huggingface.co/datasets/rmems/python-function-repair-20261006/blob/6332b5539127f0f89476b8c91306b63b92fb9fb9/release-status.json)
says `training_candidate` / `allowed`, but also `raw_uncurated_public` and
`training_ready: false`. Its `rights_record` is null. The historical generator
is 2.0.0; the current registry names 2.1.0. Historical receipts are not current
admission, fresh replay, or a completed-round training export.

The separate execution-repair dataset contains 243 rows. Every inspected row
has `inverse-mutation` / `programmatic`, an empty `intervention.trajectory`,
`provenance.lineage.gate: code_repair REPLAY_PASSED`, and null
`provenance.lineage.project_training_policy`. Its source revision is
[5e3b0488dd5671eceb47e3af9651e61d5a76373d](https://github.com/rmems/synthetic-factory/commit/5e3b0488dd5671eceb47e3af9651e61d5a76373d).
The pinned Hub tree has only its card, attributes, and three payload splits:
no standalone replay report, rights sidecar, or release-status document. Thus
we can report stored row evidence and programmatic repair provenance, not an
independently reproduced replay or current training clearance.

## Reference simulation

All six raw files match the counts and full SHA-256 values in the pinned
[oracle provenance](https://huggingface.co/datasets/rmems/oracle-grounded-neuromorphic-20261006/blob/74069264295a6a573b2a9e4a8bd1679a8b00f85e/provenance.json):
30 each for encoder, neuron, delay, and credit-assignment families, plus 26
accepted and 4 rejected temporal-memory rows. All 150 rows name
`oracle.implementation: reference`, `runtime_bound: false`, source commit
`2ed17793d79aaec7ff244b0ad951d2df23c02aad`, and module digest
`sha256:8a9a6ca7f12b8593c90e3b8cddff6462194c660fff3ffe4442553bb4d8b9dcf7`.
That commit exists in Git history; this pass did not rederive the historical
module digest or rerun measurements. The published provenance reports validation,
not a separate execution-replay report. No named runtime or hardware is attested.
The pinned [release status](https://huggingface.co/datasets/rmems/oracle-grounded-neuromorphic-20261006/blob/74069264295a6a573b2a9e4a8bd1679a8b00f85e/release-status.json)
keeps this raw snapshot `training_ready: false`, even though its procedural
route is `training_candidate` / `allowed`.

## Tool-world publications

All 109 rows across the five tool-world datasets record
`provenance.lineage.gate: tool_world replay agreement`. The cards identify
scripted policies; the payload actor fields identify `tool-world-scripted-policy`.
MCP, delegation, and preference lineage names source commit `5e3b0488dd5671eceb47e3af9651e61d5a76373d`;
browser and workspace name `c39669bc27ddec33c044a25209b62f057aebf542`.
Both pinned source catalogs declare the four pack digests seen in lineage;
recomputing the sorted pack-id/digest catalog hash gives
`b7c793de2f6837cae392d5284766d89c898a694ce0998f4c19f2c7982319b54c`.
This checks catalog receipts, not fresh pack execution.

The browser payload has 15 completed / 10 unsuccessful episodes; workspace has
8 / 6. Replay agreement is therefore distinct from task success. Preferences
contain scripted contrasts and reused chosen trajectories, not organic model
failures. Their first row's command names workspace while its lane names browser;
command prose alone is not a reliable reconstruction receipt. None of these
pinned repositories publishes a standalone replay report or rights sidecar.
The [current registry](../config/FACTORY-REGISTRY.json) has no tool-world row;
[the design](tool-world-families-design.md) describes remaining admission gates.
Card intended-use prose does not replace those gates.

## RM-760 downstream receipt

Agoge-Forger's [split manifest](https://github.com/rmems/agoge-forger/blob/67c6df59e6946c7408ec9e20ca9fec6e14248c9c/reports/granite-4.1-first-sft/rm760-code-repair-v1-rm760-20260914/pinned-split/split_manifest.json)
at `67c6df59e6946c7408ec9e20ca9fec6e14248c9c` names factory revision
`dcc8cc0b7757064d78d0fa445f1d787f8ab99cfc`, export
`outputs/code-repair/rm760-20260914-export/agoge/code_repair_v1.jsonl`,
155 source rows, and source SHA-256
`80e42faf3e0033e765861aa33470866ace935a06fdb892828dc0e818710a8abb`.
The committed split bytes match its hashes and counts: train 129, validation 10,
held-out 16. Held-out SHA-256 is
`b5acdc7b4ebefce84ad3895aadcbf7ea4b3fe6e307fe80011e256d300ca18cb8`.
The original machine-local export was not available for a separate hash check.

The pinned [report](https://github.com/rmems/agoge-forger/blob/67c6df59e6946c7408ec9e20ca9fec6e14248c9c/reports/granite-4.1-first-sft/rm760-code-repair-v1-rm760-20260914/report.md)
and its `comparison.exact-match-v2.json` / `comparison.doctest-v1.json`
record base/SFT 10/16 versus 10/16 after fence normalization and 11/16 versus
10/16 on doctests. These are post hoc diagnostics of the formatting confound,
not a replacement for the pre-registered raw exact-match result. No model,
training, rescoring, or adapter validation was performed in this docs pass.

## Unverified and deferred

- `rmems/agent-honest-stop-episodes`: public metadata request returned HTTP 401;
  the connector also reported it unavailable. Neither a README-only shell nor
  absence/deletion can be concluded from that response.
- `curate-v1`: issues [517](https://github.com/rmems/synthetic-factory/issues/517)
  and [518](https://github.com/rmems/synthetic-factory/issues/518) remain open;
  `docs/environments/curate-v1.md` is absent at the factory base. No produced
  corpus or completed environment is claimed here.
- Historical Fable/Grok rights-policy text is preserved in the README. This
  bounded pass did not re-audit every historical dataset or repair Hub cards.
  The repair/oracle cards' references to a hosted-only rights schema are
  historical text: the current repository also implements procedural schema 0.2.0.

## Local documentation check

From the repository root, without network or generator execution:

```bash
python3 -m unittest tests.test_docs_links -v
```

This checks relative file links, heading anchors, and citation definitions in
README and docs. It does not validate external availability, dataset execution,
training rights, or the full runtime suite.
