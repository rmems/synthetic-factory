//! Factory's Python gate uses Linux directory descriptors.
#![cfg(target_os = "linux")]

use std::{env, fs, path::Path, process::Command, time::SystemTime};

#[test]
fn offline_rebuild_matches_every_distributed_file() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let destination =
        env::temp_dir().join(format!("repair-catalog-{}-{nonce}", std::process::id()));
    let command = || {
        Command::new(env!("CARGO_BIN_EXE_repair-catalog"))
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
    fs::remove_dir_all(destination).unwrap();
}
