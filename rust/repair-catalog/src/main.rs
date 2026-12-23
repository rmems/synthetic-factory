//! Build the additive catalog from the Factory root into a new directory.
mod assembly;

use clap::Parser;
use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::BTreeSet,
    error::Error,
    fs,
    path::{Path, PathBuf},
    process::Command,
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

#[derive(Parser)]
struct Args {
    /// New catalog directory (its parent must exist, outside outputs/raw).
    destination: PathBuf,
}

fn validated_inputs(destination: &Path) -> Result<Inputs> {
    let output = Command::new("python3")
        .args(["-m", "pipelines.repair_catalog_v2_inputs"])
        .arg(destination)
        .output()?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned().into());
    }
    Ok(serde_json::from_slice(&output.stdout)?)
}

fn main() -> Result<()> {
    let destination = Args::parse().destination;
    let inputs = validated_inputs(&destination)?;
    let parent = Path::new("catalogs/python-repair-v1");
    let catalog = assembly::assemble(
        &inputs,
        &fs::read(parent.join("programs.jsonl"))?,
        fs::read(parent.join("LICENSE.upstream"))?,
    )?;
    let manifest = serde_json::to_string_pretty(&catalog.manifest)? + "\n";
    fs::create_dir(&destination)?;
    fs::write(destination.join("programs.jsonl"), catalog.programs)?;
    fs::write(destination.join("LICENSE.upstream"), catalog.license)?;
    fs::write(destination.join("CATALOG.json"), manifest)?;
    Ok(())
}
