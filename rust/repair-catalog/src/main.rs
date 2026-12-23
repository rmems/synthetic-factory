//! Assemble the pinned catalog in memory for the Factory directory writer.
mod assembly;

use serde::Deserialize;
use serde_json::Value;
use std::{collections::BTreeSet, error::Error, fs, path::Path, process::Command};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(Deserialize)]
struct Inputs {
    denied: BTreeSet<String>,
    denylist_sha256: String,
    extra: Value,
    notice: String,
    parent: Value,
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

fn catalog_files() -> Result<assembly::Catalog> {
    let inputs = validated_inputs()?;
    let parent = Path::new("catalogs/python-repair-v1");
    assembly::assemble(
        &inputs,
        &fs::read(parent.join("programs.jsonl"))?,
        fs::read(parent.join("LICENSE.upstream"))?,
    )
}

fn main() -> Result<()> {
    let catalog = catalog_files()?;
    let files = serde_json::json!({
        "programs.jsonl": String::from_utf8(catalog.programs)?,
        "LICENSE.upstream": String::from_utf8(catalog.license)?,
        "CATALOG.json": serde_json::to_string_pretty(&catalog.manifest)? + "\n"
    });
    Ok(serde_json::to_writer(std::io::stdout().lock(), &files)?)
}
