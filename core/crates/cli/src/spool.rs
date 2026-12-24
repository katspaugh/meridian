//! Events for a core that does not answer: one file each in the `spool` folder, which the core reads at its next start.

use std::fs::{self, DirBuilder, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::Path;

pub const LIMIT: usize = 10_000;

/// Keep one message under its id, which is `<time>-<pid>`, so the names sort by time. A reader never sees half a file:
/// it is written under a name that does not end in `.json` first.
pub fn save(home: &Path, id: &str, message: &[u8]) -> io::Result<()> {
    let folder = home.join("spool");
    match DirBuilder::new().mode(0o700).create(&folder) {
        Err(error) if error.kind() != io::ErrorKind::AlreadyExists => return Err(error),
        _ => {}
    }
    if fs::read_dir(&folder)?.count() >= LIMIT {
        return Err(io::Error::other("the spool is full"));
    }
    let partial = folder.join(format!("{id}.partial"));
    let written = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&partial)
        .and_then(|mut file| file.write_all(message))
        .and_then(|()| fs::rename(&partial, folder.join(format!("{id}.json"))));
    if written.is_err() {
        let _ = fs::remove_file(&partial);
    }
    written
}
