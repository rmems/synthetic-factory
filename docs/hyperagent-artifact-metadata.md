# Direct Hyperagent artifact metadata

[Issue #186 / RM-909](https://github.com/rmems/synthetic-factory/issues/186) uses
`hyperagent` as the channel for the direct handoff. The
[DeepSeek roster](../config/model-channel/hyperagent-deepseek-roster.json)
records the four exact picker labels observed on December 17, 2026. Record one
label per batch and the label reported on each record. Keep model batches
separate. OpenRouter's pinned 1017 route remains a separate fallback and
comparison channel.

Preserve the original task pack, returned artifact, and manifest. Record their
SHA-256 digests, the generation timestamp (`YYYY-MM-DDTHH:MM:SS`) with
optional fractional seconds and either `Z` or a signed `HH:MM` offset. Record
the thread or run ID when available. Record independent references for model revision and serving
route separately from references for generation, distillation, and
redistribution rights. A picker label does not establish a revision or provider.
Omit references that are unavailable.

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
  "project_training_policy": "blocked",
  "export_policy": "blocked"
}
```

From the repository root, run
`python -m pipelines.hyperagent_metadata metadata.json`.
The check reads the metadata and local roster only. It checks digest syntax and
label consistency. Artifact-byte binding, rights review, and candidate import
are separate steps.

The provider replies cited in the roster discuss the V4.1 Flash use case and
do not specify a transport. The historical transport restriction in the
repository is a policy field. The other three DeepSeek labels have no mapped
approval in this roster. Launch requires owner-reviewed model and serving-route
evidence, use-specific rights for the exact model and repository, and a separately
authorized bounded pilot through the normal factory gates. Hold flagged
artifacts. The metadata roster grants no training or export rights.
