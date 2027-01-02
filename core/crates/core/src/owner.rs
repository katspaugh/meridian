//! The core as the one writer of the ten tables in `activity.sqlite` that say what every terminal is doing.
//!
//! Who writes them is a row of the database, `activity_owner`, which each writer reads in the transaction of its write.
//! The file `activity-owner` in the data folder, `core` or `python`, only asks for a switch; the core makes it when it
//! starts, and without the file it takes the tables over. The core keeps no rows: observers that the previous version
//! started write until their terminal ends, so it reads them again in every transaction.
//!
//! An event is applied once by its id, and an event of a turn that is over changes no state. What a client left in the
//! spool because nobody answered in time is applied before anything that came after it.

use std::cell::Cell;
use std::fs::{self, Permissions};
use std::io::ErrorKind;
use std::os::unix::fs::PermissionsExt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use meridian_proto::{Activity, Agent, Decision, Line, Provider, Reason, Rows, Skipped, State};
use meridian_state::{
    WORKING, answered, asks, compacted, compare, ended, in_turn, interrupted, reduce, stopped,
};
use rusqlite::{
    Connection, OpenFlags, OptionalExtension, Transaction, TransactionBehavior, params,
};
use serde::Deserialize;
use serde_json::Value;

use crate::Result;
use crate::command::{Command, Write};
use crate::log::{self, By};

/// The schema this core adds its tables to, and the number it then has. Only Python's migrations lead to the first.
const PYTHON_SCHEMA: i64 = 3;
const SCHEMA_VERSION: i64 = 4;
/// Tables are only added, so the previous version reads and writes all of its own as before.
const SCHEMA: &str = "
CREATE TABLE activity_owner (one INTEGER PRIMARY KEY CHECK (one=1), owner TEXT NOT NULL CHECK (owner IN ('python','core')),
    since REAL NOT NULL);
-- The events and commands that were applied. whole: 1, by the core alone, so that none of Python's commands for it may
-- follow; 2, what the event says by itself, so that only what Python decides may follow. Else 0: an event that Python
-- handles, and result is null; or a command, with its answer.
CREATE TABLE core_applied (id TEXT PRIMARY KEY, time REAL NOT NULL, whole INTEGER NOT NULL, result TEXT) WITHOUT ROWID;
CREATE INDEX core_applied_time ON core_applied (time);
-- When each terminal's turn began, and when the event did that last wrote its state.
CREATE TABLE core_turns (terminal TEXT PRIMARY KEY, began REAL NOT NULL, shown REAL NOT NULL) WITHOUT ROWID;
";
/// As long as the bridge waits for a lock.
const LOCK_WAIT: Duration = Duration::from_secs(10);
/// How long an id is kept once no event waits in the spool. A hook is over long before.
const KEEP: f64 = 24.0 * 3600.0;
/// Nobody answers what Claude asks and sends a prompt within this, in seconds. It rests on a single case seen in use,
/// 70 ms apart, and is the same as `activity_writes.JUST`, which says more.
const JUST: f64 = 1.0;
/// How long a hook waits for the core, in seconds. What is older when it is read may come after what followed it.
const PROMPT: f64 = 1.0;
/// Longer than it takes to commit a switch, in seconds. Until then a client still sees the core own the tables.
const COMMIT: f64 = 0.1;
/// The end of a file's name in the spool that only the core may remove any more.
const TAKEN: &str = ".taken.json";

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Who {
    Python,
    Core,
}

impl Who {
    fn word(self) -> &'static str {
        match self {
            Who::Python => "python",
            Who::Core => "core",
        }
    }
}

#[derive(Clone, Debug, Deserialize)]
pub struct Request {
    /// The same id gets the same answer and is applied once.
    pub id: Option<String>,
    /// The id of the hook whose event Python handles with this command.
    pub event: Option<String>,
    /// When that event began, in Unix seconds.
    pub time: Option<f64>,
    /// When the command was made.
    pub at: Option<f64>,
    /// After this the caller has gone on as if nothing was written, so nothing may be.
    pub until: Option<f64>,
    #[serde(flatten)]
    pub command: Command,
}

#[derive(Debug, PartialEq)]
pub enum Answer {
    /// Stored, with what the caller goes on with.
    Done(Value),
    /// Python owns the tables.
    NotOwner,
}

pub struct Owner {
    db: Connection,
    spool: PathBuf,
    events: PathBuf,
    seen: i64,
    /// Whether the event log is on.
    log: bool,
    /// Whether every whole line that waits in the database is known not to be in the file.
    sure: bool,
    /// Called between the steps of a write. A test ends the process there.
    pub step: fn(),
}

/// The owner that the file in the data folder asks for: the core, unless it says `python`.
pub fn asked(home: &Path) -> Result<Who> {
    match fs::read_to_string(home.join("activity-owner")) {
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(Who::Core),
        Err(error) => Err(error.into()),
        Ok(text) => match text.trim() {
            "core" => Ok(Who::Core),
            "python" => Ok(Who::Python),
            _ => Err("The file activity-owner says neither core nor python.".into()),
        },
    }
}

fn connect(home: &Path) -> Result<Connection> {
    // Never created here: only Python knows the tables of the first versions.
    let flags = OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(home.join("activity.sqlite"), flags)?;
    db.busy_timeout(LOCK_WAIT)?;
    db.set_prepared_statement_cache_capacity(64);
    let journal: String = db.pragma_query_value(None, "journal_mode", |row| row.get(0))?;
    if journal == "wal" {
        db.pragma_update(None, "synchronous", "NORMAL")?;
    }
    Ok(db)
}

fn version(db: &Connection) -> Result<i64> {
    Ok(db.pragma_query_value(None, "user_version", |row| row.get(0))?)
}

/// Who owns the tables now, for a reader.
pub fn current(home: &Path) -> Result<Who> {
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(home.join("activity.sqlite"), flags)?;
    db.busy_timeout(Duration::from_secs(1))?;
    owner(&db)
}

/// The spool's folder. Nobody reads it while Python owns the tables, and no lock keeps the owner from changing while a file
/// is left there, because the one who waits for it would be an agent. Instead each of the two looks after it has written:
/// who leaves a file looks again who the owner is, and takes it back when that is Python; who gives the tables to Python
/// looks into the spool again (`Owner::give_back`). At least one of them sees the other, and only one gets the file.
pub fn spool(home: &Path) -> Result<PathBuf> {
    let folder = home.join("spool");
    match fs::create_dir(&folder) {
        // Whatever the umask is: `serve` has one for files.
        Ok(()) => fs::set_permissions(&folder, Permissions::from_mode(0o700))?,
        Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error.into()),
    }
    Ok(folder)
}

fn owner(db: &Connection) -> Result<Who> {
    if version(db)? < SCHEMA_VERSION {
        return Ok(Who::Python);
    }
    let word: String = db
        .prepare_cached("SELECT owner FROM activity_owner")?
        .query_row([], |row| row.get(0))?;
    Ok(if word == "core" {
        Who::Core
    } else {
        Who::Python
    })
}

/// Make `who` the owner, in one transaction. The core's tables are added when it takes over for the first time.
pub fn switch(home: &Path, who: Who, now: f64) -> Result<()> {
    let mut db = connect(home)?;
    switch_in(&mut db, who, now, Instant::now(), || ())
}

/// `now` was the time at `started`. With the tables, Python gets a note of when the core owned them, in
/// `manager_settings`: the core may be killed before it has applied what came until then (`Turns::late`).
fn switch_in(db: &mut Connection, who: Who, now: f64, started: Instant, step: fn()) -> Result<()> {
    let change = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    match version(&change)? {
        PYTHON_SCHEMA if who == Who::Python => return Ok(()),
        PYTHON_SCHEMA => {
            change.execute_batch(SCHEMA)?;
            change.execute_batch(log::SCHEMA)?;
            step();
            change.execute("INSERT INTO activity_owner VALUES (1,'python',?1)", [now])?;
            change.pragma_update(None, "user_version", SCHEMA_VERSION)?;
            step();
        }
        SCHEMA_VERSION => {}
        other => {
            let why = format!("activity.sqlite has version {other}, not {PYTHON_SCHEMA}.");
            return Err(why.into());
        }
    }
    if who == Who::Python {
        let until = now + started.elapsed().as_secs_f64() + COMMIT;
        let noted = change.execute(
            "INSERT OR REPLACE INTO manager_settings
             SELECT 'core_owned:'||printf('%.6f',since),?1 FROM activity_owner WHERE owner='core'",
            [format!("{until:.6}")],
        )?;
        if noted > 0 {
            // The spool was empty since.
            change.execute(
                "DELETE FROM manager_settings WHERE key GLOB 'core_owned:*' AND CAST(value AS REAL)<?1",
                [now - KEEP],
            )?;
        }
        step();
    }
    change.execute(
        "UPDATE activity_owner SET owner=?1, since=?2 WHERE owner!=?1",
        params![who.word(), now],
    )?;
    step();
    change.commit()?;
    step();
    Ok(())
}

impl Owner {
    /// Make the switch that is asked for. An error unless the core then owns the tables.
    pub fn open(home: &Path, now: f64) -> Result<Owner> {
        Owner::open_with(home, now, || ())
    }

    pub fn open_with(home: &Path, now: f64, step: fn()) -> Result<Owner> {
        let started = Instant::now();
        let mut db = connect(home)?;
        let asked = asked(home)?;
        if asked == Who::Core {
            switch_in(&mut db, Who::Core, now, started, step)?;
        }
        let mut core = Owner::of(home, db, step)?;
        if asked == Who::Python {
            core.give_back(now, started)?;
            // Python takes the events that it still handles out of there itself. No core runs from now on, but the app
            // tries to start one again and again: that writes the lines of those that were killed.
            if version(&core.db)? == SCHEMA_VERSION {
                core.lost(&log::dead(&core.db, now)?, now)?;
                core.write_log(now)?;
            }
            return Err("Python writes the activity tables, as the file activity-owner in the data folder asks.".into());
        }
        core.drain(now)?;
        core.written_elsewhere()?;
        Ok(core)
    }

    /// The owner for one request, while no core runs. It switches nothing. `None` when the tables are Python's.
    pub fn stand_in(home: &Path, now: f64) -> Result<Option<Owner>> {
        let mut core = Owner::of(home, connect(home)?, || ())?;
        if owner(&core.db)? != Who::Core {
            return Ok(None);
        }
        core.drain(now)?;
        Ok(Some(core))
    }

    fn of(home: &Path, db: Connection, step: fn()) -> Result<Owner> {
        let ours = version(&db)? == SCHEMA_VERSION;
        if ours {
            db.execute_batch(log::SCHEMA)?; // The first core with this version had no log.
        }
        let sure = !ours || !log::waits(&db)?;
        Ok(Owner {
            db,
            spool: home.join("spool"),
            events: home.join("events"),
            seen: 0,
            log: log::on(),
            sure,
            step,
        })
    }

    /// Whether another process has written to the database since the last call.
    pub fn written_elsewhere(&mut self) -> Result<bool> {
        let now = self
            .db
            .pragma_query_value(None, "data_version", |row| row.get(0))?;
        Ok(std::mem::replace(&mut self.seen, now) != now)
    }

    /// Run one of Python's commands.
    pub fn request(&mut self, request: &Request, now: f64) -> Result<Answer> {
        self.command(request, false, now)
    }

    fn command(&mut self, request: &Request, spooled: bool, now: f64) -> Result<Answer> {
        let (step, started) = (self.step, Instant::now());
        let change = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        step();
        if owner(&change)? != Who::Core {
            return Ok(Answer::NotOwner);
        }
        if let Some(id) = &request.id
            && let Some((_, result)) = applied(&change, id)?
        {
            return Ok(Answer::Done(serde_json::from_str(
                &result.unwrap_or("null".into()),
            )?));
        }
        let waited = started.elapsed().as_secs_f64(); // For the lock.
        if (request.until).is_some_and(|until| now + waited > until) {
            return Err("The caller waits no longer.".into());
        }
        let write = Write {
            change: &change,
            step,
            now: request.at.unwrap_or(now),
            event: request.time,
            made: request.at.filter(|at| spooled || now - at > PROMPT),
            log: self.log,
            hidden: Cell::default(),
        };
        let watched = log::watch(&write, request)?;
        let result = request.command.run(&write)?;
        if let Some(event) = &request.event {
            let written = match applied(&change, event)? {
                // The core had the event after all and only answered late.
                Some((WHOLE, _)) => true,
                // Again it could replace what another event has shown since.
                Some((TOLD, _)) => request.command.repeats_the_event(),
                _ => false,
            };
            if written {
                return Ok(Answer::Done(result)); // The caller needs it. The rest is dropped, so rolled back.
            }
            remember(&write, event, PYTHONS, None)?;
        }
        if let Some(event) = &request.event
            && write.hidden.get()
        {
            log::hidden(&write, event)?;
        }
        if let Some(watched) = watched {
            watched.record(&write, started.elapsed().as_secs_f64())?;
        }
        if let Some(id) = &request.id {
            remember(&write, id, PYTHONS, Some(&result))?;
        }
        change.commit()?;
        step();
        Ok(Answer::Done(result))
    }

    /// Apply what a hook's event says, unless it was applied before, by the core or by Python. `spooled`: it waited in
    /// the spool, so that events after it may have come first, and Python did not run for it.
    pub fn event(&mut self, id: &str, line: &Line, spooled: bool, now: f64) -> Result<Answer> {
        self.take(id, line, spooled, now, self.log)
    }

    /// Take what a hook sends. Whether Python goes on with the event is not said here (`settles`, `tells`).
    pub fn hook(&mut self, hook: &Hook, spooled: bool, now: f64) -> Result<Answer> {
        let (id, line, logged) = (&hook.id, &hook.hook, self.log && hook.log);
        let by = match hook {
            Hook { refused: true, .. } => By::Gate,
            Hook { python: true, .. } => By::Python,
            _ if spooled || settles(line) || tells(line) => {
                return self.take(id, line, spooled, now, logged);
            }
            _ => By::Python,
        };
        let change = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if owner(&change)? != Who::Core {
            return Ok(Answer::NotOwner);
        }
        let write = Write {
            change: &change,
            step: self.step,
            now,
            event: None,
            made: None,
            log: logged,
            hidden: Cell::default(),
        };
        let about = compare::subagent(line);
        let before = match by {
            By::Gate => None,
            _ => Some(rows(&change, &line.terminal, about.as_ref())?),
        };
        log::event(&write, id, line, by, before.as_ref())?;
        change.commit()?;
        Ok(Answer::Done(Value::Null))
    }

    fn take(
        &mut self,
        id: &str,
        line: &Line,
        spooled: bool,
        now: f64,
        logged: bool,
    ) -> Result<Answer> {
        let step = self.step;
        let change = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        step();
        if owner(&change)? != Who::Core {
            return Ok(Answer::NotOwner);
        }
        if applied(&change, id)?.is_none() {
            let write = Write {
                change: &change,
                step,
                now,
                event: Some(line.time),
                made: Some(line.time).filter(|at| spooled || now - at > PROMPT),
                log: logged,
                hidden: Cell::default(),
            };
            let mut shown = line.clone();
            let (before, over) = follow(&write, &mut shown)?;
            let told = !spooled && !settles(line);
            let by = if told { By::Python } else { By::Core };
            if over
                && !told
                && line.provider == Provider::Claude
                && compare::subagent(line).is_none()
            {
                shown.skipped = Some(Skipped::Turn); // As Python notes it.
            }
            log::event(&write, id, &shown, by, Some(&before))?;
            remember(&write, id, if told { TOLD } else { WHOLE }, None)?;
            change.commit()?;
            step();
        }
        Ok(Answer::Done(Value::Null))
    }

    /// Give the tables to Python once the spool is empty.
    fn give_back(&mut self, now: f64, started: Instant) -> Result<()> {
        if version(&self.db)? < SCHEMA_VERSION {
            return Ok(());
        }
        // What came while the core owned the tables is not late because of a switch that it met.
        let mut since = now;
        if owner(&self.db)? == Who::Core {
            since =
                (self.db).query_row("SELECT since FROM activity_owner", [], |row| row.get(0))?;
            self.empty(now, true)?;
            switch_in(&mut self.db, Who::Python, now, started, self.step)?;
        }
        while self.claim()? {
            self.db
                .execute("UPDATE activity_owner SET owner='core', since=?1", [since])?;
            (self.step)();
            self.empty(now, true)?;
            switch_in(&mut self.db, Who::Python, now, started, self.step)?;
        }
        Ok(())
    }

    /// Whether anything is in the spool, which is then the core's.
    fn claim(&self) -> Result<bool> {
        let mut any = false;
        for path in self.files()? {
            any |= claimed(&path)?.is_some();
            (self.step)();
        }
        Ok(any)
    }

    /// The spool's files, oldest first.
    fn files(&self) -> Result<Vec<PathBuf>> {
        let mut files = Vec::new();
        match fs::read_dir(&self.spool) {
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            entries => {
                for entry in entries? {
                    let path = entry?.path();
                    if path.extension().is_some_and(|end| end == "json") {
                        files.push(path);
                    }
                }
            }
        }
        files.sort();
        Ok(files)
    }

    /// Apply what was left in the spool, oldest first. A file goes only after its event is stored.
    pub fn drain(&mut self, now: f64) -> Result<()> {
        self.empty(now, false)
    }

    /// `leaving`: the tables go to Python next, and an event that cannot be applied may not keep them here.
    fn empty(&mut self, now: f64, leaving: bool) -> Result<()> {
        // Looked at first: a hook leaves its last word in the spool before it ends.
        let dead = log::dead(&self.db, now)?;
        for path in self.files()? {
            let Some(path) = &claimed(&path)? else {
                continue; // Taken back.
            };
            let text = String::from_utf8_lossy(&fs::read(path)?).into_owned();
            let apply = || match parse::<Spooled>(&text) {
                Ok(Spooled::Hook(hook)) => self.hook(&hook, true, now),
                Ok(Spooled::Command(request)) => self.command(&request, true, now),
                Err(error) => Err(error.into()),
            };
            // What was written until a panic is rolled back.
            let applied = catch_unwind(AssertUnwindSafe(apply))
                .unwrap_or_else(|_| Err("The core failed on it.".into()));
            match applied {
                Ok(Answer::NotOwner) => return Ok(()),
                Ok(Answer::Done(_)) => fs::remove_file(path)?,
                // Tried again, unless only this event may be in the way.
                Err(error) if of_sqlite(&*error) && !(leaving && works(&*error)) => {
                    return Err(error);
                }
                // Kept for a look, and out of the way of the others.
                Err(error) => {
                    let aside = path.with_extension("").with_extension("unreadable");
                    fs::rename(path, &aside)?;
                    eprintln!("Not applied, and kept as {}: {error}", aside.display());
                }
            }
            (self.step)();
        }
        self.lost(&dead, now)?;
        self.forget(now)
    }

    /// End the lines of the events whose hook was killed.
    fn lost(&mut self, dead: &[String], now: f64) -> Result<()> {
        for id in dead {
            let change = self
                .db
                .transaction_with_behavior(TransactionBehavior::Immediate)?;
            let write = Write {
                change: &change,
                step: self.step,
                now,
                event: None,
                made: None,
                log: true,
                hidden: Cell::default(),
            };
            log::killed(&write, id)?;
            change.commit()?;
        }
        Ok(())
    }

    /// Write every line that is whole to the event log. A failure leaves them for the next time, but not those of events
    /// older than `KEEP`: the log may not fill the disk.
    pub fn write_log(&mut self, now: f64) -> Result<()> {
        let doubtful = !std::mem::replace(&mut self.sure, false);
        let moved = log::move_to_file(&mut self.db, &self.events, now, doubtful, self.step);
        if moved.is_err() {
            self.db.execute(
                "DELETE FROM core_log WHERE time<?1 AND done IS NOT NULL",
                [now - KEEP],
            )?;
        }
        moved?;
        self.sure = true;
        Ok(())
    }

    /// Drop the ids that nothing can repeat any more.
    fn forget(&mut self, now: f64) -> Result<()> {
        let old = [now - KEEP];
        // Looked at first without the write lock, which others wait for.
        if self
            .db
            .prepare_cached("SELECT 1 FROM core_applied WHERE time<?1 LIMIT 1")?
            .exists(old)?
        {
            self.db
                .execute("DELETE FROM core_applied WHERE time<?1", old)?;
        }
        // Not a line that still waits for the file: no core may have run since.
        if self
            .db
            .prepare_cached("SELECT 1 FROM core_log WHERE time<?1 AND line IS NULL LIMIT 1")?
            .exists(old)?
        {
            self.db
                .execute("DELETE FROM core_log WHERE time<?1 AND line IS NULL", old)?;
        }
        Ok(())
    }

    /// The rows of a terminal, and of one of its subagents.
    pub fn rows(&self, terminal: &str, subagent: compare::Subagent) -> Result<Rows> {
        rows(&self.db, terminal, subagent.as_ref())
    }
}

/// Whether the database failed, and not what was to be written: that would fail each time and hold up what follows.
fn of_sqlite(error: &(dyn std::error::Error + 'static)) -> bool {
    use rusqlite::ErrorCode::{ConstraintViolation, TooBig, TypeMismatch};
    let error = error.downcast_ref::<rusqlite::Error>();
    error
        .and_then(rusqlite::Error::sqlite_error_code)
        .is_some_and(|code| !matches!(code, ConstraintViolation | TooBig | TypeMismatch))
}

/// Whether another process kept the database locked for longer than `LOCK_WAIT`.
pub fn locked(error: &(dyn std::error::Error + 'static)) -> bool {
    use rusqlite::ErrorCode::{DatabaseBusy, DatabaseLocked};
    let error = error.downcast_ref::<rusqlite::Error>();
    error
        .and_then(rusqlite::Error::sqlite_error_code)
        .is_some_and(|code| matches!(code, DatabaseBusy | DatabaseLocked))
}

/// Whether the database itself still works, so that others can be written.
fn works(error: &(dyn std::error::Error + 'static)) -> bool {
    use rusqlite::ErrorCode::*;
    let error = error.downcast_ref::<rusqlite::Error>();
    !error
        .and_then(rusqlite::Error::sqlite_error_code)
        .is_some_and(|code| {
            matches!(
                code,
                DatabaseBusy
                    | DatabaseLocked
                    | DiskFull
                    | ReadOnly
                    | SystemIoFailure
                    | CannotOpen
                    | DatabaseCorrupt
                    | NotADatabase
                    | OutOfMemory
                    | PermissionDenied
            )
        })
}

/// The file under a name that only the core uses, so that who left it cannot take it back any more. `None` when it has.
fn claimed(path: &Path) -> Result<Option<PathBuf>> {
    if path.to_string_lossy().ends_with(TAKEN) {
        return Ok(Some(path.to_owned()));
    }
    let taken = path.with_extension(&TAKEN[1..]);
    match fs::rename(path, &taken) {
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        done => Ok(done.map(|()| Some(taken))?),
    }
}

/// What `meridian hook` sends, and leaves in the spool.
#[derive(Deserialize)]
pub struct Hook {
    pub id: String,
    pub hook: Line,
    /// Python handles the event and sends its commands: it is only kept for the log.
    #[serde(default)]
    pub python: bool,
    /// The owner's gate refused the call, so nothing else happens to the event. It is only logged.
    #[serde(default)]
    pub refused: bool,
    /// Whether the event may be logged at all.
    #[serde(default = "yes")]
    pub log: bool,
}

fn yes() -> bool {
    true
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Spooled {
    Hook(Box<Hook>),
    Command(Box<Request>),
}

/// JSON from Python or an agent, with half a surrogate pair read as U+FFFD.
pub fn parse<T: serde::de::DeserializeOwned>(text: &str) -> serde_json::Result<T> {
    serde_json::from_str(text).or_else(|error| {
        serde_json::from_str(&meridian_proto::event::whole_characters(text)).map_err(|_| error)
    })
}

/// Whether the core settles this event alone: nobody has to be asked any more, and nothing but these tables follows from
/// it. Python answers every other one and sends its commands. A StopFailure is one of those: it is a checkpoint too.
pub fn settles(line: &Line) -> bool {
    line.provider == Provider::Claude
        && (matches!(
            line.event.get("hook_event_name").and_then(Value::as_str),
            Some("Notification" | "SubagentStart" | "SubagentStop" | "Interrupt")
        ) || line
            .decision
            .as_ref()
            .is_some_and(|gate| gate.output.is_some()))
}

/// Whether the event gives its state by itself, although Python has more to do for it, such as a checkpoint or the
/// agent's context. That can take seconds or fail, so the core writes the state first, with the event. The others wait
/// for a decision: until it is taken the terminal shows none, or the owner would be called for nothing.
pub fn tells(line: &Line) -> bool {
    let word = |name: &str| line.event.get(name).and_then(Value::as_str);
    line.provider == Provider::Claude
        && word("agent_id").is_none()
        && match word("hook_event_name") {
            Some("SessionStart" | "UserPromptSubmit" | "StopFailure") => true,
            Some("PostToolUse" | "PostToolUseFailure") => true,
            // Only the line about the tool.
            Some("PreToolUse") => {
                !matches!(word("tool_name"), Some("AskUserQuestion" | "ExitPlanMode"))
            }
            _ => false,
        }
}

/// `core_applied.whole`.
const PYTHONS: i64 = 0;
const WHOLE: i64 = 1;
const TOLD: i64 = 2;

fn applied(change: &Transaction, id: &str) -> Result<Option<(i64, Option<String>)>> {
    Ok(change
        .prepare_cached("SELECT whole,result FROM core_applied WHERE id=?1")?
        .query_row([id], |row| Ok((row.get(0)?, row.get(1)?)))
        .optional()?)
}

fn remember(write: &Write, id: &str, whole: i64, result: Option<&Value>) -> Result<()> {
    write.run(
        "INSERT OR IGNORE INTO core_applied VALUES (?1,?2,?3,?4)",
        params![id, write.now, whole, result.map(Value::to_string)],
    )?;
    Ok(())
}

/// The time of the first prompt that is noted as queued, how many are, and the time of the newest: `claude_queue.note`.
/// None for an older version's note.
pub fn note(value: &str) -> Option<(f64, i64, f64)> {
    let (since, more) = value.split_once(' ')?;
    let (count, newest) = more.split_once(' ')?;
    let (since, newest) = (since.parse::<f64>().ok()?, newest.parse::<f64>().ok()?);
    let count = count.parse().ok()?;
    ((since + newest).is_finite() && count > 0).then_some((since, count, newest))
}

/// The note with a prompt more: `claude_queue.noted`.
fn noted(value: Option<String>, at: f64) -> String {
    let Some(value) = value else {
        return format!("{at:?} 1 {at:?}");
    };
    match note(&value) {
        Some((since, count, newest)) => {
            format!("{:?} {} {:?}", since.min(at), count + 1, newest.max(at))
        }
        None => value,
    }
}

/// Whether nothing waits after the Interrupt at `at`: `claude_queue.taken`, whose text says what each part is.
fn taken(value: &str, queue: &Value, tool: Option<f64>, at: f64) -> bool {
    let number = |name: &str| queue.get(name).and_then(Value::as_i64);
    let time = |name: &str| queue.get(name).and_then(Value::as_f64);
    note(value).is_some_and(|(since, count, newest)| {
        // serde_json may read the last digit of a time as another one.
        let same = |of: f64| (of - since).abs() < 1e-6;
        time("since").is_some_and(same)
            && number("entered").is_some_and(|entered| entered >= count)
            && time("last").is_some_and(|last| last >= newest)
            && number("waiting") == Some(0)
            && match queue.get("left") {
                Some(Value::Null) => true,
                Some(Value::Number(left)) => left
                    .as_f64()
                    .zip(tool)
                    .is_some_and(|(left, tool)| left < tool && tool <= at),
                _ => false,
            }
    })
}

/// When the terminal's turn began, or was ended by the owner, and its state was last written.
pub(crate) struct Turns<'a>(pub &'a Write<'a>);

impl Turns<'_> {
    pub fn began(&self, key: &str, time: f64) -> Result<()> {
        self.0.run(
            "INSERT INTO core_turns VALUES (?1,?2,?2) ON CONFLICT (terminal)
             DO UPDATE SET began=max(began,?2), shown=max(shown,?2)",
            params![key, time],
        )?;
        Ok(())
    }

    /// Before `began`: a prompt that is queued while a turn runs leaves the permission prompts and questions of that turn
    /// in time, so keep when the turn began: `activity_writes._turn`.
    pub fn turn(&self, key: &str, queued: bool) -> Result<()> {
        let sql = if queued {
            "INSERT OR IGNORE INTO manager_settings
             SELECT 'claude_turn:'||terminal,began FROM core_turns WHERE terminal=?1"
        } else {
            "DELETE FROM manager_settings WHERE key='claude_turn:'||?1"
        };
        self.0.run(sql, [key])?;
        Ok(())
    }

    /// What was asked before an Interrupt is late, also when that is late itself and the next prompt looks queued.
    pub fn ended(&self, key: &str, time: f64) -> Result<()> {
        self.0.run(
            "UPDATE manager_settings SET value=?2 WHERE key='claude_turn:'||?1 AND CAST(value AS REAL)<?3",
            params![key, format!("{time:?}"), time],
        )?;
        Ok(())
    }

    /// Note when Claude has asked the owner, and with which words the terminal shows it, for `since_asked`.
    pub fn asked(&self, key: &str, time: f64, words: &str) -> Result<()> {
        self.0.run(
            "INSERT OR REPLACE INTO manager_settings VALUES ('claude_asked:'||?1,?2)",
            [key, &format!("{time:?} {words}")],
        )?;
        Ok(())
    }

    /// Whether the prompt was sent just before the owner could see what Claude asks: `activity_writes.just_asked`.
    fn just_asked(&self, key: &str, event: &Value) -> Result<bool> {
        Ok(
            event.get("hook_event_name") == Some(&"UserPromptSubmit".into())
                && self.since_asked(key)?.is_some_and(|since| since < JUST),
        )
    }

    /// Whether Esc or Ctrl+C ends a call that the owner had allowed, while a prompt is queued:
    /// `activity_writes._stops_allowed`.
    pub fn stops_allowed(&self, key: &str, event: &Value) -> Result<bool> {
        Ok(stopped(event)
            && self.queued(key, event)?
            && self.since_asked(key)?.is_some_and(|since| since > 0.0))
    }

    /// `activity_writes._since_asked`.
    fn since_asked(&self, key: &str) -> Result<Option<f64>> {
        let sql =
            "SELECT CAST(value AS REAL),substr(value,instr(value,' ')+1) FROM manager_settings
                   WHERE key='claude_asked:'||?1";
        let mut noted = self.0.change.prepare_cached(sql)?;
        let noted = noted.query_row([key], |row| Ok((row.get(0)?, row.get(1)?)));
        let Some((asked, words)): Option<(f64, String)> = noted.optional()? else {
            return Ok(None);
        };
        let shown = rows(self.0.change, key, None)?;
        let same = shown.activity.as_ref().is_some_and(|row| {
            row.state == State::NeedsYou && row.detail.as_deref() == Some(words.as_str())
        });
        let time = self.0.event.unwrap_or(self.0.now);
        Ok((same || asks(&shown)).then_some(time - asked))
    }

    pub fn shown(&self, key: &str, time: f64) -> Result<()> {
        self.0.run(
            "INSERT INTO core_turns VALUES (?1,0,?2) ON CONFLICT (terminal) DO UPDATE SET shown=max(shown,?2)",
            params![key, time],
        )?;
        Ok(())
    }

    /// Whether a newer turn has begun since the event did. For one that waited, also whether a newer state was written
    /// since it was made, or the tables were Python's then, whose turns are not known here. What was made while an earlier
    /// core owned them is not late because that one was killed before it had applied it (`switch_in`). Python has
    /// noted here when it wrote a newer state since (`activity_writes._note_states`).
    pub fn late(&self, key: &str) -> Result<bool> {
        self.is_late(key, false)
    }

    /// `in_turn`: whether a prompt that was queued in the turn makes no difference.
    fn is_late(&self, key: &str, in_turn: bool) -> Result<bool> {
        let Write { event, made, .. } = *self.0;
        let Some(began) = event.or(made) else {
            return Ok(false);
        };
        let sql = "SELECT 1 FROM core_turns WHERE terminal=?1 AND (shown>?3 OR ?2<coalesce(
                       (SELECT CAST(value AS REAL) FROM manager_settings WHERE ?4 AND key='claude_turn:'||?1),began))
                   UNION ALL SELECT 1 FROM activity_owner WHERE since>?3 AND NOT EXISTS (
                       SELECT 1 FROM manager_settings WHERE key GLOB 'core_owned:*'
                       AND ?3 BETWEEN CAST(substr(key,12) AS REAL) AND CAST(value AS REAL))";
        Ok(self
            .0
            .change
            .prepare_cached(sql)?
            .exists(params![key, began, made, in_turn])?)
    }

    /// Note the prompts that came while a turn ran: since when and how many. Python has the same note. When a late one
    /// comes in a turn, it or the newer one was queued. Claude's own message about a background task never is: its event
    /// comes when Claude takes it.
    pub fn prompted(&self, key: &str, event: &Value, before: &Rows, late: bool) -> Result<()> {
        if in_turn(before) {
            self.turn(key, true)?;
            if event.get("notice") != Some(&Value::Bool(true)) {
                let value = noted(self.note(key)?, self.0.event.unwrap_or(self.0.now));
                let sql =
                    "INSERT OR REPLACE INTO manager_settings VALUES ('claude_queued:'||?1,?2)";
                self.0.run(sql, [key, &value])?;
            }
        } else if !late {
            let sql = "DELETE FROM manager_settings WHERE key='claude_queued:'||?1";
            self.0.run(sql, [key])?;
        }
        Ok(())
    }

    fn note(&self, key: &str) -> Result<Option<String>> {
        let sql = "SELECT value FROM manager_settings WHERE key='claude_queued:'||?1";
        let mut found = self.0.change.prepare_cached(sql)?;
        Ok(found.query_row([key], |row| row.get(0)).optional()?)
    }

    /// Drop the note when the Interrupt says that Claude had taken the queued prompts: `manager_store.forget_taken`.
    fn forget_taken(&self, key: &str, line: &Line) -> Result<()> {
        let Some(queue) = line.event.get("queue") else {
            return Ok(());
        };
        let sql =
            "SELECT started FROM manager_tools WHERE terminal=?1 AND phrase NOT LIKE 'subagent: %'";
        let mut tool = self.0.change.prepare_cached(sql)?;
        let tool = tool.query_row([key], |row| row.get(0)).optional()?;
        if self
            .note(key)?
            .is_some_and(|note| taken(&note, queue, tool, line.time))
        {
            let sql = "DELETE FROM manager_settings WHERE key='claude_queued:'||?1";
            self.0.run(sql, [key])?;
        }
        Ok(())
    }

    /// Whether Claude may go on after this Interrupt, with a prompt that came while the turn ran:
    /// `activity_writes.queued`.
    fn queued(&self, key: &str, event: &Value) -> Result<bool> {
        let sql = "SELECT 1 FROM manager_settings WHERE key='claude_queued:'||?1";
        Ok(interrupted(event) && self.0.change.prepare_cached(sql)?.exists([key])?)
    }

    /// The refusal has let Claude take all the prompts that were queued: `manager_store.took_queued`.
    fn took_queued(&self, key: &str, time: f64) -> Result<()> {
        let sql = "DELETE FROM manager_settings WHERE key='claude_queued:'||?1
                   AND NOT EXISTS (SELECT 1 FROM core_turns WHERE terminal=?1 AND began>?2)";
        self.0.run(sql, params![key, time])?;
        Ok(())
    }

    /// Whether a tool has begun since the refusal, so that the rows are of the turn of the queued prompt.
    fn went_on(&self, key: &str, time: f64) -> Result<bool> {
        let sql = "SELECT 1 FROM manager_tools WHERE terminal=?1 AND started>?2";
        Ok(self
            .0
            .change
            .prepare_cached(sql)?
            .exists(params![key, time])?)
    }

    /// Whether the event is not of the turn that the terminal shows: it is late, or an Esc or Ctrl+C after which Claude
    /// may go on, or a tool of the prompt whose turn an Interrupt has ended.
    pub fn over(&self, key: &str, event: &Value) -> Result<bool> {
        let name = event.get("hook_event_name").and_then(Value::as_str);
        // Claude asks in the turn that runs, however many prompts were queued since.
        let waits = matches!(
            name,
            Some("PermissionRequest" | "Notification" | "PreToolUse")
        );
        Ok(self.is_late(key, waits)?
            || stopped(event) && self.queued(key, event)?
            || self.of_interrupted(key, event)?
            || self.just_asked(key, event)?)
    }

    /// `activity_writes._of_interrupted`.
    fn of_interrupted(&self, key: &str, event: &Value) -> Result<bool> {
        let word = |name: &str| event.get(name).and_then(Value::as_str).unwrap_or_default();
        if word("hook_event_name") != "PreToolUse" || !word("agent_id").is_empty() {
            return Ok(false);
        }
        let sql = "SELECT 1 FROM manager_settings WHERE key='claude_interrupted:'||?1
                   AND substr(value,instr(value,' ')+1)=?2";
        let mut noted = self.0.change.prepare_cached(sql)?;
        Ok(noted.exists([key, word("prompt_id")])? && ended(&rows(self.0.change, key, None)?))
    }

    /// Keep when the newest Interrupt came and for which prompt, for whoever owns the tables when the next tool begins.
    pub fn interrupted(&self, key: &str, event: &Value, time: f64) -> Result<()> {
        let prompt = event.get("prompt_id").and_then(Value::as_str);
        self.0.run(
            "INSERT INTO manager_settings VALUES ('claude_interrupted:'||?1,?2)
             ON CONFLICT (key) DO UPDATE SET value=excluded.value
             WHERE CAST(excluded.value AS REAL)>=CAST(value AS REAL)",
            [key, &format!("{time:?} {}", prompt.unwrap_or_default())],
        )?;
        Ok(())
    }
}

/// Write what the reducer makes of the event. Returns the rows it found, and whether its turn was over (`Turns::over`).
/// After a refusal Claude may go on with a queued prompt. The line then gets the decision that it is at work, as
/// `streams._hook` takes it.
fn follow(write: &Write, line: &mut Line) -> Result<(Rows, bool)> {
    let turns = Turns(write);
    let about = compare::subagent(line);
    let before = rows(write.change, &line.terminal, about.as_ref())?;
    if about.is_none() && line.provider == Provider::Claude && interrupted(&line.event) {
        turns.forget_taken(&line.terminal, line)?;
    }
    let goes_on = about.is_none()
        && line.provider == Provider::Claude
        && !stopped(&line.event)
        && turns.queued(&line.terminal, &line.event)?;
    if goes_on {
        turns.took_queued(&line.terminal, line.time)?;
    }
    let answered = goes_on && (answered(&before) || turns.went_on(&line.terminal, line.time)?);
    if goes_on && !answered {
        line.decision = Some(Decision {
            state: Some(State::Working),
            detail: Some(WORKING.to_owned()),
            output: None,
        });
    }
    let key = line.terminal.as_str();
    let mut after = reduce(&before, line);
    let late = answered || line.provider != Provider::Meridian && turns.over(key, &line.event)?;
    let same_session = |rows: &Rows| {
        let shown = rows.activity.as_ref();
        shown.is_some_and(|row| row.session == line.session)
    };
    if late {
        // A subagent has its own row, which no turn of the terminal replaces.
        after = Rows {
            agent: after.agent,
            ..before.clone()
        };
        if about.is_none()
            && line.provider == Provider::Claude
            && interrupted(&line.event)
            && same_session(&before)
        {
            turns.ended(key, line.time)?;
            if turns.stops_allowed(key, &line.event)?
                && let Some(row) = &mut after.activity
            {
                (row.state, row.detail) = (State::Working, Some(WORKING.to_owned()));
                (after.reason, after.tool) = (None, None);
            }
        }
    }
    let name = ["hook_event_name", "hookEventName"]
        .iter()
        .find_map(|field| line.event.get(field)?.as_str())
        .unwrap_or_default();
    match &after.activity {
        _ if after.activity == before.activity => {}
        None => {
            write.run("DELETE FROM activity WHERE id=?1", [key])?;
        }
        Some(row) => {
            write.run(
                "INSERT INTO activity VALUES (?1,?2,?3,?4,?5) ON CONFLICT (id) DO UPDATE SET session=excluded.session,
                 state=excluded.state,detail=excluded.detail,transcript=excluded.transcript",
                params![key, row.session, row.state.word(), row.detail, row.transcript],
            )?;
        }
    }
    // The database's trigger may have dropped the reason with the state.
    if after.reason != before.reason || after.activity != before.activity && after.reason.is_some()
    {
        let (detail, why) = after.reason.clone().unzip();
        write.remember(key, detail.as_deref().unwrap_or_default(), why)?;
    }
    if let Some((detail, Reason::Error)) = &after.reason
        && !late
        && (after.reason != before.reason || name == "StopFailure")
    {
        write.error(key, detail)?;
    }
    match &after.tool {
        None if before.tool.is_some() => {
            write.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
        }
        Some((session, phrase))
            if after.tool != before.tool || !late && name == "PreToolUse" && about.is_none() =>
        {
            write.run(
                "INSERT OR REPLACE INTO manager_tools VALUES (?1,?2,?3,?4)",
                params![key, session, phrase, line.time],
            )?;
        }
        _ => {}
    }
    if let (Some((Some(session), agent)), Some(row)) = (&about, &after.agent)
        && after.agent != before.agent
    {
        write.run(
            "INSERT OR REPLACE INTO agents VALUES (?1,?2,?3,?4,?5,?6,?7)",
            params![
                key,
                session,
                agent,
                row.role,
                row.state.word(),
                row.path,
                row.result
            ],
        )?;
    }
    let current = same_session(&after);
    if name == "UserPromptSubmit" && current && about.is_none() && line.provider == Provider::Claude
    {
        turns.prompted(key, &line.event, &before, late)?;
    }
    if !late && current && about.is_none() && line.provider != Provider::Meridian {
        let starts = name == "UserPromptSubmit"
            || name == "PreInvocation" && line.event.get("invocationNum") == Some(&0.into());
        // What began before an Interrupt is late too, such as the notification of a prompt that was refused.
        let decided = line.decision.as_ref().and_then(|decision| decision.state);
        let asked = match name {
            "PermissionRequest" => true,
            "PreToolUse" => {
                decided.is_some()
                    || (line.event.get("tool_name").and_then(Value::as_str))
                        .is_some_and(|tool| matches!(tool, "AskUserQuestion" | "ExitPlanMode"))
            }
            _ => false,
        };
        if let Some(row) = &after.activity
            && asked
            && row.state == State::NeedsYou
        {
            turns.asked(key, line.time, row.detail.as_deref().unwrap_or_default())?;
        }
        if starts || interrupted(&line.event) {
            if line.provider == Provider::Claude {
                turns.turn(key, starts && in_turn(&before))?;
            }
            turns.began(key, line.time)?;
            if interrupted(&line.event) {
                turns.interrupted(key, &line.event, line.time)?;
            }
        } else if compacted(&before, &line.event) {
            // Nothing was written.
        } else if !matches!(name, "PreToolUse" | "Interrupt") || after.activity != before.activity {
            turns.shown(key, line.time)?;
        }
    }
    Ok((before, late))
}

pub(crate) fn rows(
    db: &Connection,
    key: &str,
    about: Option<&(Option<String>, String)>,
) -> Result<Rows> {
    fn word<T>(word: Option<String>, known: fn(&str) -> Option<T>) -> rusqlite::Result<T> {
        let found = word.as_deref().and_then(known);
        found.ok_or_else(|| {
            let error = format!("unknown word {word:?}");
            rusqlite::Error::ToSqlConversionFailure(error.into())
        })
    }
    let activity = db
        .prepare_cached("SELECT session,state,detail,transcript FROM activity WHERE id=?1")?
        .query_row([key], |row| {
            Ok(Activity {
                session: row.get(0)?,
                state: word(row.get(1)?, State::from_word)?,
                detail: row.get(2)?,
                transcript: row.get(3)?,
            })
        })
        .optional()?;
    let reason = db
        .prepare_cached("SELECT detail,reason FROM activity_reasons WHERE id=?1")?
        .query_row([key], |row| {
            Ok((row.get(0)?, word(row.get(1)?, Reason::from_word)?))
        })
        .optional()?;
    let tool = db
        .prepare_cached("SELECT session,phrase FROM manager_tools WHERE terminal=?1")?
        .query_row([key], |row| Ok((row.get(0)?, row.get(1)?)))
        .optional()?;
    let agent = match about {
        Some((Some(session), agent)) => db
            .prepare_cached(
                "SELECT role,state,path,result FROM agents WHERE stream=?1 AND session=?2 AND agent=?3",
            )?
            .query_row([key, session, agent], |row| {
                Ok(Agent {
                    role: row.get(0)?,
                    state: word(row.get(1)?, State::from_word)?,
                    path: row.get(2)?,
                    result: row.get(3)?,
                })
            })
            .optional()?,
        _ => None,
    };
    Ok(Rows {
        activity,
        reason,
        tool,
        agent,
    })
}
