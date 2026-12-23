use crate::{Inputs, Result};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const V1_PROGRAMS: &str = "fbd012638c92cbad072553405c545e5f8dc26bc677100a11e693d61b7bf9d904";

fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

fn eligible(row: &Value, inputs: &Inputs) -> Result<bool> {
    if row["program_id"] == inputs.extra["program_id"]
        || row["structure"]["ast_digest"] == inputs.extra["structure"]["ast_digest"]
    {
        return Err("second source duplicates a frozen program".into());
    }
    let id = row["program_id"].as_str().ok_or("missing program_id")?;
    let denied = inputs.denied.contains(id);
    if !denied && row["split"] == "held_out" {
        return Err(format!("held-out parent {id} missing from the denylist").into());
    }
    Ok(!denied)
}

fn selected(inputs: &Inputs, parent: &[u8]) -> Result<Vec<Value>> {
    if digest(parent) != V1_PROGRAMS {
        return Err("frozen v1 programs digest mismatch".into());
    }
    let mut rows = Vec::new();
    for line in std::str::from_utf8(parent)?.lines() {
        let row = serde_json::from_str(line)?;
        if eligible(&row, inputs)? {
            rows.push(row);
        }
    }
    require_training_seed(inputs)?;
    rows.push(inputs.extra.clone());
    Ok(rows)
}

fn require_training_seed(inputs: &Inputs) -> Result<()> {
    let extra_id = inputs.extra["program_id"]
        .as_str()
        .ok_or("missing second source id")?;
    if inputs.denied.contains(extra_id) || inputs.extra["split"] != "train" {
        return Err("second source is ineligible for training".into());
    }
    Ok(())
}

fn jsonl(rows: &[Value]) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    for row in rows {
        serde_json::to_writer(&mut bytes, row)?;
        bytes.push(b'\n');
    }
    Ok(bytes)
}

fn license_bundle(inputs: &Inputs, mut license: Vec<u8>) -> Result<(Vec<u8>, Value)> {
    if inputs.parent["upstream"]["license_sha256"] != digest(&license) {
        return Err("frozen v1 license changed".into());
    }
    let mut first = inputs.parent["upstream"].clone();
    first["license_bytes"] = json!(license.len());
    license.push(b'\n');
    license.extend_from_slice(inputs.notice.as_bytes());
    let second = &inputs.extra["upstream"];
    let sources = json!([first, {
        "repository": second["repository"], "commit": second["commit"], "license": second["license"],
        "license_sha256": digest(inputs.notice.as_bytes()), "license_bytes": inputs.notice.len()
    }]);
    Ok((license, sources))
}

pub struct Catalog {
    pub programs: Vec<u8>,
    pub license: Vec<u8>,
    pub manifest: Value,
}

pub fn assemble(inputs: &Inputs, parent: &[u8], notice: Vec<u8>) -> Result<Catalog> {
    let mut rows = selected(inputs, parent)?;
    for row in &mut rows {
        row.sort_all_objects();
    }
    let catalog_hash = digest(&jsonl(&rows)?);
    let lineage =
        json!({"catalog_sha256": catalog_hash, "denylist_sha256": inputs.denylist_sha256});
    for row in &mut rows {
        row["lineage"] = lineage.clone();
        row.sort_all_objects();
    }
    let programs = jsonl(&rows)?;
    let (license, sources) = license_bundle(inputs, notice)?;
    let mut manifest = json!({
        "format": "code-repair-catalog/2", "catalog_id": "python-repair-v2",
        "program_count": rows.len(), "programs_sha256": digest(&programs),
        "catalog_sha256": catalog_hash, "denylist_sha256": inputs.denylist_sha256,
        "parent_programs_sha256": V1_PROGRAMS, "sources": sources,
        "upstream": {"license": "MIT AND BSD-3-Clause", "license_sha256": digest(&license)},
        "split_policy": inputs.parent["split_policy"], "split_policy_sha256": inputs.parent["split_policy_sha256"]
    });
    manifest.sort_all_objects();
    Ok(Catalog {
        programs,
        license,
        manifest,
    })
}
