//! Build the additive seed catalog from the frozen v1 file and reviewed Factory inputs.
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, env, error::Error, fs, path::Path, process::Command};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

const PARENT: &str = "catalogs/python-repair-v1";
const V1_PROGRAMS: &str = "fbd012638c92cbad072553405c545e5f8dc26bc677100a11e693d61b7bf9d904";

#[derive(Deserialize)]
struct Inputs {
    denied: BTreeSet<String>,
    denylist_sha256: String,
    extra: Value,
    notice: String,
    parent: Value,
}

fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

fn validated_inputs() -> Result<Inputs> {
    let output = Command::new("python3")
        .args(["-m", "pipelines.repair_catalog_v2_inputs"])
        .output()?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned().into());
    }
    Ok(serde_json::from_slice(&output.stdout)?)
}

fn selected(inputs: &Inputs, parent: &[u8]) -> Result<Vec<Value>> {
    if digest(parent) != V1_PROGRAMS {
        return Err("frozen v1 programs digest mismatch".into());
    }
    let mut rows = Vec::new();
    for line in std::str::from_utf8(parent)?.lines() {
        let row: Value = serde_json::from_str(line)?;
        let id = row["program_id"].as_str().ok_or("missing program_id")?;
        if row["program_id"] == inputs.extra["program_id"]
            || row["structure"]["ast_digest"] == inputs.extra["structure"]["ast_digest"]
        {
            return Err("second source duplicates a frozen program".into());
        }
        if inputs.denied.contains(id) {
            continue;
        }
        if row["split"] == "held_out" {
            return Err(format!("held-out parent {id} missing from the denylist").into());
        }
        rows.push(row);
    }
    let extra_id = inputs.extra["program_id"]
        .as_str()
        .ok_or("missing second source id")?;
    if inputs.denied.contains(extra_id) || inputs.extra["split"] != "train" {
        return Err("second source is ineligible for training".into());
    }
    rows.push(inputs.extra.clone());
    Ok(rows)
}

fn jsonl(rows: &[Value]) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    for row in rows {
        serde_json::to_writer(&mut bytes, row)?;
        bytes.push(b'\n');
    }
    Ok(bytes)
}

fn build(destination: &Path) -> Result<()> {
    let inputs = validated_inputs()?;
    let parent = Path::new(PARENT);
    let mut rows = selected(&inputs, &fs::read(parent.join("programs.jsonl"))?)?;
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
    let mut license = fs::read(parent.join("LICENSE.upstream"))?;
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
    let mut manifest = json!({
        "format": "code-repair-catalog/2", "catalog_id": "python-repair-v2",
        "program_count": rows.len(), "programs_sha256": digest(&programs),
        "catalog_sha256": catalog_hash, "denylist_sha256": inputs.denylist_sha256,
        "parent_programs_sha256": V1_PROGRAMS, "sources": sources,
        "upstream": {"license": "MIT AND BSD-3-Clause", "license_sha256": digest(&license)},
        "split_policy": inputs.parent["split_policy"], "split_policy_sha256": inputs.parent["split_policy_sha256"]
    });
    manifest.sort_all_objects();
    // A build owns a new directory. Publish the manifest last, after both payloads.
    fs::create_dir(destination)?;
    fs::write(destination.join("programs.jsonl"), programs)?;
    fs::write(destination.join("LICENSE.upstream"), license)?;
    fs::write(
        destination.join("CATALOG.json"),
        serde_json::to_string_pretty(&manifest)? + "\n",
    )?;
    Ok(())
}

fn main() -> Result<()> {
    let [destination] = env::args_os()
        .skip(1)
        .collect::<Vec<_>>()
        .try_into()
        .map_err(
            |_: Vec<_>| "usage: cargo run -p repair-catalog -- NEW_DIRECTORY (from Factory root)",
        )?;
    build(Path::new(&destination))
}
