//! Events for a core that does not answer: one file each in the `spool` folder, which the core reads before anything newer.

use std::fs::{self, OpenOptions, TryLockError};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::thread;
use std::time::{Duration, Instant};

use meridian_core::Result;
use meridian_core::owner::{self, Who};

pub const LIMIT: usize = 10_000;
/// How long a switch of the owner may keep a hook. Then the event is kept all the same.
const SWITCH: Duration = Duration::from_secs(1);

/// Keep one message under its id, which is `<time>-<pid>`, so the names sort by time. A reader never sees half a file:
/// it is written under a name that does not end in `.json` first. An error when nobody would read it, because Python
/// owns the tables.
pub fn save(home: &Path, id: &str, message: &[u8]) -> Result<()> {
    if owner::current(home)? == Who::Python {
        return Err("Python owns the tables.".into());
    }
    let (folder, lock) = owner::spool(home)?;
    let end = Instant::now() + SWITCH;
    while let Err(TryLockError::WouldBlock) = lock.try_lock_shared() {
        if Instant::now() >= end {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
    // Again, because the core may just have given them away. With the lock it cannot.
    if owner::current(home)? == Who::Python {
        return Err("Python owns the tables.".into());
    }
    if fs::read_dir(&folder)?.count() >= LIMIT {
        return Err("The spool is full.".into());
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
    Ok(written?)
}
