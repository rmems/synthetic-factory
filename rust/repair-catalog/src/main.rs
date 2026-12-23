//! Assemble the pinned catalog in memory for the Factory directory writer.
mod assembly;

use clap::Parser;
use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::BTreeSet,
    error::Error,
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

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

#[derive(Parser)]
struct Args {
    /// New catalog directory, outside the immutable raw tree.
    destination: PathBuf,
}

fn encoded_files(catalog: assembly::Catalog) -> Result<Value> {
    Ok(serde_json::json!({
        "programs.jsonl": String::from_utf8(catalog.programs)?,
        "LICENSE.upstream": String::from_utf8(catalog.license)?,
        "CATALOG.json": serde_json::to_string_pretty(&catalog.manifest)? + "\n"
    }))
}

fn publish(destination: &Path, files: Value) -> Result<()> {
    let mut writer = Command::new("python3")
        .args(["-m", "pipelines.build_repair_catalog_v2"])
        .arg(destination)
        .stdin(Stdio::piped())
        .spawn()?;
    let pipe = writer.stdin.take().ok_or("publisher stdin unavailable")?;
    let sent = serde_json::to_writer(pipe, &files);
    let status = writer.wait()?;
    if !status.success() {
        return Err(format!("catalog publication failed: {status}").into());
    }
    Ok(sent?)
}

fn main() -> Result<()> {
    let destination = Args::parse().destination;
    publish(&destination, encoded_files(catalog_files()?)?)
}
