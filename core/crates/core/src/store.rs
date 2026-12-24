//! `shadow.sqlite`: the shadow's own rows, the events they came from, and what did not match.
//!
//! `apply` stores an event, the rows it leads to and how far the log was read in one transaction, so an event is applied
//! once whenever the process is killed.
//!
//! Lines are written when an event ends, so the one that explains a value can come after it. An event with an
//! unexplained value therefore waits for HOLD before `settle` counts it. Until then every line that ran at the same time,
//! or ended before it, has it judged again. Of older events only the last one of each terminal and subagent is kept,
//! which holds their rows, and those that ran beside it.

use std::fs::{File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::Path;

use meridian_proto::{Line, Provider, Rows};
use meridian_state::compare;
use rusqlite::{Connection, OptionalExtension, Row, Transaction, params};
use serde::Serialize;

use crate::Result;
use crate::judge::{Fields, Judged, Known, end, judge, names};

/// How long an event may still be explained by one that has not ended. Claude ends a hook after ten minutes at most.
pub const HOLD: f64 = 15.0 * 60.0;
/// How far the end in a line may be from the time it was written.
const SLACK: f64 = 1.0;
/// shadow.log starts again at this size.
const LOG_LIMIT: u64 = 10_000_000;
const SCHEMA_VERSION: i64 = 1;
const SCHEMA: &str = "
CREATE TABLE state (one INTEGER PRIMARY KEY CHECK (one=1), reducer TEXT NOT NULL,
    -- The start of the current run without a difference, and without an unrecorded change. NULL: at the next event.
    since REAL, recorded REAL, log INTEGER NOT NULL DEFAULT 0);
CREATE TABLE files (day TEXT PRIMARY KEY, position INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE applied (id TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE events (number INTEGER PRIMARY KEY, terminal TEXT NOT NULL, session TEXT NOT NULL, agent TEXT NOT NULL,
    start REAL NOT NULL, end REAL NOT NULL, line TEXT NOT NULL, own TEXT NOT NULL,
    differs INTEGER NOT NULL DEFAULT 0, unrecorded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX events_terminal ON events (terminal, end);
CREATE INDEX events_end ON events (end);
CREATE INDEX events_waiting ON events (end) WHERE differs OR unrecorded;
-- Times whose lines are missing. until is NULL up to the next line that was read.
CREATE TABLE gaps (number INTEGER PRIMARY KEY, start REAL NOT NULL, until REAL, why TEXT NOT NULL);
CREATE TABLE days (day TEXT PRIMARY KEY, events INTEGER NOT NULL DEFAULT 0, compared INTEGER NOT NULL DEFAULT 0,
    recorded INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, refused INTEGER NOT NULL DEFAULT 0,
    differences INTEGER NOT NULL DEFAULT 0, unrecorded INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE TABLE unlogged (number INTEGER PRIMARY KEY, line TEXT NOT NULL);
";

/// Why lines are missing. Only `Reducer` is not a loss: the new reducer starts from Python's rows.
#[derive(Clone, Copy)]
pub enum Gap {
    Full,
    Expired,
    Unreadable,
    Reducer,
}

impl Gap {
    pub fn word(self) -> &'static str {
        match self {
            Gap::Full => "the day's file was full",
            Gap::Expired => "a file was deleted before it was read",
            Gap::Unreadable => "a line could not be read",
            Gap::Reducer => "reducer",
        }
    }
}

/// Where a line was read, for the reader to go on from there.
pub struct Place<'a> {
    pub day: &'a str,
    /// The end of the line in its file.
    pub position: u64,
    /// The file is so full that the next line may have been left out.
    pub full: bool,
}

/// The rows of a terminal, or of one of its subagents, as they are now.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Changed {
    pub terminal: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub session: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub subagent: Option<String>,
    pub rows: Rows,
}

pub struct Store {
    db: Connection,
    /// Called between the steps of a write. A test ends the process there.
    pub step: fn(),
}

/// An event as it is kept.
struct Event {
    number: i64,
    start: f64,
    end: f64,
    line: Line,
    own: Rows,
    differs: Fields,
    unrecorded: Fields,
}

const EVENT: &str = "number,start,end,line,own,differs,unrecorded";

fn event(row: &Row) -> rusqlite::Result<Event> {
    let text = |index| row.get_ref(index)?.as_str().map_err(rusqlite::Error::from);
    fn read<T>(value: serde_json::Result<T>) -> rusqlite::Result<T> {
        value.map_err(|error| rusqlite::Error::ToSqlConversionFailure(Box::new(error)))
    }
    Ok(Event {
        number: row.get(0)?,
        start: row.get(1)?,
        end: row.get(2)?,
        line: read(Line::parse(text(3)?))?,
        own: read(serde_json::from_str(text(4)?))?,
        differs: row.get(5)?,
        unrecorded: row.get(6)?,
    })
}

impl Store {
    pub fn open(path: &Path, reducer: u64) -> Result<Store> {
        let mut db = Connection::open(path)?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        db.pragma_update(None, "journal_mode", "WAL")?;
        // A kill loses nothing. After a power cut the last events may be missing, and are read again from the log.
        db.pragma_update(None, "synchronous", "NORMAL")?;
        let version: i64 = db.pragma_query_value(None, "user_version", |row| row.get(0))?;
        let reducer = format!("{reducer:016x}");
        let change = db.transaction()?;
        if version == 0 {
            change.execute_batch(SCHEMA)?;
            change.pragma_update(None, "user_version", SCHEMA_VERSION)?;
            change.execute("INSERT INTO state (one,reducer) VALUES (1,?1)", [&reducer])?;
        } else if version != SCHEMA_VERSION {
            return Err("shadow.sqlite was made by another version of Meridian".into());
        } else if change.execute(
            "UPDATE state SET reducer=?1, since=NULL, recorded=NULL WHERE reducer!=?1",
            [&reducer],
        )? > 0
        {
            // The old one's mistakes are not the new one's.
            gap(&change, Gap::Reducer)?;
        }
        change.commit()?;
        Ok(Store { db, step: || () })
    }

    /// How far each day's file was read.
    pub fn files(&self) -> Result<Vec<(String, u64)>> {
        let mut query = self.db.prepare_cached("SELECT day,position FROM files")?;
        let rows = query.query_map([], |row| {
            Ok((row.get(0)?, row.get::<_, i64>(1)?.cast_unsigned()))
        })?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }

    /// Go on at `position` without the lines before it.
    pub fn skip(&mut self, day: &str, position: u64, why: Gap) -> Result<()> {
        let change = self.db.transaction()?;
        gap(&change, why)?;
        read_to(&change, day, position)?;
        change.commit()?;
        Ok(())
    }

    /// Forget a day whose file is gone. `unread`: it, or one after it, may have held more.
    pub fn forget(&mut self, day: &str, unread: bool) -> Result<()> {
        let change = self.db.transaction()?;
        if unread {
            gap(&change, Gap::Expired)?;
        }
        change.execute("DELETE FROM files WHERE day=?1", [day])?;
        let ids = params![format!("{day}:"), format!("{day};")];
        change.execute("DELETE FROM applied WHERE id>=?1 AND id<?2", ids)?;
        change.commit()?;
        Ok(())
    }

    /// Apply an event, unless one with this id was applied before. Returns the rows it changed.
    pub fn apply(&mut self, id: &str, line: &Line, place: Option<&Place>) -> Result<Vec<Changed>> {
        let step = self.step;
        let change = self.db.transaction()?;
        step();
        if let Some(place) = place {
            read_to(&change, place.day, place.position)?;
            step();
        }
        let new = change
            .prepare_cached("INSERT OR IGNORE INTO applied VALUES (?1)")?
            .execute([id])?;
        let mut changed = Vec::new();
        if new > 0 {
            step();
            count(&change, line)?;
            step();
            if line.before.is_some() && line.after.is_some() {
                changed = follow(&change, line, step)?;
            }
            step();
        }
        if place.is_some_and(|place| place.full) {
            gap(&change, Gap::Full)?;
        }
        step();
        change.commit()?;
        step();
        Ok(changed)
    }

    /// Count what was not explained in time, and drop the events before `cutoff` that are no longer needed. Returns
    /// whether later ones remain.
    pub fn settle(&mut self, cutoff: f64) -> Result<bool> {
        let step = self.step;
        let change = self.db.transaction()?;
        let waited: Vec<(f64, Event)> = change
            .prepare_cached(&format!(
                "SELECT {EVENT} FROM events WHERE (differs OR unrecorded) AND end<?1 ORDER BY end,number"
            ))?
            .query_map([cutoff], |row| Ok((row.get(2)?, event(row)?)))?
            .collect::<rusqlite::Result<_>>()?;
        for (end, event) in waited {
            for (column, run, fields, mark) in [
                ("differences", "since", event.differs, ""),
                ("unrecorded", "recorded", event.unrecorded, "unrecorded "),
            ] {
                if fields == 0 {
                    continue;
                }
                change.execute(
                    &format!("UPDATE days SET {column}={column}+1 WHERE day=date(?1,'unixepoch')"),
                    [event.start],
                )?;
                change.execute(
                    &format!("UPDATE state SET {run}=max(coalesce({run},?1),?1)"),
                    [end],
                )?;
                let line = format!(
                    " {} {}: {mark}{}\n",
                    compare::terminal(&event.line.terminal),
                    compare::name(&event.line),
                    names(fields)
                );
                change.execute(
                    "INSERT INTO unlogged (line) VALUES (strftime('%Y-%m-%dT%H:%M:%fZ',?1,'unixepoch')||?2)",
                    params![end, line],
                )?;
            }
            change.execute(
                "UPDATE events SET differs=0, unrecorded=0 WHERE number=?1",
                [event.number],
            )?;
            step();
        }
        change.execute(
            "DELETE FROM events WHERE end<?1 AND EXISTS (SELECT 1 FROM events later WHERE later.terminal=events.terminal
                 AND later.end<?1 AND later.start>events.end)
             AND (agent='' OR EXISTS (SELECT 1 FROM events later WHERE later.terminal=events.terminal
                 AND later.session=events.session AND later.agent=events.agent
                 AND later.end<?1 AND later.start>events.end))",
            [cutoff],
        )?;
        step();
        let later = change
            .query_row(
                "SELECT 1 FROM events WHERE end>=?1 LIMIT 1",
                [cutoff],
                |_| Ok(()),
            )
            .optional()?;
        change.commit()?;
        Ok(later.is_some())
    }

    /// Write what `settle` found to shadow.log. The length of the file is kept here, so that a line written just before
    /// a kill is written over and not written twice.
    pub fn log(&mut self, path: &Path) -> Result<()> {
        let lines: Vec<(i64, String)> = self
            .db
            .prepare_cached("SELECT number,line FROM unlogged ORDER BY number")?
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
            .collect::<rusqlite::Result<_>>()?;
        let Some((last, _)) = lines.last() else {
            return Ok(());
        };
        let known: i64 = self
            .db
            .query_row("SELECT log FROM state", [], |row| row.get(0))?;
        let mut file: File = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)?;
        let mut length = file.metadata()?.len().min(known.cast_unsigned());
        if length > LOG_LIMIT {
            length = 0;
        }
        file.set_len(length)?;
        file.seek(SeekFrom::Start(length))?;
        let text: String = lines.iter().map(|(_, line)| line.as_str()).collect();
        (self.step)();
        file.write_all(text.as_bytes())?;
        (self.step)();
        let change = self.db.transaction()?;
        change.execute("DELETE FROM unlogged WHERE number<=?1", [last])?;
        let length = (length + text.len() as u64).cast_signed();
        change.execute("UPDATE state SET log=?1", [length])?;
        (self.step)();
        change.commit()?;
        (self.step)();
        Ok(())
    }

    /// Every terminal's rows and every subagent's.
    pub fn snapshot(&self) -> Result<Vec<Changed>> {
        let mut all = Vec::new();
        for (key, only) in [
            ("terminal", ""),
            ("terminal,session,agent", "WHERE agent!=''"),
        ] {
            let mut query = self.db.prepare(&format!(
                "SELECT {EVENT} FROM (SELECT *, row_number() OVER (PARTITION BY {key} ORDER BY end DESC, number DESC)
                 AS place FROM events {only}) WHERE place=1 ORDER BY {key}"
            ))?;
            for found in query.query_map([], event)? {
                all.push(rows_of(&found?, !only.is_empty()));
            }
        }
        Ok(all)
    }
}

/// The rows an event left: the terminal's, or its subagent's.
fn rows_of(event: &Event, subagent: bool) -> Changed {
    let mut rows = event.own.clone();
    let about = compare::subagent(&event.line).filter(|_| subagent);
    if about.is_some() {
        rows = Rows {
            agent: rows.agent,
            ..Rows::default()
        };
    } else {
        rows.agent = None;
    }
    let (session, subagent) = about.unzip();
    Changed {
        terminal: event.line.terminal.clone(),
        session: session.flatten(),
        subagent,
        rows,
    }
}

fn read_to(change: &Transaction, day: &str, position: u64) -> Result<()> {
    change
        .prepare_cached(
            "INSERT INTO files VALUES (?1,?2) ON CONFLICT (day) DO UPDATE SET position=excluded.position",
        )?
        .execute(params![day, position.cast_signed()])?;
    Ok(())
}

/// Lines are missing from here to the next one that is read. What waits since the longest hook may have begun may have
/// been explained by them.
fn gap(change: &Transaction, why: Gap) -> Result<()> {
    let end: Option<f64> = change.query_row("SELECT max(end) FROM events", [], |row| row.get(0))?;
    let Some(end) = end else {
        return Ok(()); // Nothing was known before.
    };
    // The lines of a full file have gaps between them. They are one.
    let known = change.execute(
        "UPDATE gaps SET until=NULL WHERE number=(SELECT max(number) FROM gaps)
         AND (why=?3)=(?1=?3) AND (until IS NULL OR why=?1 AND until>=?2)",
        params![why.word(), end, Gap::Reducer.word()],
    )?;
    if known == 0 {
        change.execute(
            "INSERT INTO gaps (start,why) VALUES (?1,?2)",
            params![end - SLACK, why.word()],
        )?;
    }
    let waiting: Vec<Event> = change
        .prepare(&format!(
            "SELECT {EVENT} FROM events WHERE (differs OR unrecorded) AND end>=?1"
        ))?
        .query_map([end - HOLD], event)?
        .collect::<rusqlite::Result<_>>()?;
    for event in waiting {
        let after = event.line.after.unwrap_or_default();
        save(change, event.number, &after, 0, 0)?;
    }
    Ok(())
}

fn save(
    change: &Transaction,
    number: i64,
    own: &Rows,
    differs: Fields,
    unrecorded: Fields,
) -> Result<()> {
    change
        .prepare_cached("UPDATE events SET own=?2, differs=?3, unrecorded=?4 WHERE number=?1")?
        .execute(params![
            number,
            serde_json::to_string(own)?,
            differs,
            unrecorded
        ])?;
    Ok(())
}

/// Count the event for its day, and start the runs if none has started.
fn count(change: &Transaction, line: &Line) -> Result<()> {
    let kind = match line {
        line if line.before.is_none() => "refused",
        line if line.failed.is_some() => "failed",
        line if line.provider == Provider::Meridian => "recorded",
        _ => "compared",
    };
    change
        .prepare_cached(&format!(
            "INSERT INTO days (day,events,{kind}) VALUES (date(?1,'unixepoch'),1,1)
             ON CONFLICT (day) DO UPDATE SET events=events+1, {kind}={kind}+1"
        ))?
        .execute([line.time])?;
    change
        .prepare_cached(
            "UPDATE state SET since=coalesce(since,?1), recorded=coalesce(recorded,?1)
             WHERE since IS NULL OR recorded IS NULL",
        )?
        .execute([line.time])?;
    Ok(())
}

/// Store the event and judge it, and again those that it may explain or that came after it.
fn follow(change: &Transaction, line: &Line, step: fn()) -> Result<Vec<Changed>> {
    let end = end(line);
    change
        .prepare_cached("UPDATE gaps SET until=?1 WHERE until IS NULL")?
        .execute([end + SLACK])?;
    let about = compare::subagent(line);
    let now = || -> Result<[Option<Changed>; 2]> {
        let last = |about| before(change, &line.terminal, f64::INFINITY, about);
        let subagent = match &about {
            Some(_) => last(about.as_ref())?,
            None => None,
        };
        Ok([
            last(None)?.map(|event| rows_of(&event, false)),
            subagent.map(|event| rows_of(&event, true)),
        ])
    };
    let old = now()?;
    let (session, agent) = about.clone().unwrap_or_default();
    change
        .prepare_cached(
            "INSERT INTO events (terminal,session,agent,start,end,line,own) VALUES (?1,?2,?3,?4,?5,?6,'{}')",
        )?
        .execute(params![
            line.terminal,
            session.unwrap_or_default(),
            agent,
            line.time,
            end,
            serde_json::to_string(line)?
        ])?;
    let number = change.last_insert_rowid();
    step();
    let affected: Vec<(i64, f64, bool)> = change
        .prepare_cached(
            "SELECT number, start, differs OR unrecorded FROM events WHERE terminal=?1 AND end>=?2 ORDER BY end, number",
        )?
        .query_map(params![line.terminal, line.time], |row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?))
        })?
        .collect::<rusqlite::Result<_>>()?;
    // An event whose values were all explained stays so, unless the rows before it are other ones now. A recorded change
    // may also be one that was written before this one and ended after it.
    let mut moved = line.provider == Provider::Meridian;
    for (other, start, waits) in affected {
        if other == number || waits || moved || end < start {
            moved |= again(change, other)? && other != number;
            step();
        }
    }
    let changed = now()?.into_iter().zip(old).filter(|(new, old)| new != old);
    Ok(changed.filter_map(|(new, _)| new).collect())
}

/// The last event of a terminal, or of one of its subagents, that ended before this time.
fn before(
    change: &Transaction,
    terminal: &str,
    time: f64,
    about: Option<&(Option<String>, String)>,
) -> Result<Option<Event>> {
    let of = about.map_or("", |_| "AND session=?3 AND agent=?4");
    let mut query = change.prepare_cached(&format!(
        "SELECT {EVENT} FROM events WHERE terminal=?1 AND end<?2 {of} ORDER BY end DESC, number DESC LIMIT 1"
    ))?;
    let found = match about {
        Some((session, agent)) => query.query_row(
            params![terminal, time, session.as_deref().unwrap_or(""), agent],
            event,
        ),
        None => query.query_row(params![terminal, time], event),
    };
    Ok(found.optional()?)
}

fn at_the_same_time(change: &Transaction, this: &Event) -> Result<Vec<Event>> {
    let others = change
        .prepare_cached(&format!(
            "SELECT {EVENT} FROM events WHERE terminal=?1 AND end>=?2 AND start<=?3 AND number!=?4 ORDER BY end, number"
        ))?
        .query_map(
            params![this.line.terminal, this.start, this.end, this.number],
            event,
        )?
        .collect::<rusqlite::Result<_>>()?;
    Ok(others)
}

/// Judge an event by what is known now. Returns whether its own rows are others than before.
fn again(change: &Transaction, number: i64) -> Result<bool> {
    let this = change
        .prepare_cached(&format!("SELECT {EVENT} FROM events WHERE number=?1"))?
        .query_row([number], event)?;
    let beside = |event: &Event| at_the_same_time(change, event);
    let others: Vec<Line> = beside(&this)?.into_iter().map(|other| other.line).collect();
    // Whether lines are missing since the event that is known, or while this one ran. Another reducer begins anew as
    // after a gap, but no line that could explain anything is missing.
    let lost = |since: f64, until: f64, except: &str| {
        change
            .prepare_cached(
                "SELECT 1 FROM gaps WHERE start<=?2 AND coalesce(until,?1)>=?1 AND why!=?3 LIMIT 1",
            )?
            .exists(params![since, until, except])
    };
    let known = |about| -> Result<Option<Known>> {
        Ok(
            match before(change, &this.line.terminal, this.start, about)? {
                Some(known) if !lost(known.end, this.start, "")? => Some(Known {
                    beside: match known.line.provider {
                        Provider::Meridian => (beside(&known)?.into_iter())
                            .filter(|other| other.line.provider != Provider::Meridian)
                            .filter(|other| other.end < this.start)
                            .map(|other| other.line)
                            .collect(),
                        _ => Vec::new(),
                    },
                    own: known.own,
                    python: known.line.after.unwrap_or_default(),
                }),
                _ => None,
            },
        )
    };
    let about = compare::subagent(&this.line);
    let terminal = known(None)?;
    let subagent = match &about {
        Some(_) => known(about.as_ref())?,
        None => None,
    };
    let Some(Judged {
        mut own,
        mut differs,
        mut unrecorded,
    }) = judge(&this.line, terminal.as_ref(), subagent.as_ref(), &others)
    else {
        return Ok(false);
    };
    if differs | unrecorded != 0 && lost(this.start, this.end + HOLD, Gap::Reducer.word())? {
        // A line that is missing may explain it.
        own = this.line.after.clone().unwrap_or_default();
        (differs, unrecorded) = (0, 0);
    }
    let moved = own != this.own;
    if moved || (differs, unrecorded) != (this.differs, this.unrecorded) {
        save(change, number, &own, differs, unrecorded)?;
    }
    Ok(moved)
}
