//! Factory's Python gate uses Linux directory descriptors.
#![cfg(target_os = "linux")]

use std::{fs, path::Path, process::Command};

#[test]
fn offline_rebuild_matches_every_distributed_file() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let temp = tempfile::tempdir().unwrap();
    let destination = temp.path().join("v2");
    let command = || {
        Command::new("python3")
            .args(["-m", "pipelines.build_repair_catalog_v2"])
            .current_dir(&root)
            .arg(&destination)
            .output()
            .unwrap()
    };
    let built = command();
    assert!(
        built.status.success(),
        "{}",
        String::from_utf8_lossy(&built.stderr)
    );
    assert!(
        !command().status.success(),
        "must refuse an existing destination"
    );
    let frozen = root.join("catalogs/python-repair-v2");
    for file in fs::read_dir(frozen).unwrap() {
        let file = file.unwrap();
        assert!(
            fs::read(file.path()).unwrap() == fs::read(destination.join(file.file_name())).unwrap(),
            "rebuild differs for {:?}",
            file.file_name()
        );
    }
}
