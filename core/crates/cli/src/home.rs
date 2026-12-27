//! Meridian's data folder and what the gates read from its database.

use std::env;
use std::path::{Path, PathBuf, absolute};
use std::time::Duration;

use rusqlite::{Connection, OpenFlags, OptionalExtension, types::ValueRef};

use crate::gates::Unknown;

/// As long as the bridge waits for a lock.
const LOCK_WAIT: Duration = Duration::from_secs(10);
/// As long as a hook waits for one before it does without the note.
const NOTE_WAIT: Duration = Duration::from_millis(100);

/// The folder `meridian_paths.data_root` finds. None when it must first be created, or moved from the app's previous
/// name: Python does that.
pub fn find() -> Option<PathBuf> {
    // An empty HOME means the working folder to Python, and the account's folder to env::home_dir.
    if env::var_os("HOME").is_some_and(|home| home.is_empty()) {
        return None;
    }
    let support = env::home_dir()
        .filter(|home| home.is_absolute())?
        .join("Library/Application Support");
    let set = |name| env::var_os(name).filter(|value| !value.is_empty());
    let chosen = set("MERIDIAN_HOME").or_else(|| set("MUXTEROID_HOME"));
    choose(&support, chosen.map(PathBuf::from).as_deref())
}

fn choose(support: &Path, chosen: Option<&Path>) -> Option<PathBuf> {
    let (current, old) = (support.join("Meridian"), support.join("Muxteroid"));
    if let Some(chosen) = chosen {
        if chosen.to_string_lossy().starts_with('~') {
            return None; // Python expands it.
        }
        let separate = current.is_dir()
            && old.is_dir()
            && current.canonicalize().ok()? != old.canonicalize().ok()?;
        let path = absolute(chosen).ok()?;
        if separate || path != current && path != old {
            return path.canonicalize().ok().filter(|path| path.is_dir());
        }
    }
    (current.is_dir() && (old.is_symlink() || !old.is_dir())).then_some(current)
}

/// Whether a terminal belongs to a question workstream, as `streams.question_stream` reads it.
pub fn question(home: &Path, terminal: &str) -> Result<bool, Unknown> {
    let path = home.join("activity.sqlite");
    if !path.try_exists().map_err(|_| Unknown::Failed)? {
        return Err(Unknown::NotReady);
    }
    read_question(&path, terminal).map_err(|error| {
        if error.to_string().contains("no such table") {
            Unknown::NotReady
        } else {
            Unknown::Failed
        }
    })
}

/// The note of the prompts that came while the terminal's turn ran.
pub fn queued(home: &Path, terminal: &str) -> Option<String> {
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(home.join("activity.sqlite"), flags).ok()?;
    db.busy_timeout(NOTE_WAIT).ok()?;
    let sql = "SELECT value FROM manager_settings WHERE key='claude_queued:'||?1";
    db.query_row(sql, [terminal], |row| row.get(0)).ok()
}

fn read_question(path: &Path, terminal: &str) -> rusqlite::Result<bool> {
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(path, flags)?;
    db.busy_timeout(LOCK_WAIT)?;
    // One statement, so the owner and its mark come from the same state of the database.
    let marked = db
        .query_row(
            "SELECT value FROM manager_settings WHERE key = 'question:' ||
             coalesce((SELECT stream FROM workstream_terminals WHERE id=?1), ?1)",
            [terminal],
            |row| Ok(row.get_ref(0)? == ValueRef::Text(b"1")),
        )
        .optional()?;
    Ok(marked.unwrap_or(false))
}
