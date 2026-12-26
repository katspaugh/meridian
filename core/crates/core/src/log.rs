//! The event log, `events/<UTC day>.jsonl`, while the core owns the tables: the lines that `Sources/event_log.py` writes
//! while Python does, with the same fields and limits, one for each event.
//!
//! An event's line is stored in the database with the event, in one transaction, and leaves it for the file once it is
//! whole. The core knows the rest of what it settles itself. Python tells it about the others at the end of their hook
//! (`Command::LogEvent`). A hook that has ended without that was killed, and its line says so in `failed`.
//!
//! A file and a database share no transaction. So after a line may have been written without a note of it, in a process
//! that was killed between the two, the next one looks for the line in the file before it writes it.

use std::collections::HashSet;
use std::ffi::OsStr;
use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{ErrorKind, Write as _};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use meridian_proto::event::CUT;
use meridian_proto::{Decision, Line, Provider, Rows};
use meridian_state::compare;
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Value, json};

use crate::Result;
use crate::command::{Command, Write};
use crate::owner::{Request, rows};

/// `event_log.VERSION`, and its limits.
pub const VERSION: u32 = 2;
const TEXT_LIMIT: usize = 4000;
const OUTPUT_LIMIT: usize = 100;
const DAY_LIMIT: u64 = 50_000_000;
const KEEP_DAYS: f64 = 14.0;
/// What a line says in `failed` when its hook has ended without a word.
const KILLED: &str = "Killed";
/// A hook that has not ended by then is taken for lost: its process number may be another program's. In seconds, longer
/// than any agent waits for a hook.
const LOST: f64 = 900.0;

/// line: null once it is in the file, and then the id stays, so that nothing writes it again. done: when the line was
/// whole; null while Python handles the event. A recorded change has no id.
pub(crate) const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS core_log (number INTEGER PRIMARY KEY, id TEXT UNIQUE, time REAL NOT NULL, done REAL, line TEXT);
CREATE INDEX IF NOT EXISTS core_log_time ON core_log (time);
CREATE INDEX IF NOT EXISTS core_log_waits ON core_log (done) WHERE line IS NOT NULL;
";

/// Whether this process may log anything.
pub fn on() -> bool {
    std::env::var_os("MERIDIAN_EVENT_LOG").as_deref() != Some(OsStr::new("0"))
}

/// Who handles an event, for its line.
#[derive(Clone, Copy, PartialEq)]
pub(crate) enum By {
    /// The core, which has done so.
    Core,
    /// Python, whose decision and end follow.
    Python,
    /// The owner's gate, which refused the call: nothing else happens to it, and no rows are shown.
    Gate,
}

/// `event_log.shorten`: every long text cut to its first characters and marked.
fn shorten(value: &mut Value, limit: usize) {
    match value {
        Value::String(text) => {
            if let Some((end, _)) = text.char_indices().nth(limit) {
                text.truncate(end);
                text.push_str(CUT);
            }
        }
        Value::Array(items) => items.iter_mut().for_each(|item| shorten(item, limit)),
        Value::Object(fields) => fields.values_mut().for_each(|item| shorten(item, limit)),
        _ => {}
    }
}

/// `event_log.rows`: with a subagent's row, or null for none, when the event is about one.
fn side(rows: &Rows, subagent: bool) -> Result<Value> {
    let mut value = serde_json::to_value(rows)?;
    if subagent && rows.agent.is_none() {
        value["agent"] = Value::Null;
    }
    shorten(&mut value, TEXT_LIMIT);
    Ok(value)
}

fn decision(taken: &Decision) -> Result<Value> {
    let mut value = serde_json::to_value(taken)?;
    shorten(&mut value["detail"], TEXT_LIMIT);
    shorten(&mut value["output"], OUTPUT_LIMIT);
    Ok(value)
}

/// The line of an event, with what is known at its start.
fn begin(line: &Line, before: Option<&Rows>) -> Result<Value> {
    let bare = Line {
        version: VERSION,
        before: None,
        after: None,
        decision: None,
        handoff: None,
        ..line.clone()
    };
    let mut value = serde_json::to_value(bare)?;
    shorten(&mut value["event"], TEXT_LIMIT);
    if let Some(before) = before {
        value["before"] = side(before, compare::subagent(line).is_some())?;
    }
    if let Some(taken) = &line.decision {
        value["decision"] = decision(taken)?;
    }
    Ok(value)
}

fn seconds(since: f64, now: f64) -> Value {
    json!(((now - since) * 1000.0).round() / 1000.0)
}

fn insert(write: &Write, id: Option<&str>, done: bool, line: &Value) -> Result<()> {
    write.run(
        "INSERT OR IGNORE INTO core_log (id,time,done,line) VALUES (?1,?2,?3,?4)",
        params![id, write.now, done.then_some(write.now), line.to_string()],
    )?;
    Ok(())
}

/// Keep an event that has come, unless it did before. `before`: the rows that it found.
pub(crate) fn event(
    write: &Write,
    id: &str,
    line: &Line,
    by: By,
    before: Option<&Rows>,
) -> Result<()> {
    if !write.log {
        return Ok(());
    }
    let mut value = begin(line, before)?;
    if by == By::Core {
        let about = compare::subagent(line);
        value["after"] = side(
            &rows(write.change, &line.terminal, about.as_ref())?,
            about.is_some(),
        )?;
        value["seconds"] = seconds(line.time, write.now);
        if line.provider == Provider::Claude && line.decision.is_none() {
            value["decision"] = decision(&Decision::default())?; // As Python notes that nobody took one.
        }
    }
    insert(write, Some(id), by != By::Python, &value)
}

/// Whether the event is still being handled, so that its line will show what is written meanwhile.
fn open(db: &Connection, id: &str) -> Result<bool> {
    Ok(db
        .prepare_cached("SELECT 1 FROM core_log WHERE id=?1 AND done IS NULL AND line IS NOT NULL")?
        .exists([id])?)
}

/// Python has handled the event: `told` is its own line, with what it decided. Its event, and the rows before it, count
/// only when the core did not have them.
pub(crate) fn finish(write: &Write, id: &str, told: &Line) -> Result<()> {
    if !write.log {
        return Ok(());
    }
    let known: Option<(Option<f64>, Option<String>)> = write
        .change
        .prepare_cached("SELECT done,line FROM core_log WHERE id=?1")?
        .query_row([id], |row| Ok((row.get(0)?, row.get(1)?)))
        .optional()?;
    let mut line = match known {
        None => begin(told, told.before.as_ref())?,
        Some((None, Some(line))) => serde_json::from_str(&line)?,
        Some(_) => return Ok(()),
    };
    let said = serde_json::to_value(told)?;
    for name in ["skipped", "untrusted", "failed", "seconds"] {
        if let Some(value) = said.get(name) {
            line[name] = value.clone();
        }
    }
    for (name, taken) in [("decision", &told.decision), ("handoff", &told.handoff)] {
        if let Some(taken) = taken {
            line[name] = decision(taken)?;
        }
    }
    end(write, id, told, line)
}

/// Antigravity's trust question has hidden the state that the event would show: `event_log.noted`.
pub(crate) fn hidden(write: &Write, id: &str) -> Result<()> {
    write.run(
        "UPDATE core_log SET line=json_set(line,'$.untrusted',json('true')) WHERE id=?1 AND done IS NULL",
        [id],
    )?;
    Ok(())
}

/// Add the rows as they are now, and let the line go.
fn end(write: &Write, id: &str, event: &Line, mut line: Value) -> Result<()> {
    let about = compare::subagent(event);
    let after = rows(write.change, &event.terminal, about.as_ref())?;
    line["after"] = side(&after, about.is_some())?;
    write.run(
        "INSERT INTO core_log (id,time,done,line) VALUES (?1,?2,?2,?3)
         ON CONFLICT (id) DO UPDATE SET done=excluded.done, line=excluded.line",
        params![id, write.now, line.to_string()],
    )?;
    Ok(())
}

/// The rows that a recorded change may alter, before it does: `event_log.change`.
pub(crate) struct Watched<'a> {
    source: &'static str,
    before: Vec<(&'a str, Rows)>,
}

/// `None` for a command that is part of an event, whose line shows it. The line about a review has its own place there
/// all the same: the hook can run for minutes, and the terminal's other events find it.
pub(crate) fn watch<'a>(write: &Write, request: &'a Request) -> Result<Option<Watched<'a>>> {
    let Some((source, keys)) = request.command.recorded().filter(|_| write.log) else {
        return Ok(None);
    };
    if !matches!(request.command, Command::Reviewing { .. })
        && let Some(event) = &request.event
        && open(write.change, event)?
    {
        return Ok(None);
    }
    let mut before = Vec::new();
    for key in keys {
        before.push((key, rows(write.change, key, None)?));
    }
    Ok(Some(Watched { source, before }))
}

impl Watched<'_> {
    /// One line for each terminal whose rows are others now.
    pub(crate) fn record(self, write: &Write, took: f64) -> Result<()> {
        for (key, before) in self.before {
            let after = rows(write.change, key, None)?;
            let (old, new) = (side(&before, false)?, side(&after, false)?);
            if old == new {
                continue;
            }
            let shown = after.activity.or(before.activity);
            let line = json!({"version": VERSION, "time": write.now, "provider": Provider::Meridian, "terminal": key,
                              "session": shown.and_then(|row| row.session), "source": self.source, "event": {},
                              "before": old, "after": new, "seconds": seconds(0.0, took)});
            insert(write, None, true, &line)?;
        }
        Ok(())
    }
}

/// The process that handles an event, by the event's id, `<time>-<pid>`.
fn process(id: &str) -> Option<i32> {
    id.split('-').nth(1)?.parse().ok().filter(|&pid| pid > 0)
}

/// The events whose hook has ended, or is lost, without having said so. What it left in the spool may still do that.
pub(crate) fn dead(db: &Connection, now: f64) -> Result<Vec<String>> {
    let mut found =
        db.prepare_cached("SELECT id,time FROM core_log WHERE line IS NOT NULL AND done IS NULL")?;
    let found = found.query_map([], |row| Ok((row.get::<_, String>(0)?, row.get(1)?)))?;
    let mut dead = Vec::new();
    for event in found {
        let (id, time): (String, f64) = event?;
        // SAFETY: signal 0 is none; this only asks whether the process is there.
        let gone = process(&id).is_some_and(|pid| unsafe { libc::kill(pid, 0) } == -1)
            && std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH);
        if gone || now - time > LOST {
            dead.push(id);
        }
    }
    Ok(dead)
}

/// The hook of this event was killed.
pub(crate) fn killed(write: &Write, id: &str) -> Result<()> {
    if !open(write.change, id)? {
        return Ok(());
    }
    let text: String =
        write
            .change
            .query_row("SELECT line FROM core_log WHERE id=?1", [id], |row| {
                row.get(0)
            })?;
    let mut line: Value = serde_json::from_str(&text)?;
    line["failed"] = json!(KILLED);
    end(write, id, &Line::parse(&text)?, line)
}

fn day(db: &Connection, time: f64) -> Result<String> {
    Ok(db
        .prepare_cached("SELECT strftime('%Y-%m-%d',?1,'unixepoch')")?
        .query_row([time], |row| row.get(0))?)
}

/// The files of the days since `oldest`, and before it.
fn days(folder: &Path, oldest: &str) -> Result<(Vec<PathBuf>, Vec<PathBuf>)> {
    let mut files = Vec::new();
    for entry in fs::read_dir(folder)? {
        let path = entry?.path();
        let digits = |name: &str| {
            name.len() == 10
                && (name.bytes().enumerate()).all(|(at, byte)| match at {
                    4 | 7 => byte == b'-',
                    _ => byte.is_ascii_digit(),
                })
        };
        if path.extension() == Some(OsStr::new("jsonl"))
            && path.file_stem().and_then(OsStr::to_str).is_some_and(digits)
        {
            files.push(path);
        }
    }
    Ok(files
        .into_iter()
        .partition(|path| path.file_stem() >= Some(OsStr::new(oldest))))
}

fn nofollow() -> OpenOptions {
    let mut options = OpenOptions::new();
    options.custom_flags(libc::O_NOFOLLOW);
    options
}

/// Take a line without its end out of the file again, unless something has been written after it.
fn take_back(file: &File, end: usize, start: usize) -> Result<()> {
    if file.metadata()?.len() == end as u64 {
        file.set_len(start as u64)?;
    }
    Ok(())
}

/// Move every whole line to the file of the day. `doubtful`: some may be there already.
pub(crate) fn move_to_file(
    db: &mut Connection,
    folder: &Path,
    now: f64,
    doubtful: bool,
    step: fn(),
) -> Result<()> {
    let waiting: Vec<(i64, f64, String)> = db
        .prepare_cached(
            "SELECT number,time,line FROM core_log WHERE line IS NOT NULL AND done IS NOT NULL ORDER BY done,number",
        )?
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let Some(first) = waiting.iter().map(|(_, time, _)| *time).reduce(f64::min) else {
        return Ok(());
    };
    let file = folder.join(format!("{}.jsonl", day(db, now)?));
    if !file.exists() {
        match fs::create_dir(folder) {
            // Whatever the umask is: `serve` has one for files.
            Ok(()) => fs::set_permissions(folder, Permissions::from_mode(0o700))?,
            Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error.into()),
        }
        for old in days(folder, &day(db, now - KEEP_DAYS * 86_400.0)?)?.1 {
            let _ = fs::remove_file(old);
        }
    }
    let mut there = HashSet::new();
    if doubtful {
        let wanted: HashSet<&[u8]> = waiting.iter().map(|(.., line)| line.as_bytes()).collect();
        for path in days(folder, &day(db, first)?)?.0 {
            let text = fs::read(&path)?;
            let whole = text
                .iter()
                .rposition(|&byte| byte == b'\n')
                .map_or(0, |at| at + 1);
            if whole < text.len() {
                take_back(&nofollow().write(true).open(&path)?, text.len(), whole)?;
            }
            let lines = text
                .split_inclusive(|&byte| byte == b'\n')
                .filter_map(|line| line.strip_suffix(b"\n"));
            there.extend(
                lines
                    .filter(|line| wanted.contains(line))
                    .map(<[u8]>::to_vec),
            );
        }
    }
    let mut out = nofollow()
        .append(true)
        .create(true)
        .mode(0o600)
        .open(&file)?;
    for (.., line) in waiting
        .iter()
        .filter(|(.., line)| !there.contains(line.as_bytes()))
    {
        let (text, before) = (format!("{line}\n"), out.metadata()?.len());
        // One write to a file opened for appending: lines of two processes never mix.
        if before + text.len() as u64 <= DAY_LIMIT {
            let written = out.write(text.as_bytes())?;
            if written < text.len() {
                take_back(&out, before as usize + written, before as usize)?;
                return Err("A line of the event log could not be written whole.".into());
            }
        }
        step();
    }
    let change = db.transaction()?;
    for (number, ..) in &waiting {
        change
            .prepare_cached("UPDATE core_log SET line=NULL WHERE number=?1")?
            .execute([number])?;
    }
    change.execute("DELETE FROM core_log WHERE id IS NULL AND line IS NULL", [])?;
    change.commit()?;
    step();
    Ok(())
}

/// Whether a line is whole and not known to be in the file.
pub(crate) fn waits(db: &Connection) -> Result<bool> {
    Ok(db
        .prepare_cached("SELECT 1 FROM core_log WHERE line IS NOT NULL AND done IS NOT NULL")?
        .exists([])?)
}
