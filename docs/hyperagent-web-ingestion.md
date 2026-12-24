# Hyperagent website artifact ingestion

This page describes the legacy artifact format shipped in #561. See the
[direct Hyperagent metadata contract](hyperagent-artifact-metadata.md) for the
current DeepSeek roster and owner decision.

This workflow uses the Hyperagent website as the generation surface and treats
Synthetic Factory as the independent ingest, validation, curation, and export
boundary. It is separate from `hyperagent_mcp_thread`: web artifacts carry
`generation_surface: hyperagent_web` and cannot reuse the MCP lane's exact
`deepseek/deepseek-v4.1-flash-1017` identity.

The legacy importer accepts only `DeepSeek V4.1 Flash`; it does not expose
the 1017 checkpoint revision. Web-ingested records therefore remain
`research_only` / training-blocked unless separately captured evidence resolves
the actual revision and serving provider. Unknown provenance is never replaced
with inferred provenance.

## Generate in Hyperagent

1. Prepare the original task JSON locally.
2. Compute its canonical task hash:

   ```bash
   python3 - <<'PY'
   import json, sys
   sys.path.insert(0, 'pipelines')
   from model_channel.generate import task_sha256
   print(task_sha256(json.load(open('task.json'))))
   PY
   ```

3. In the Hyperagent website, run the task with the displayed model exactly
   `DeepSeek V4.1 Flash`. Do not accept an automatic fallback or mixed-model
   trajectory.
4. Ask Hyperagent to produce two downloadable artifacts and download them
   unchanged:
   - `episodes.jsonl`: strict LF-terminated JSONL. Each line is a
     `hyperagent-web-record-v1` object with `thread_id`, `generated_at`,
     `model_identity`, `prompt_task_sha256`, and the episode object in `record`.
   - `manifest.json`: a `hyperagent-web-manifest-v1` object with the same
     thread, task hash, model display identity, generation timestamp, and a
     `records_artifact` object naming the JSONL file, its lowercase SHA-256,
     and its record count.

Manifest shape:

```json
{
  "schema": "hyperagent-web-manifest-v1",
  "thread_id": "thread-...",
  "generated_at": "2026-12-05T02:00:00Z",
  "model_identity": "DeepSeek V4.1 Flash",
  "prompt_task_sha256": "<64 lowercase hex chars>",
  "records_artifact": {
    "filename": "episodes.jsonl",
    "sha256": "<64 lowercase hex chars>",
    "record_count": 1
  }
}
```

Each JSONL line has this envelope shape; `record` is the episode object itself:

```json
{
  "schema": "hyperagent-web-record-v1",
  "thread_id": "thread-...",
  "generated_at": "2026-12-05T02:00:01Z",
  "model_identity": "DeepSeek V4.1 Flash",
  "prompt_task_sha256": "<64 lowercase hex chars>",
  "record": {}
}
```

Do not ask Hyperagent to invent token usage, cost, a serving provider, or a
checkpoint revision. Omit those fields when the website does not expose them.
The current ingestion path does not convert self-reported usage into measured
usage.

## Ingest locally

```bash
python3 -m pipelines.model_channel.cli ingest-hyperagent-web \
  --task task.json \
  --records-jsonl downloads/episodes.jsonl \
  --manifest downloads/manifest.json \
  --hyperagent-evidence config/model-channel/evidence/hyperagent-deepseek-approval.json \
  --out candidate-runs/hyperagent-web-r001 \
  --json
```

The output directory must be new and outside `outputs/raw/`. The command writes
`candidates.jsonl` plus `RUN.json`; records remain candidate-only and carry the
task hash, thread identity, artifact and manifest SHA-256 values, generation
timestamp, reported model identity, unresolved revision status, and the web
approval-scope reason.

## Independent provider/revision evidence

If independent evidence exists outside the generated artifact, pass it with
`--provider-evidence`. It must be a `hyperagent-web-provider-evidence-v1` JSON
object with `provider`, `source`, `captured_at`, `model_identity`, optional
`model_revision`, and a binding to the exact capture through either
`records_artifact_sha256` or `thread_id`. At least one binding field is
required; when present, it must match the artifact or thread being ingested. A
revision is accepted only when it matches the pinned 1017 checkpoint revision;
a mismatch fails closed. Absent evidence remains unresolved rather than being
filled in. When evidence is accepted, the candidate metadata retains its
SHA-256, source, and capture timestamp so the `independently_evidenced` /
`independently_verified` claims remain auditable.

## Rights scope

`config/model-channel/evidence/hyperagent-web-scope-review.json` records the
historical repository review. The repository approval artifact encodes
`hyperagent_mcp_thread` and does not establish website-generation,
redistribution, or distillation scope in that importer. The provider replies did not specify a transport.
Legacy web records use the separate
`hyperagent-web-deepseek-v4.1-flash-factory` registry identity with the
fail-closed unknown-provenance rights profile. The existing project exclusion
of OpenAI-, Anthropic-, xAI-, and Meta-generated training content is unchanged;
any fallback or mixed-model line mentioning those or any other model causes
the artifact to fail closed.
