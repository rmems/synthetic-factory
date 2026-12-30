# Direct Hyperagent artifact metadata

[Issue #186 / RM-909](https://github.com/rmems/synthetic-factory/issues/186) uses
`hyperagent` as the channel for the direct handoff. The
[Hyperagent roster](../config/model-channel/hyperagent-deepseek-roster.json)
records the eight exact picker labels observed on December 17, 2026.

| Picker label | Rights mapping status |
| --- | --- |
| DeepSeek V4.1 Flash 1214 | Unmapped |
| DeepSeek V4.1 Flash | Scope review required |
| DeepSeek V4 Pro | Unmapped |
| DeepSeek V4 Flash | Unmapped |
| Kimi K3.1 Pro | Unmapped |
| Kimi K3 | Unmapped |
| Kimi K2.6 | Unmapped |
| Mistral Large 4 | Unmapped |

Record one label per batch and the label reported on each record. Keep model
batches separate. OpenRouter's pinned 1017 route remains a separate fallback and
comparison channel.

Preserve the original task pack, returned artifact, and manifest. Record their
SHA-256 digests, the generation timestamp (`YYYY-MM-DDTHH:MM:SS`) with
optional fractional seconds and either `Z` or a signed `HH:MM` offset. Record
the thread or run ID when available. A picker label does not establish a
revision or provider.

The optional `evidence` object accepts five keys. Use `model_revision` and
`serving_route` for independent model and route evidence. Use `generation_rights`,
`distillation_rights`, and `redistribution_rights` for the corresponding rights
evidence. Each value is the lowercase, 64-character SHA-256 digest of the
evidence file. Omit entries when the corresponding evidence is unavailable.

## Metadata example

This invented example represents the metadata shape for an educational
artifact. The digests are placeholders.

```json
{
  "schema": "hyperagent-artifact-metadata-v1",
  "channel": "hyperagent",
  "model_identity": "DeepSeek V4.1 Flash 1214",
  "record_model_identities": ["DeepSeek V4.1 Flash 1214"],
  "thread_id": "example-fractions-thread",
  "generated_at": "2026-12-17T12:00:00Z",
  "task_pack_sha256": "1111111111111111111111111111111111111111111111111111111111111111",
  "artifact_sha256": "2222222222222222222222222222222222222222222222222222222222222222",
  "manifest_sha256": "3333333333333333333333333333333333333333333333333333333333333333",
  "evidence": {
    "serving_route": "4444444444444444444444444444444444444444444444444444444444444444"
  },
  "project_training_policy": "blocked",
  "export_policy": "blocked"
}
```

From the repository root, run
`python -m scripts.hyperagent_metadata metadata.json`.
Without extra arguments, the command checks digest syntax and label consistency.

For the invented fractions worksheet, use the computed digests in
`metadata.json` in place of the placeholders above. Pass the local files in
task-pack, artifact, and manifest order.

```console
python -m scripts.hyperagent_metadata metadata.json --receipt task.json worksheet.txt manifest.json
```

Keep inputs under the working, home, or temporary directory. The command
limits each input, including the metadata, to 8 MiB. A
missing file or digest mismatch produces an error. Plain-text worksheets must
use UTF-8 and contain no NUL characters. The digest covers the original bytes.

## Structured receipts

Use a single JSON object for the manifest. For the artifact, use UTF-8 JSON
with a single record, an array of records, or an object with a `records`
array. For `.jsonl` or `.ndjson` artifacts, supply one object per line. Each
record must declare `model` or `model_identity` with the exact batch label.
The row count must match the length of `record_model_identities` and any
manifest `count` or `record_count`. These checks also apply within the manifest's
optional `records_artifact` object. Its `sha256`, when supplied, must match the
verified artifact digest. For example, a one-row fractions artifact for the
metadata above could contain this object.

```json
{"model": "DeepSeek V4.1 Flash 1214", "question": "Add 1/4 and 2/4.", "answer": "3/4"}
```

The checker parses the same bytes it hashes. It checks JSON objects and arrays
even under a different filename extension. Duplicate keys and conflicting
model, channel, or policy declarations in the task pack, artifact, or manifest
cause an error, including conflicts in nested objects. Each `thread_id` and
`run_id` must agree wherever supplied, even when absent from the metadata.
Keep serving-provider
evidence separate from these files. Direct receipts use `channel: hyperagent`
and reject `generation_surface` claims. Route `hyperagent-web-record-v1` and
`hyperagent-web-manifest-v1` through [legacy web ingestion](hyperagent-web-ingestion.md)
to check their canonical task hash. Direct receipts reject both schemas.

A successful receipt reports `review_only` status, unresolved rights, and zero
eligible, admitted, or exported artifacts. It checks consistency of reported
identities. Independent evidence must establish the actual serving route and
checkpoint.

The October reply cited in the roster concerns software-engineering agent
trajectories for small open-model fine-tuning and possible publication. The
December issue comment records a November reply about agent-built datasets and
the owner's separate report of DeepSeek distillation approval. The educational
example above illustrates the format only. The historical transport restriction in the
repository is a policy field. Training and export remain blocked for every
roster entry. Launch requires owner-reviewed model and serving-route
evidence, use-specific rights for the exact model and repository, and a separately
authorized bounded pilot through the normal factory gates. Hold flagged
artifacts. The metadata roster grants no training or export rights.
