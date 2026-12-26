//! Made-up event logs for the shadow and what it says about them, and the bridge's database for the owner.
#![allow(dead_code)] // Each test file uses a part.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use meridian_core::owner::Owner;
use meridian_core::shadow::Shadow;
use meridian_core::status;
use rusqlite::Connection;
use rusqlite::types::ValueRef;
use serde_json::{Value, json};

/// 2026-01-02 00:00 UTC.
pub const START: f64 = 1_767_312_000.0;
pub const DAY: &str = "2026-01-02";
pub const READY: (&str, &str) = ("Ready", "Claude is ready for a prompt.");
pub const WORKING: (&str, &str) = ("Working", "Claude is working on your request.");

/// What `scripts/probes/core_commands.py` found that Python's commands do.
pub const CASES: &str = include_str!("../commands.jsonl");

pub struct Home(pub PathBuf);

impl Home {
    pub fn new() -> Home {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let number = NEXT.fetch_add(1, Ordering::Relaxed);
        // Not in the build folder: a socket's path may have only 104 bytes.
        let path = std::env::temp_dir().join(format!("mcore-{}-{number}", std::process::id()));
        fs::create_dir_all(path.join("events")).unwrap();
        Home(path)
    }

    pub fn file(&self, day: &str) -> PathBuf {
        self.0.join("events").join(format!("{day}.jsonl"))
    }

    pub fn add(&self, day: &str, text: &str) {
        append(&self.file(day), text);
    }

    pub fn open(&self) -> Shadow {
        Shadow::open(&self.0, 1).unwrap()
    }

    /// Python's database at version 3, as `core_commands.py` found it, and the wish that the core owns it.
    pub fn bridge(&self) -> Connection {
        let db = Connection::open(self.0.join("activity.sqlite")).unwrap();
        db.busy_timeout(std::time::Duration::from_secs(10)).unwrap();
        db.pragma_update(None, "journal_mode", "WAL").unwrap();
        db.pragma_update(None, "synchronous", "NORMAL").unwrap();
        let first = CASES.lines().next().unwrap();
        let schema: Value = serde_json::from_str(first).unwrap();
        for sql in schema["schema"].as_array().unwrap() {
            db.execute(sql.as_str().unwrap(), []).unwrap();
        }
        db.pragma_update(None, "user_version", 3).unwrap();
        self.ask("core");
        db
    }

    /// Ask for an owner, as a file in the data folder does.
    pub fn ask(&self, owner: &str) {
        fs::write(self.0.join("activity-owner"), format!("{owner}\n")).unwrap();
    }

    pub fn owner(&self) -> Owner {
        Owner::open(&self.0, START).unwrap()
    }

    /// Read all there is, as if at `now`.
    pub fn read(&self, now: f64) {
        read(&mut self.open(), now);
    }

    pub fn status(&self) -> String {
        status::report(&self.0, false).unwrap()
    }

    pub fn log(&self) -> String {
        fs::read_to_string(self.0.join("shadow.log")).unwrap_or_default()
    }

    /// Differences, unrecorded changes, and those that wait.
    pub fn found(&self) -> [u32; 3] {
        let status = self.status();
        ["Differences: ", "Unrecorded changes: ", "explain them: "].map(|name| {
            let rest = &status[status.find(name).unwrap() + name.len()..];
            rest.lines().next().unwrap().parse().unwrap()
        })
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub fn append(path: &Path, text: &str) {
    let mut options = OpenOptions::new();
    let mut file = options.append(true).create(true).open(path).unwrap();
    file.write_all(text.as_bytes()).unwrap();
}

pub fn read(shadow: &mut Shadow, now: f64) {
    while shadow.poll(now).unwrap().more {}
}

/// `lines`, read at once and long after.
pub fn judged(lines: &[Value]) -> Home {
    let home = Home::new();
    home.add(DAY, &text(lines));
    home.read(START + 80_000.0);
    home
}

pub fn text(lines: &[Value]) -> String {
    lines.iter().map(|line| format!("{line}\n")).collect()
}

pub fn rows(activity: Value, tool: Value) -> Value {
    json!({"activity": activity, "reason": null, "tool": tool})
}

pub fn shown(state: (&str, &str)) -> Value {
    json!(["s", state.0, state.1, null])
}

/// A Claude hook of terminal t-1 that began `at` seconds after START and took a second.
pub fn line(at: f64, event: Value, before: Value, after: Value) -> Value {
    json!({"version": 2, "time": START + at, "seconds": 1.0, "provider": "claude", "terminal": "t-1", "session": "s",
           "event": event, "before": before, "after": after})
}

pub fn prompt(at: f64) -> Value {
    line(
        at,
        json!({"hook_event_name": "UserPromptSubmit"}),
        rows(shown(READY), json!(null)),
        rows(shown(WORKING), json!(null)),
    )
}

/// A call of Read, which writes the tool's line. `before` and `after` are files in that line.
pub fn tool(at: f64, file: &str, before: Option<&str>, after: &str) -> Value {
    let phrase = |file: &str| json!(["s", format!("Reading {file}")]);
    let event = json!({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": file}});
    line(
        at,
        event,
        rows(shown(WORKING), before.map_or(json!(null), phrase)),
        rows(shown(WORKING), phrase(after)),
    )
}

/// A change that Meridian recorded itself.
pub fn change(at: f64, before: Value, after: Value) -> Value {
    json!({"version": 2, "time": START + at, "seconds": 1.0, "provider": "meridian", "source": "open-terminal",
           "terminal": "t-1", "event": {}, "before": before, "after": after})
}

/// Every row of a query.
pub fn all(db: &Connection, query: &str) -> Vec<Value> {
    let mut query = db.prepare(query).unwrap();
    let columns = query.column_count();
    let rows = query.query_map([], |row| {
        (0..columns)
            .map(|column| {
                Ok(match row.get_ref(column)? {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(number) => json!(number),
                    ValueRef::Real(number) => json!(number),
                    text => json!(text.as_str()?),
                })
            })
            .collect::<rusqlite::Result<Value>>()
    });
    rows.unwrap().map(Result::unwrap).collect()
}
