//! Actions outside Meridian, stored before they run, so that none is done twice.
//!
//! An effect is a row of `effects`. Its key names one intended action, and the caller chooses it. `run` acts while it
//! holds the key's lock file, and so do the programs it starts: the lock of a killed process is free only when nothing
//! that it started can still act. `begin` and `finish` record what Python types into a terminal; there Python's own
//! lock of the terminal is the claim.

use std::fs::{self, File};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use meridian_common::{Result, database};
use rusqlite::{Connection, OptionalExtension, Row, params};
use serde_json::{Value, json};

mod linear;
mod outside;

use linear::Linear;
use outside::{Action, Reach, Trouble};

const STORED: &str = "stored";
const RUNNING: &str = "running";
const DONE: &str = "done";
const FAILED: &str = "failed";
const UNKNOWN: &str = "unknown";
/// The owner has seen to it. It is not shown again, and a message is still never typed again.
const DISMISSED: &str = "dismissed";

const MESSAGE: &str = "agent-message";
/// Longer than one process needs: a look, an action and another look.
const WAIT: Duration = Duration::from_secs(200);
const POLL: Duration = Duration::from_millis(25);
/// How often `resume` looks whether an unfinished effect was resolved outside, in seconds.
const LOOK_AGAIN: f64 = 60.0;

pub fn call(home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    let run: fn(&Effects, &Value) -> Result<Value> = match command {
        "run" => Effects::run,
        "begin" => Effects::begin,
        "finish" => Effects::finish,
        "unfinished" => Effects::unfinished,
        "dismiss" => Effects::dismiss,
        "resume" => Effects::resume,
        _ => return None,
    };
    Some(Effects::open(home, &input).and_then(|effects| run(&effects, &input)))
}

pub struct Effects {
    home: PathBuf,
    db: Connection,
    /// Only what the caller passed. This program never looks for the key itself: an agent could run it for that.
    linear: Option<Linear>,
    /// Called at every point where a kill leaves something else behind. The tests kill there.
    pub step: fn(),
}

struct Effect {
    key: String,
    kind: String,
    payload: String,
    state: String,
    attempts: i64,
    result: Option<String>,
    error: Option<String>,
}

/// The lock file of one key, held.
struct Claim {
    path: PathBuf,
    file: File,
    /// Whether another process held it first.
    waited: bool,
}

impl Drop for Claim {
    fn drop(&mut self) {
        // Still locked here, so whoever waits for this file finds it gone and makes a new one.
        let _ = fs::remove_file(&self.path);
    }
}

impl Effects {
    pub fn open(home: &Path, input: &Value) -> Result<Effects> {
        let db = database(home)?;
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS effects (key TEXT PRIMARY KEY, kind TEXT NOT NULL, stream TEXT NOT NULL,
             payload TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, result TEXT, error TEXT,
             created REAL NOT NULL, updated REAL NOT NULL)",
        )?;
        Ok(Effects {
            home: home.to_owned(),
            db,
            linear: Linear::given(&input["linear"]),
            step: || (),
        })
    }

    /// Do an action once: `{key, kind, stream, payload, linear?}`. The answer is the action's result.
    pub fn run(&self, input: &Value) -> Result<Value> {
        let (key, kind) = (text(input, "key")?, text(input, "kind")?);
        let action = Action::read(kind, &input["payload"])?;
        if action.on_linear() && self.linear.is_none() {
            return Err("Add your Linear API key in Meridian Settings (⌘,).".into());
        }
        let payload = input["payload"].to_string();
        self.db.execute(
            "INSERT OR IGNORE INTO effects(key, kind, stream, payload, state, created, updated)
             VALUES (?1, ?2, ?3, ?4, 'stored', ?5, ?5)",
            params![key, kind, text(input, "stream")?, payload, now()],
        )?;
        (self.step)();
        let before = self.effect(key)?;
        let claim = self
            .claim(key, WAIT)?
            .ok_or("Another process is still busy with this. Try again later.")?;
        (self.step)();
        let effect = self.effect(key)?;
        // The other process did this same action while this one waited.
        let shared = claim.waited
            && effect.payload == payload
            && (before.state == RUNNING || effect.attempts > before.attempts);
        if effect.state == DONE && (shared || !action.replaces()) {
            return Ok(serde_json::from_str(&effect.result.unwrap_or_default())?);
        }
        if shared && [FAILED, UNKNOWN].contains(&effect.state.as_str()) {
            return Err(effect.error.unwrap_or_default().into());
        }
        // What was over is asked for again, and must not look finished if this process is killed.
        self.db.execute(
            "UPDATE effects SET payload = ?2, state = CASE WHEN state IN ('done', 'dismissed') THEN 'stored' ELSE state END
             WHERE key = ?1",
            [key, &payload],
        )?;
        (self.step)();
        self.act(&effect, &action, &claim)
    }

    /// Act on a claimed effect, unless an earlier attempt already did.
    fn act(&self, effect: &Effect, action: &Action, claim: &Claim) -> Result<Value> {
        let linear = self.linear.as_ref();
        if effect.attempts > 0 {
            match action.look(linear, &claim.file) {
                Ok(Some(result)) => return self.done(&effect.key, result),
                Ok(None) => (),
                Err(trouble) => {
                    let known = effect.state == FAILED;
                    let state = if known { FAILED } else { UNKNOWN };
                    return self.not_done(&effect.key, state, trouble);
                }
            }
        }
        self.db.execute(
            "UPDATE effects SET state = 'running', attempts = attempts + 1, error = NULL, updated = ?2 WHERE key = ?1",
            params![effect.key, now()],
        )?;
        (self.step)();
        let acted = action.act(linear, &claim.file);
        (self.step)();
        let trouble = match acted {
            Ok(result) => return self.done(&effect.key, result),
            Err(trouble) => trouble,
        };
        let state = match trouble.reach {
            Reach::Nothing => FAILED,
            // The answer may have been lost after the action was done.
            Reach::Refused | Reach::Unknown => match action.look(linear, &claim.file) {
                Ok(Some(result)) => return self.done(&effect.key, result),
                Ok(None) if matches!(trouble.reach, Reach::Refused) => FAILED,
                _ => UNKNOWN,
            },
        };
        self.not_done(&effect.key, state, trouble)
    }

    fn done(&self, key: &str, result: Value) -> Result<Value> {
        self.db.execute(
            "UPDATE effects SET state = 'done', result = ?2, error = NULL, updated = ?3 WHERE key = ?1",
            params![key, result.to_string(), now()],
        )?;
        (self.step)();
        Ok(result)
    }

    fn not_done(&self, key: &str, state: &str, trouble: Trouble) -> Result<Value> {
        self.db.execute(
            "UPDATE effects SET state = ?2, error = ?3, updated = ?4 WHERE key = ?1",
            params![key, state, trouble.words, now()],
        )?;
        (self.step)();
        Err(trouble.words.into())
    }

    /// Before typing: `{key, stream, payload: {agent, lock}}`, with the terminal's lock, the file `lock`, held. Type only
    /// if the answer's state is `running`. Otherwise this message was typed before, or may have been.
    pub fn begin(&self, input: &Value) -> Result<Value> {
        text(&input["payload"], "lock")?;
        // A row that is still running is a killed attempt, because the caller holds the terminal's lock.
        let state: String = self.db.query_row(
            "INSERT INTO effects(key, kind, stream, payload, state, attempts, created, updated)
             VALUES (?1, 'agent-message', ?2, ?3, 'running', 1, ?4, ?4) ON CONFLICT(key) DO UPDATE SET
             payload = CASE state WHEN 'failed' THEN excluded.payload ELSE payload END,
             attempts = attempts + (state = 'failed'), updated = excluded.updated,
             state = CASE state WHEN 'failed' THEN 'running' WHEN 'running' THEN 'unknown' ELSE state END
             RETURNING state",
            params![
                text(input, "key")?,
                text(input, "stream")?,
                input["payload"].to_string(),
                now()
            ],
            |row| row.get(0),
        )?;
        Ok(json!({"state": state}))
    }

    /// After typing: `{key, state}`. `failed` means that nothing was typed, and `dismissed` too when nobody
    /// tries this message again. `unknown` means that something may have been.
    pub fn finish(&self, input: &Value) -> Result<Value> {
        let state = text(input, "state")?;
        if ![DONE, FAILED, UNKNOWN, DISMISSED].contains(&state) {
            return Err(format!("A message cannot end as {state}.").into());
        }
        let changed = self.db.execute(
            "UPDATE effects SET state = ?2, updated = ?3 WHERE key = ?1 AND kind = 'agent-message' AND state = 'running'",
            params![text(input, "key")?, state, now()],
        )?;
        Ok(json!(changed == 1))
    }

    /// `{stream?}`: what failed or may have been done, each with one plain line for the owner.
    pub fn unfinished(&self, input: &Value) -> Result<Value> {
        let mut query = self.db.prepare(
            "SELECT key, kind, stream, payload, state, error FROM effects WHERE state IN ('failed', 'unknown')
             AND stream = coalesce(?1, stream) ORDER BY created, key",
        )?;
        let rows = query.query_map([input["stream"].as_str()], |row| {
            let text = |at| row.get::<_, String>(at);
            let payload = serde_json::from_str(&text(3)?).unwrap_or_default();
            let (kind, state) = (text(1)?, text(4)?);
            let error = row.get::<_, Option<String>>(5)?.unwrap_or_default();
            let line = outside::line(&kind, &payload, state == UNKNOWN, &error);
            Ok(json!({"key": text(0)?, "kind": kind, "stream": text(2)?, "state": state, "line": line}))
        })?;
        Ok(rows.collect::<rusqlite::Result<Vec<_>>>()?.into())
    }

    /// `{key}`: the owner has seen to it.
    pub fn dismiss(&self, input: &Value) -> Result<Value> {
        let changed = self.db.execute(
            "UPDATE effects SET state = ?2, updated = ?3 WHERE key = ?1 AND state IN ('failed', 'unknown')",
            params![text(input, "key")?, DISMISSED, now()],
        )?;
        Ok(json!(changed == 1))
    }

    /// `{linear?}`: finish what killed processes left, and look whether an unfinished effect was resolved outside. What
    /// a process is still busy with is left alone. On Linear this only looks: posting there again takes the owner's
    /// click, because an agent could write a row for the app to post with the owner's key.
    pub fn resume(&self, _: &Value) -> Result<Value> {
        let keys: Vec<String> = self
            .db
            .prepare(
                "SELECT key FROM effects WHERE state IN ('stored', 'running')
                 OR state IN ('failed', 'unknown') AND kind NOT IN ('agent-message', 'linear-attachment') AND updated < ?1
                 ORDER BY created, key",
            )?
            .query_map([now() - LOOK_AGAIN], |row| row.get(0))?
            .collect::<rusqlite::Result<_>>()?;
        for key in keys {
            // One that cannot be finished must not stop the others. Its row says what is wrong.
            let _ = self.resume_one(&key);
        }
        Ok(Value::Null)
    }

    fn resume_one(&self, key: &str) -> Result<()> {
        let effect = self.effect(key)?;
        let payload: Value = serde_json::from_str(&effect.payload)?;
        if effect.kind == MESSAGE {
            let lock = File::open(self.home.join(text(&payload, "lock")?));
            if lock.as_ref().is_ok_and(|lock| lock.try_lock().is_err()) {
                return Ok(()); // It is being typed.
            }
            self.db.execute(
                "UPDATE effects SET state = 'unknown', updated = ?2 WHERE key = ?1 AND state = 'running'",
                params![key, now()],
            )?;
            return Ok(());
        }
        let action = Action::read(&effect.kind, &payload)?;
        let Some(claim) = self.claim(key, Duration::ZERO)? else {
            return Ok(());
        };
        let effect = self.effect(key)?;
        match effect.state.as_str() {
            STORED | RUNNING if action.on_linear() => {
                let words = "Meridian was stopped before it had the answer. Try again.".to_owned();
                let (state, trouble) = match action.look(self.linear.as_ref(), &claim.file) {
                    Ok(Some(result)) => return self.done(key, result).map(drop),
                    Err(trouble) => (UNKNOWN, trouble),
                    Ok(None) => {
                        let hidden = action.replaces() && effect.attempts > 0;
                        let reach = Reach::Refused;
                        (
                            if hidden { UNKNOWN } else { FAILED },
                            Trouble { words, reach },
                        )
                    }
                };
                self.not_done(key, state, trouble)?;
            }
            STORED | RUNNING => {
                self.act(&effect, &action, &claim)?;
            }
            FAILED | UNKNOWN => match action.look(self.linear.as_ref(), &claim.file) {
                Ok(Some(result)) => {
                    self.done(key, result)?;
                }
                // Whatever was under way a minute ago has not arrived.
                looked => {
                    self.db.execute(
                        "UPDATE effects SET state = CASE WHEN ?2 THEN 'failed' ELSE state END, updated = ?3
                         WHERE key = ?1",
                        params![key, looked.is_ok(), now()],
                    )?;
                }
            },
            _ => (),
        }
        Ok(())
    }

    fn effect(&self, key: &str) -> Result<Effect> {
        let read = |row: &Row| {
            Ok(Effect {
                key: row.get(0)?,
                kind: row.get(1)?,
                payload: row.get(2)?,
                state: row.get(3)?,
                attempts: row.get(4)?,
                result: row.get(5)?,
                error: row.get(6)?,
            })
        };
        self.db
            .query_row(
                "SELECT key, kind, payload, state, attempts, result, error FROM effects WHERE key = ?1",
                [key],
                read,
            )
            .optional()?
            .ok_or_else(|| format!("Meridian has no action {key}.").into())
    }

    /// Hold the lock file of `key`. None when another process holds it for longer than `wait`.
    fn claim(&self, key: &str, wait: Duration) -> Result<Option<Claim>> {
        let deadline = Instant::now() + wait;
        let folder = self.home.join("effects");
        fs::create_dir_all(&folder)?;
        let path = folder.join(format!("{:016x}.lock", hash(key)));
        let mut waited = false;
        loop {
            let file = File::options().create(true).append(true).open(&path)?;
            if file.try_lock().is_ok() {
                // The last holder removes the file, so only the one that is still there counts.
                let there = fs::metadata(&path).ok().map(|found| found.ino());
                if there == Some(file.metadata()?.ino()) {
                    return Ok(Some(Claim { path, file, waited }));
                }
                continue;
            }
            waited = true;
            if Instant::now() >= deadline {
                return Ok(None);
            }
            thread::sleep(POLL);
        }
    }
}

/// FNV-1a. The standard library's hash may differ between two versions of this program that run at once.
fn hash(key: &str) -> u64 {
    key.bytes().fold(0xcbf2_9ce4_8422_2325, |hash, byte| {
        (hash ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3)
    })
}

fn now() -> f64 {
    let since = SystemTime::now().duration_since(UNIX_EPOCH);
    since.map_or(0.0, |since| since.as_secs_f64())
}

fn text<'a>(input: &'a Value, name: &str) -> Result<&'a str> {
    let found = input[name].as_str().filter(|text| !text.is_empty());
    found.ok_or_else(|| format!("An outside action needs its {name}.").into())
}
