//! The activity tables, read together whenever another process has written to the database.

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rusqlite::types::{FromSql, FromSqlResult, ValueRef};
use rusqlite::{Connection, OpenFlags, Row};
use serde_json::Value;

/// The versions of the database whose tables are known here. In every other one the bridge's rows stay as they are.
const KNOWN: std::ops::RangeInclusive<i64> = 3..=4;

/// What the tables say of one terminal.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Facts {
    pub activity: Option<Activity>,
    /// The detail the reason was written for, and the reason.
    pub reason: Option<(Option<String>, String)>,
    /// The detail of its last error.
    pub error: Option<String>,
    pub tool: Option<Tool>,
    /// Claude's subagents, in the order in which they came.
    pub agents: Vec<Agent>,
    /// The transcript of each of its conversations.
    pub sessions: BTreeMap<String, String>,
    /// Codex's subagents.
    pub children: Vec<Child>,
    pub closed: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Activity {
    pub session: Option<String>,
    pub state: String,
    pub detail: Option<String>,
    pub transcript: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Tool {
    pub session: Option<String>,
    pub phrase: Option<String>,
    pub started: Value,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Agent {
    pub session: String,
    pub agent: String,
    pub role: Option<String>,
    pub state: String,
    pub path: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Child {
    pub id: String,
    pub title: Option<String>,
    pub role: Option<String>,
    pub state: String,
}

/// By terminal.
pub type Tables = HashMap<String, Facts>;

/// Text as Python would read it, except that bytes that are no text do not fail the rest.
struct Text(Option<String>);

impl FromSql for Text {
    fn column_result(value: ValueRef<'_>) -> FromSqlResult<Self> {
        Ok(Text(match value {
            ValueRef::Text(text) => Some(String::from_utf8_lossy(text).into_owned()),
            _ => None,
        }))
    }
}

fn text(row: &Row, column: usize) -> rusqlite::Result<Option<String>> {
    Ok(row.get::<_, Text>(column)?.0)
}

fn word(row: &Row, column: usize) -> rusqlite::Result<String> {
    Ok(text(row, column)?.unwrap_or_default())
}

fn number(row: &Row, column: usize) -> rusqlite::Result<Value> {
    Ok(match row.get_ref(column)? {
        ValueRef::Integer(number) => number.into(),
        ValueRef::Real(number) => number.into(),
        _ => Value::Null,
    })
}

/// `None` when the database has another version.
pub fn read(db: &Connection) -> rusqlite::Result<Option<Tables>> {
    // They belong together: what one command wrote is seen whole. It ends here, so that no log waits for this reader.
    let together = db.unchecked_transaction()?;
    let version: i64 = together.pragma_query_value(None, "user_version", |row| row.get(0))?;
    if !KNOWN.contains(&version) {
        return Ok(None);
    }
    let mut tables = Tables::new();
    type Put = fn(&mut Facts, &Row) -> rusqlite::Result<()>;
    let mut each = |sql: &str, put: Put| -> rusqlite::Result<()> {
        let mut statement = together.prepare_cached(sql)?;
        let mut rows = statement.query([])?;
        while let Some(row) = rows.next()? {
            if let Some(key) = text(row, 0)? {
                put(tables.entry(key).or_default(), row)?;
            }
        }
        Ok(())
    };
    each(
        "SELECT id,session,state,detail,transcript FROM activity",
        |facts, row| {
            facts.activity = Some(Activity {
                session: text(row, 1)?,
                state: word(row, 2)?,
                detail: text(row, 3)?,
                transcript: text(row, 4)?,
            });
            Ok(())
        },
    )?;
    each(
        "SELECT id,detail,reason FROM activity_reasons",
        |facts, row| {
            facts.reason = Some((text(row, 1)?, word(row, 2)?));
            Ok(())
        },
    )?;
    each("SELECT id,detail FROM agent_errors", |facts, row| {
        facts.error = text(row, 1)?;
        Ok(())
    })?;
    each(
        "SELECT terminal,session,phrase,started FROM manager_tools",
        |facts, row| {
            facts.tool = Some(Tool {
                session: text(row, 1)?,
                phrase: text(row, 2)?,
                started: number(row, 3)?,
            });
            Ok(())
        },
    )?;
    each(
        "SELECT stream,session,agent,role,state,path FROM agents ORDER BY rowid",
        |facts, row| {
            facts.agents.push(Agent {
                session: word(row, 1)?,
                agent: word(row, 2)?,
                role: text(row, 3)?,
                state: word(row, 4)?,
                path: text(row, 5)?,
            });
            Ok(())
        },
    )?;
    each(
        "SELECT stream,session,transcript FROM agent_sessions",
        |facts, row| {
            facts.sessions.insert(word(row, 1)?, word(row, 2)?);
            Ok(())
        },
    )?;
    each(
        "SELECT stream,id,title,role,state FROM codex_children ORDER BY stream,id",
        |facts, row| {
            facts.children.push(Child {
                id: word(row, 1)?,
                title: text(row, 2)?,
                role: text(row, 3)?,
                state: word(row, 4)?,
            });
            Ok(())
        },
    )?;
    each("SELECT id FROM closed_terminals", |facts, _| {
        facts.closed = true;
        Ok(())
    })?;
    Ok(Some(tables))
}

/// Looks whether the tables changed. It only reads, and holds no transaction open between two looks.
pub struct Looker {
    path: PathBuf,
    db: Option<Connection>,
    seen: Option<i64>,
    failing: Option<SystemTime>,
}

pub enum Look {
    /// No other process has written since the last look, or what it wrote cannot be read just now.
    Same,
    /// The tables as they are now. `None`: this version does not know them.
    New(Option<Tables>),
}

impl Looker {
    pub fn new(home: &Path) -> Looker {
        Looker {
            path: home.join("activity.sqlite"),
            db: None,
            seen: None,
            failing: None,
        }
    }

    pub fn look(&mut self) -> Look {
        match self.try_look() {
            Ok(look) => {
                self.failing = None;
                look
            }
            Err(_) => {
                self.failing.get_or_insert_with(SystemTime::now);
                (self.db, self.seen) = (None, None); // Opened and read again at the next look.
                Look::Same
            }
        }
    }

    /// Whether the tables cannot be read now, and rows that the bridge began to build at `built`, in seconds since 1970,
    /// are newer than what was read of them last. Older rows would bring back older states.
    pub fn behind(&self, built: f64) -> bool {
        (self
            .failing
            .and_then(|since| since.duration_since(UNIX_EPOCH).ok()))
        .is_some_and(|since| built > since.as_secs_f64())
    }

    fn try_look(&mut self) -> rusqlite::Result<Look> {
        let db = match &self.db {
            Some(db) => db,
            None => {
                let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
                let db = Connection::open_with_flags(&self.path, flags)?;
                db.busy_timeout(Duration::from_millis(500))?;
                self.db.insert(db)
            }
        };
        // Taken before the read, so what is written meanwhile is seen at the next look.
        let version = db.pragma_query_value(None, "data_version", |row| row.get(0))?;
        if self.seen == Some(version) {
            return Ok(Look::Same);
        }
        let tables = read(db)?;
        self.seen = Some(version);
        Ok(Look::New(tables))
    }
}
