//! Events for a core that does not answer: one file each in the `spool` folder, which the core reads before anything newer.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use meridian_core::Result;
use meridian_core::owner::{self, Who};

pub const LIMIT: usize = 10_000;
const PYTHONS: &str = "Python owns the tables.";

/// Keep one message under its id, which is `<time>-<pid>`, so the names sort by time. A reader never sees half a file:
/// it is written under a name that does not end in `.json` first. An error when nobody would read it, because Python
/// owns the tables.
pub fn save(home: &Path, id: &str, message: &[u8]) -> Result<()> {
    if owner::current(home)? == Who::Python {
        return Err(PYTHONS.into());
    }
    let folder = owner::spool(home)?;
    if fs::read_dir(&folder)?.count() >= LIMIT {
        return Err("The spool is full.".into());
    }
    let (partial, done) = (
        folder.join(format!("{id}.partial")),
        folder.join(format!("{id}.json")),
    );
    let written = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&partial)
        .and_then(|mut file| file.write_all(message))
        .and_then(|()| fs::rename(&partial, &done));
    if written.is_err() {
        let _ = fs::remove_file(&partial);
    }
    written?;
    // The core may just have given the tables away (`owner::spool`). When the file is gone, it has the event. An owner that
    // cannot be read says nothing: the file stays, and the core applies it. Taken back by its name, as the core takes it:
    // on macOS a file can be removed under the old name while the core renames it, and then both have the event.
    if matches!(owner::current(home), Ok(Who::Python)) && fs::rename(&done, &partial).is_ok() {
        let _ = fs::remove_file(&partial);
        return Err(PYTHONS.into());
    }
    Ok(())
}
