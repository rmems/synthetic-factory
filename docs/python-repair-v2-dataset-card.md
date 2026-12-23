# Execution-verified repair trajectories · next release (draft)

The candidate seed catalog is `python-repair-v2`. It contains 163 training programs and 16 validation programs. The 19 frozen v1 held-out IDs are excluded. Validation programs retain their original assignment. These counts describe seed programs. No trajectories or release artifacts have been generated for this card.

| Pin | SHA-256 |
| --- | --- |
| Reviewed CATALOG.json | `2afc7c35ad0b5afe776d8eb5b3c712e5e3bc372c64f79391f6074dce28123ded` |
| Catalog payload | `6718bd6f50eeb515404436d707eccb92ab1655055ab64c65b1951051aa585c40` |
| Reviewed Factory eval denylist | `89337a1af94e81bc0a4fe8e7ac1dcbe35bef3e7e9bff0611a0bbf4202193b7cd` |
| Final programs.jsonl | `bb9675e6ad249fbe5e8877b6d19c41b1ccd9d744ee1c802e6f42c921ce5d8801` |

Every row carries the catalog payload hash and denylist hash in `lineage`. The payload hash covers the ordered UTF-8 JSON lines before adding lineage, with sorted object keys, compact separators and a final LF per row. The manifest also pins the exact distributed bytes after adding lineage. The reader checks the manifest itself against an independent Factory receipt before trusting its program or license digests. Changes to seeds, source identities or notices require review of the new manifest pin.

## Source evidence

- **TheAlgorithms/Python (MIT), 178 programs.** V2 copies the eligible v1 rows, including the original file, commit, license and split pins. Factory revision `63361e06e44f080814b8b965d8e736ef4c5af46a` supplies the frozen catalog and reviewed exclusion list. [Frozen catalog](https://github.com/rmems/synthetic-factory/tree/63361e06e44f080814b8b965d8e736ef4c5af46a/catalogs/python-repair-v1)
- **mahmoud/boltons (BSD-3-Clause), one training program.** The offline input contains the original file notice (lines 1–29), a blank line and the unmodified `a10n` function (lines 333–349). The pinned full file hashes to `a9453a1eafa8037929ff12fa3496faebe55114c5625186668d238593b8e51389`. Three upstream examples cover abbreviations and empty input. Four Factory boundary cases also replay against a separate reference expression. [Pinned source and copyright notice](https://github.com/mahmoud/boltons/blob/c23dbdadb6fecdf505eb4231559561913b84c13f/boltons/strutils.py#L333-L349)

Both notices ship in `LICENSE.upstream`. The earlier synth-repair priority-sort pilot demonstrated gate compatibility. Its fixture is outside this catalog. [Producer pilot](https://github.com/rmems/synth-repair/pull/1)

## Rebuild and verify

From the Factory root on Linux, use Cargo and the repository's Python runtime on PATH as `python3`. Supply a new directory with an existing parent. With locked Cargo dependencies cached, the build and replay work offline.

```sh
cargo run --locked --offline --manifest-path rust/repair-catalog/Cargo.toml -- /tmp/python-repair-v2
diff -r catalogs/python-repair-v2 /tmp/python-repair-v2
python3 -m unittest discover -s tests -p test_code_repair_catalog_v2.py
```

The builder loads `config/eval-exclusion/eval-denylist.json` through Factory's task gate and checks the reviewed digest before writing. A denylist update requires review and a new catalog build. Publication still requires the downstream release gates.
