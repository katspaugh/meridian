//! The commands of `Sources/activity_writes.py`, each with the rows and the answer Python's has. The arguments have the
//! names of Python's parameters. `tests/commands.rs` runs every one on the cases that `scripts/probes/core_commands.py`
//! writes by running Python's.

use std::cell::Cell;

use meridian_proto::{Line, Reason, Rows, State};
use meridian_state::{WORKING, compacted, ended, goes_on, in_turn, interrupted};
use rusqlite::{OptionalExtension, Params, Transaction, params};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::owner::{Turns, rows};
use crate::{Result, log};

#[derive(Clone, Debug, Deserialize)]
#[serde(
    tag = "command",
    content = "args",
    rename_all = "snake_case",
    deny_unknown_fields
)]
pub enum Command {
    Register {
        key: String,
        stream: String,
        provider: String,
        title: String,
    },
    AddTerminal {
        key: String,
        stream: String,
        provider: String,
        name: String,
    },
    RemoveTerminal {
        key: String,
    },
    OpenTerminal {
        key: String,
        detail: String,
        session: Option<String>,
        transcript: Option<String>,
        keep: bool,
    },
    CloseTerminal {
        key: String,
    },
    ReopenTerminal {
        key: String,
    },
    ToShell {
        key: String,
    },
    /// (terminal, session, transcript) of each row whose terminal does not run. The caller looks, and holds bridge.lock
    /// until the answer, so that none can start meanwhile.
    Vanished {
        rows: Vec<(String, Option<String>, Option<String>)>,
    },
    OpenReviewer {
        key: String,
        stream: String,
        provider: String,
        name: String,
    },
    Reviewing {
        key: String,
        session: String,
        line: String,
    },
    LinearReply {
        key: String,
        ask: i64,
    },
    ClaudeTool {
        key: String,
        session: String,
        event: Value,
        phrase: Option<String>,
    },
    ClaudeState {
        key: String,
        session: String,
        event: Value,
        state: String,
        detail: String,
        decided: bool,
    },
    Subagent {
        key: String,
        session: String,
        event: Value,
    },
    AgentSession {
        key: String,
        session: Option<String>,
        transcript: String,
    },
    CodexThread {
        key: String,
        thread: String,
    },
    CodexState {
        key: String,
        thread: String,
        state: String,
        detail: String,
        error: bool,
    },
    CodexEmpty {
        key: String,
    },
    CodexWaiting {
        key: String,
        detail: String,
    },
    CodexChild {
        key: String,
        child: String,
        title: String,
        role: String,
        state: String,
    },
    CodexChildrenGone {
        key: String,
        children: Vec<String>,
    },
    OpencodeStarted {
        key: String,
        session: String,
        state: String,
    },
    OpencodeState {
        key: String,
        session: String,
        launch: String,
        state: String,
        detail: String,
        failed: bool,
    },
    AgyStarted {
        key: String,
        launch: String,
        folder: String,
        trusted: bool,
    },
    AgyPid {
        key: String,
        launch: String,
        pid: i64,
    },
    AgyFolder {
        key: String,
        folder: String,
    },
    AgyEvent {
        key: String,
        launch: String,
        pid: i64,
        event: Value,
        tool: Option<String>,
        held: Option<String>,
        trusted: bool,
    },
    AgyChecking {
        key: String,
        launch: String,
        turns: i64,
        state: String,
        detail: String,
        trusted: bool,
    },
    AgyStopped {
        key: String,
        launch: String,
        turns: i64,
        conversation: String,
        state: String,
        detail: String,
        trusted: bool,
    },
    AgyAsks {
        key: String,
        state: String,
        detail: String,
    },
    AgyAnswered {
        key: String,
    },
    AgyCanceled {
        key: String,
        launch: String,
        turns: i64,
    },
    /// Python has handled the event `id`, and `line` is what it would write to the event log. None of the commands of
    /// activity_writes.py: `event_log.Entry` sends it.
    LogEvent {
        id: String,
        line: Box<Line>,
    },
}

const TRUST: &str = "Antigravity asks whether to trust this folder. Answer in its terminal.";
const AGY_READY: (&str, &str) = ("Ready", "Antigravity is ready for a prompt.");
const CONTINUING: &str = "Antigravity is continuing.";
/// How Meridian's own lines began while it reviewed a request, in rows written without a reason.
const REVIEWING: [&str; 2] = ["Meridian is ", "The manager is "];

/// The transaction of one command, with what every one of them needs.
pub(crate) struct Write<'a> {
    pub change: &'a Transaction<'a>,
    /// Called after each statement. A test ends the process there.
    pub step: fn(),
    pub now: f64,
    /// When the event began that the command is a part of.
    pub event: Option<f64>,
    /// When this was made, if it waited since: what is newer may have been applied before it.
    pub made: Option<f64>,
    /// Whether the event log is on.
    pub log: bool,
    /// Whether Antigravity's trust question has hidden a state. The event's line says so.
    pub hidden: Cell<bool>,
}

impl Write<'_> {
    pub fn run(&self, sql: &str, values: impl Params) -> Result<usize> {
        let count = self.change.prepare_cached(sql)?.execute(values)?;
        (self.step)();
        Ok(count)
    }

    fn is(&self, sql: &str, values: impl Params) -> Result<bool> {
        Ok(self.change.prepare_cached(sql)?.exists(values)?)
    }

    fn turns(&self) -> Turns<'_> {
        Turns(self)
    }

    /// Record why the terminal's row, now showing `detail`, is in its state.
    pub fn remember(&self, key: &str, detail: &str, reason: Option<Reason>) -> Result<()> {
        match reason {
            None => self.run("DELETE FROM activity_reasons WHERE id=?1", [key])?,
            Some(reason) => self.run(
                "INSERT OR REPLACE INTO activity_reasons (id,detail,reason) VALUES (?1,?2,?3)",
                [key, detail, reason.word()],
            )?,
        };
        Ok(())
    }

    /// Mark a "Needs you" with this detail as an error. agent_errors is for the previous version, which reads only that.
    pub fn error(&self, key: &str, detail: &str) -> Result<()> {
        self.run(
            "INSERT OR REPLACE INTO agent_errors VALUES (?1,?2)",
            [key, detail],
        )?;
        self.remember(key, detail, Some(Reason::Error))
    }

    fn agy_show(
        &self,
        key: &str,
        (state, detail): (&str, &str),
        trusted: bool,
        session: Option<&str>,
    ) -> Result<()> {
        if !trusted {
            self.hidden.set(true);
            let parked = format!("[{}, {}]", quoted(state), quoted(detail));
            self.run(
                "UPDATE agy_terminals SET parked=?2 WHERE id=?1",
                [key, &parked],
            )?;
            self.run(
                "UPDATE activity SET state='Needs you',detail=?2 WHERE id=?1",
                [key, TRUST],
            )?;
        } else {
            self.run(
                "UPDATE activity SET state=?2,detail=?3 WHERE id=?1 AND (?4 IS NULL OR session=?4)",
                params![key, state, detail, session],
            )?;
        }
        self.turns().shown(key, self.now)
    }

    /// Whether the terminal is still in this turn of the agy process. Python could not count the turns that waited with
    /// this, so then the time says it.
    fn agy_turn(&self, key: &str, launch: &str, turns: i64) -> Result<bool> {
        let any = self.made.is_some() && self.event.is_some();
        Ok(self.is(
            "SELECT 1 FROM agy_terminals WHERE id=?1 AND launch=?2 AND (turns=?3 OR ?4)",
            params![key, launch, turns, any],
        )? && !(any && self.turns().late(key)?))
    }
}

/// A text field of an event, as Python would store it. What is no text is nothing.
fn text<'a>(event: &'a Value, name: &str) -> Option<&'a str> {
    event.get(name)?.as_str()
}

/// A text as Python's `json.dumps` writes it, in ASCII.
fn quoted(text: &str) -> String {
    let text = Value::from(text).to_string();
    let mut units = [0; 2];
    text.chars().fold(String::new(), |mut out, c| {
        if c <= '~' {
            out.push(c);
        } else {
            for unit in c.encode_utf16(&mut units) {
                out += &format!("\\u{unit:04x}");
            }
        }
        out
    })
}

fn subagent(event: &Value) -> Option<&str> {
    text(event, "agent_id").filter(|agent| !agent.is_empty())
}

impl Command {
    /// Whether this only writes what the hook's event says by itself (`owner::tells`).
    pub(crate) fn repeats_the_event(&self) -> bool {
        matches!(
            self,
            Command::ClaudeTool { .. } | Command::ClaudeState { decided: false, .. }
        )
    }

    /// For a command whose change of the rows is an event of its own in the log: what Python calls the writer there, and
    /// the terminals. `event_log.change` in activity_writes.py.
    pub(crate) fn recorded(&self) -> Option<(&'static str, Vec<&str>)> {
        use Command::*;
        let (source, key) = match self {
            RemoveTerminal { key } => ("add-terminal", key),
            OpenTerminal { key, .. } => ("open-terminal", key),
            ToShell { key } => ("exit-terminal", key),
            Vanished { rows } => {
                let keys = rows.iter().map(|(key, ..)| key.as_str()).collect();
                return Some(("vanished", keys));
            }
            OpenReviewer { key, .. } => ("review-terminal", key),
            Reviewing { key, .. } => ("manager", key),
            LinearReply { key, .. } => ("linear-reply", key),
            CodexThread { key, .. }
            | CodexState { key, .. }
            | CodexEmpty { key }
            | CodexWaiting { key, .. } => ("codex", key),
            OpencodeStarted { key, .. } => ("opencode", key),
            AgyStarted { key, .. }
            | AgyAsks { key, .. }
            | AgyAnswered { key }
            | AgyCanceled { key, .. } => ("agy", key),
            _ => return None,
        };
        Some((source, vec![key]))
    }

    /// The answer is what Python's command returns.
    pub(crate) fn run(&self, w: &Write) -> Result<Value> {
        use Command::*;
        match self {
            LogEvent { id, line } => log::finish(w, id, line)?,
            Register {
                key,
                stream,
                provider,
                title,
            } => {
                w.run(
                    "INSERT OR IGNORE INTO workstream_terminals VALUES (?1,?2,?3,?4)",
                    [key, stream, provider, title],
                )?;
            }
            AddTerminal {
                key,
                stream,
                provider,
                name,
            } => {
                let count: i64 = w.change.query_row(
                    "SELECT count(*) FROM workstream_terminals WHERE stream=?1 AND provider=?2",
                    [stream, provider],
                    |row| row.get(0),
                )?;
                let title = match count {
                    0 => name.clone(),
                    _ => format!("{name} {}", count + 1),
                };
                w.run(
                    "INSERT INTO workstream_terminals VALUES (?1,?2,?3,?4)",
                    [key, stream, provider, &title],
                )?;
            }
            RemoveTerminal { key } => {
                w.run("DELETE FROM workstream_terminals WHERE id=?1", [key])?;
                w.run("DELETE FROM activity WHERE id=?1", [key])?;
            }
            OpenTerminal {
                key,
                detail,
                session,
                transcript,
                keep,
            } => {
                let sql = if *keep {
                    "INSERT OR IGNORE INTO activity VALUES (?1,?2,'Ready',?3,?4)"
                } else {
                    "INSERT OR REPLACE INTO activity VALUES (?1,?2,'Ready',?3,?4)"
                };
                w.run(sql, params![key, session, detail, transcript])?;
                w.turns().turn(key, false)?;
                w.turns().began(key, w.now)?;
            }
            CloseTerminal { key } => {
                let closed = w.run("INSERT OR IGNORE INTO closed_terminals VALUES (?1)", [key])?;
                return Ok(json!(closed > 0));
            }
            ReopenTerminal { key } => {
                w.run("DELETE FROM closed_terminals WHERE id=?1", [key])?;
            }
            ToShell { key } => {
                if w.is("SELECT 1 FROM closed_terminals WHERE id=?1", [key])? {
                    return Ok(json!(false));
                }
                w.run(
                    "UPDATE workstream_terminals SET provider='shell',title='Terminal' WHERE id=?1",
                    [key],
                )?;
                w.run(
                    "UPDATE activity SET session=NULL,state='Ready',detail='Shell is ready.' WHERE id=?1",
                    [key],
                )?;
                w.turns().turn(key, false)?;
                w.turns().began(key, w.now)?;
                return Ok(json!(true));
            }
            Vanished { rows } => {
                for (key, session, transcript) in rows {
                    w.run(
                        "UPDATE activity SET state='Offline',detail='Terminal is no longer registered.'
                         WHERE id=?1 AND session IS ?2 AND transcript IS ?3 AND state='Working'
                           AND (id NOT IN (SELECT id FROM workstream_terminals)
                                OR id IN (SELECT id FROM closed_terminals))",
                        params![key, session, transcript],
                    )?;
                }
            }
            OpenReviewer {
                key,
                stream,
                provider,
                name,
            } => {
                w.run(
                    "INSERT OR IGNORE INTO workstream_terminals VALUES (?1,?2,?3,?4)",
                    [key, stream, provider, name],
                )?;
                w.run(
                    "INSERT OR REPLACE INTO activity VALUES (?1,NULL,'Working',?2,NULL)",
                    [key, &format!("{name} is reviewing.")],
                )?;
            }
            Reviewing { key, session, line } => {
                if w.turns().late(key)? {
                    return Ok(Value::Null);
                }
                let shown = w.run(
                    "UPDATE activity SET state='Working',detail=?3 WHERE id=?1 AND session=?2",
                    [key, session, line],
                )?;
                if shown > 0 {
                    w.remember(key, line, Some(Reason::Reviewing))?;
                    w.turns().shown(key, w.now)?;
                }
            }
            LinearReply { key, ask } => {
                let shown = w.run(
                    "UPDATE activity SET state='Review',detail='Linear reply received.'
                     WHERE id=?1 AND state='Needs you'
                       AND EXISTS (SELECT 1 FROM linear_stopped_questions s JOIN linear_questions q ON q.ask=s.ask
                                   WHERE s.ask=?2 AND s.session=activity.session AND s.detail=activity.detail
                                     AND q.reply IS NOT NULL)",
                    params![key, ask],
                )?;
                if shown > 0 {
                    w.turns().shown(key, w.now)?;
                }
            }
            ClaudeTool {
                key,
                session,
                event,
                phrase,
            } => return claude_tool(w, key, session, event, phrase.as_deref()),
            ClaudeState {
                key,
                session,
                event,
                state,
                detail,
                decided,
            } => claude_state(w, key, session, event, (state, detail), *decided)?,
            Subagent {
                key,
                session,
                event,
            } => follow_subagent(w, key, session, event)?,
            AgentSession {
                key,
                session,
                transcript,
            } => {
                w.run(
                    "INSERT OR IGNORE INTO agent_sessions VALUES (?1,?2,?3)",
                    params![key, session, transcript],
                )?;
                w.run(
                    "UPDATE agent_sessions SET transcript=?3 WHERE stream=?1 AND session=?2 AND transcript!=?3",
                    params![key, session, transcript],
                )?;
            }
            CodexThread { key, thread } => {
                w.run("UPDATE activity SET session=?2 WHERE id=?1", [key, thread])?;
            }
            CodexState {
                key,
                thread,
                state,
                detail,
                error,
            } => {
                w.run(
                    "UPDATE activity SET session=?2,state=?3,detail=?4 WHERE id=?1",
                    [key, thread, state, detail],
                )?;
                if *error {
                    w.error(key, detail)?;
                }
            }
            CodexEmpty { key } => {
                w.run(
                    "UPDATE activity SET state='Ready',detail='Codex is ready for a prompt.' WHERE id=?1",
                    [key],
                )?;
            }
            CodexWaiting { key, detail } => {
                w.run(
                    "UPDATE activity SET detail=?2 WHERE id=?1 AND state='Ready'",
                    [key, detail],
                )?;
            }
            CodexChild {
                key,
                child,
                title,
                role,
                state,
            } => {
                w.run(
                    "INSERT OR REPLACE INTO codex_children VALUES (?1,?2,?3,?4,?5)",
                    [key, child, title, role, state],
                )?;
            }
            CodexChildrenGone { key, children } => {
                for child in children {
                    w.run(
                        "UPDATE codex_children SET state='Offline' WHERE stream=?1 AND id=?2",
                        [key, child],
                    )?;
                }
            }
            OpencodeStarted {
                key,
                session,
                state,
            } => {
                w.run(
                    "INSERT OR REPLACE INTO activity VALUES (?1,?2,?3,'Opening OpenCode.',NULL)",
                    [key, session, state],
                )?;
            }
            OpencodeState {
                key,
                session,
                launch,
                state,
                detail,
                failed,
            } => {
                let runs = w.is(
                    "SELECT 1 FROM activity a JOIN workstream_terminals t ON a.id=t.id
                     WHERE a.id=?1 AND a.session=?2 AND t.provider='opencode'
                       AND EXISTS (SELECT 1 FROM manager_settings WHERE key='opencode_launch:' || a.id AND value=?3)
                       AND NOT EXISTS (SELECT 1 FROM closed_terminals WHERE id=a.id)",
                    [key, session, launch],
                )?;
                if !runs {
                    return Ok(json!(false));
                }
                if w.turns().late(key)? {
                    return Ok(json!(true));
                }
                w.run(
                    "UPDATE activity SET state=?3,detail=?4 WHERE id=?1 AND session=?2",
                    [key, session, state, detail],
                )?;
                w.turns().shown(key, w.now)?;
                w.remember(key, detail, None)?;
                if *failed {
                    w.error(key, detail)?;
                }
                return Ok(json!(true));
            }
            AgyStarted {
                key,
                launch,
                folder,
                trusted,
            } => {
                w.run(
                    "INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder,started,parked)
                     VALUES (?1,?2,NULL,0,?3,NULL,NULL)",
                    [key, launch, folder],
                )?;
                w.agy_show(key, AGY_READY, *trusted, None)?;
            }
            AgyPid { key, launch, pid } => {
                w.run(
                    "UPDATE agy_terminals SET pid=?3 WHERE id=?1 AND launch=?2",
                    params![key, launch, pid],
                )?;
            }
            AgyFolder { key, folder } => {
                w.run(
                    "UPDATE agy_terminals SET folder=?2 WHERE id=?1 AND folder IS NULL",
                    [key, folder],
                )?;
            }
            AgyEvent {
                key,
                launch,
                pid,
                event,
                tool,
                held,
                trusted,
            } => {
                let turns: Option<(i64, Option<i64>)> = w
                    .change
                    .prepare_cached(
                        "SELECT l.turns,l.pid FROM workstream_terminals w JOIN agy_terminals l ON l.id=w.id
                         WHERE w.id=?1 AND w.provider='agy' AND l.launch=?2",
                    )?
                    .query_row([key, launch], |row| Ok((row.get(0)?, row.get(1)?)))
                    .optional()?;
                // Only the process that was started counts: a nested agy inherits the launch token.
                let Some((turns, _)) =
                    turns.filter(|(_, known)| known.is_none_or(|known| known == *pid))
                else {
                    return Ok(Value::Null);
                };
                if w.turns().late(key)? {
                    return Ok(json!(turns));
                }
                agy_event(
                    w,
                    key,
                    event,
                    tool.as_deref().unwrap_or_default(),
                    held.as_deref(),
                    *trusted,
                )?;
                return Ok(json!(turns));
            }
            AgyChecking {
                key,
                launch,
                turns,
                state,
                detail,
                trusted,
            } => {
                if w.agy_turn(key, launch, *turns)? {
                    w.agy_show(key, (state, detail), *trusted, None)?;
                }
            }
            AgyStopped {
                key,
                launch,
                turns,
                conversation,
                state,
                detail,
                trusted,
            } => {
                if !w.agy_turn(key, launch, *turns)? {
                    return Ok(json!(false));
                }
                w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
                w.agy_show(key, (state, detail), *trusted, Some(conversation))?;
                if state == State::NeedsYou.word() {
                    w.error(key, detail)?;
                }
                return Ok(json!(true));
            }
            AgyAsks { key, state, detail } => w.agy_show(key, (state, detail), false, None)?,
            AgyAnswered { key } => {
                let parked: Option<Option<String>> = w
                    .change
                    .query_row(
                        "SELECT parked FROM agy_terminals WHERE id=?1",
                        [key],
                        |row| row.get(0),
                    )
                    .optional()?;
                w.run("UPDATE agy_terminals SET parked=NULL WHERE id=?1", [key])?;
                let parked: Option<(String, String)> =
                    (parked.flatten()).and_then(|text| serde_json::from_str(&text).ok());
                let (state, detail) = match &parked {
                    Some((state, detail)) => (state.as_str(), detail.as_str()),
                    None => AGY_READY,
                };
                w.run(
                    "UPDATE activity SET state=?2,detail=?3 WHERE id=?1 AND state='Needs you' AND detail=?4",
                    [key, state, detail, TRUST],
                )?;
            }
            AgyCanceled { key, launch, turns } => {
                if w.agy_turn(key, launch, *turns)?
                    && w.run(
                        "UPDATE activity SET state='Ready',detail='Turn interrupted.' WHERE id=?1
                         AND state IN ('Working','Needs you')",
                        [key],
                    )? > 0
                {
                    w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
                }
            }
        }
        Ok(Value::Null)
    }
}

fn claude_tool(
    w: &Write,
    key: &str,
    session: &str,
    event: &Value,
    phrase: Option<&str>,
) -> Result<Value> {
    if !w.is(
        "SELECT 1 FROM activity WHERE id=?1 AND session=?2",
        [key, session],
    )? {
        return Ok(json!(false));
    }
    let before = rows(w.change, key, None)?;
    let over = w.turns().over(key, event)?;
    if text(event, "hook_event_name") == Some("UserPromptSubmit") && subagent(event).is_none() {
        w.turns().prompted(key, event, &before, over)?;
    }
    if over && interrupted(event) && subagent(event).is_none() {
        w.turns().ended(key, w.event.unwrap_or(w.now))?;
        if w.turns().stops_allowed(key, event)? {
            w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
            w.run(
                "UPDATE activity SET state=?2,detail=?3 WHERE id=?1",
                [key, State::Working.word(), WORKING],
            )?;
            w.turns().shown(key, w.now)?;
        }
    }
    if !over && !compacted(&before, event) {
        match text(event, "hook_event_name").unwrap_or_default() {
            "PreToolUse" => {
                w.run(
                    "INSERT OR REPLACE INTO manager_tools VALUES (?1,?2,?3,?4)",
                    params![key, session, phrase, w.now],
                )?;
                if goes_on(&before, event) {
                    w.run(
                        "UPDATE activity SET state=?2,detail=?3 WHERE id=?1",
                        [key, State::Working.word(), WORKING],
                    )?;
                    w.turns().shown(key, w.now)?;
                }
            }
            name @ ("Stop" | "StopFailure" | "SessionStart" | "UserPromptSubmit")
                if subagent(event).is_none() =>
            {
                w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
                if name == "UserPromptSubmit" {
                    w.turns().turn(key, in_turn(&before))?;
                    w.turns().began(key, w.event.unwrap_or(w.now))?;
                }
            }
            _ if interrupted(event) && subagent(event).is_none() => {
                w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
                w.turns().turn(key, false)?;
                w.turns().began(key, w.event.unwrap_or(w.now))?;
                (w.turns()).interrupted(key, event, w.event.unwrap_or(w.now))?;
            }
            _ => {}
        }
    }
    Ok(json!(true))
}

fn claude_state(
    w: &Write,
    key: &str,
    session: &str,
    event: &Value,
    (state, detail): (&str, &str),
    decided: bool,
) -> Result<()> {
    if w.turns().over(key, event)? || compacted(&rows(w.change, key, None)?, event) {
        return Ok(());
    }
    let name = text(event, "hook_event_name").ok_or("The event has no name.")?;
    if name == "Notification" {
        // Meridian is still judging the prompt that this one is about.
        let shown: Option<(Option<String>, Option<String>)> = w
            .change
            .prepare_cached(
                "SELECT a.detail,r.reason FROM activity a
                 LEFT JOIN activity_reasons r ON r.id=a.id AND r.detail=coalesce(a.detail,'')
                 WHERE a.id=?1 AND a.session=?2",
            )?
            .query_row([key, session], |row| Ok((row.get(0)?, row.get(1)?)))
            .optional()?;
        let (detail, why) = shown.unwrap_or_default();
        let detail = detail.unwrap_or_default();
        if why.map_or_else(
            || REVIEWING.iter().any(|start| detail.starts_with(start)),
            |why| why == Reason::Reviewing.word(),
        ) {
            return Ok(());
        }
    }
    let written = match detail.char_indices().nth(2000) {
        Some((end, _)) if name != "Stop" => &detail[..end],
        _ => detail,
    };
    let reviewed = matches!(
        rows(w.change, key, None)?,
        Rows { activity: Some(row), reason: Some((detail, Reason::Reviewing)), .. }
            if row.detail.as_deref() == Some(detail.as_str())
    );
    let shown = w.run(
        "UPDATE activity SET state=?3,detail=?4,transcript=coalesce(?5,transcript) WHERE id=?1 AND session=?2",
        params![
            key,
            session,
            state,
            written,
            text(event, "transcript_path")
        ],
    )?;
    if shown == 0 {
        return Ok(());
    }
    let why = match (name, text(event, "notification_type")) {
        _ if decided || state != State::NeedsYou.word() => None,
        ("PermissionRequest", _) | ("Notification", Some("permission_prompt")) => {
            Some(Reason::Permission)
        }
        ("PreToolUse", _) | ("Notification", Some("elicitation_dialog")) => Some(Reason::Question),
        ("StopFailure", _) => Some(Reason::Error),
        _ => None,
    };
    w.remember(key, written, why)?;
    if name == "StopFailure" {
        w.error(key, written)?;
    }
    // Another hook may have run since `claude_tool`, for which this one was late.
    if interrupted(event) && subagent(event).is_none() && ended(&rows(w.change, key, None)?) {
        (w.turns()).interrupted(key, event, w.event.unwrap_or(w.now))?;
    }
    if state == State::NeedsYou.word() && matches!(name, "PermissionRequest" | "PreToolUse") {
        // Claude opens a permission prompt beside the hook, but a question when the hook ends, which may have waited for
        // the manager.
        let waited = reviewed && name == "PreToolUse";
        let opened = w.event.filter(|_| !waited).unwrap_or(w.now);
        w.turns().asked(key, opened, written)?;
    }
    if name == "UserPromptSubmit" || interrupted(event) {
        w.turns().began(key, w.event.unwrap_or(w.now))?;
    }
    w.turns().shown(key, w.now)
}

fn follow_subagent(w: &Write, key: &str, session: &str, event: &Value) -> Result<()> {
    let Some(agent) = subagent(event) else {
        return Ok(());
    };
    let name = text(event, "hook_event_name").ok_or("The event has no name.")?;
    let state = match name {
        "SubagentStart" | "PostToolUse" | "PostToolUseFailure" => State::Working,
        "SubagentStop" => State::Finished,
        "PermissionRequest" | "PreToolUse" => State::NeedsYou,
        _ => return Ok(()),
    };
    w.run(
        "INSERT INTO agents VALUES (?1,?2,?3,?4,?5,?6,?7) ON CONFLICT(stream,session,agent)
         DO UPDATE SET role=coalesce(excluded.role,agents.role),
         state=CASE WHEN agents.state='Finished' AND excluded.state!='Finished' AND ?8!='SubagentStart'
                    THEN agents.state ELSE excluded.state END,
         path=coalesce(excluded.path,agents.path),result=coalesce(excluded.result,agents.result)",
        params![
            key,
            session,
            agent,
            text(event, "agent_type"),
            state.word(),
            text(event, "agent_transcript_path"),
            text(event, "last_assistant_message"),
            name
        ],
    )?;
    Ok(())
}

fn agy_event(
    w: &Write,
    key: &str,
    event: &Value,
    tool: &str,
    held: Option<&str>,
    trusted: bool,
) -> Result<()> {
    let conversation =
        text(event, "conversationId").ok_or("The event belongs to no conversation.")?;
    w.run(
        "UPDATE activity SET session=?2,transcript=coalesce(?3,transcript) WHERE id=?1",
        params![key, conversation, text(event, "transcriptPath")],
    )?;
    let working = |detail: &str| w.agy_show(key, ("Working", detail), trusted, None);
    match text(event, "hookEventName").unwrap_or_default() {
        "SessionStart" => w.agy_show(key, AGY_READY, trusted, None),
        "PreToolUse" => {
            w.run(
                "INSERT OR REPLACE INTO manager_tools VALUES (?1,?2,?3,?4)",
                params![key, conversation, tool, w.now],
            )?;
            match held.filter(|held| !held.is_empty()) {
                Some(held) => w.agy_show(key, ("Needs you", held), trusted, None),
                None => working(&format!("Antigravity: {tool}")),
            }
        }
        "PostToolUse" => working(CONTINUING),
        "PreInvocation" if event.get("invocationNum").and_then(Value::as_f64) != Some(0.0) => {
            // The model runs again, so a held command was answered.
            if w.is(
                "SELECT 1 FROM activity WHERE id=?1 AND state='Needs you' AND detail<>?2",
                [key, TRUST],
            )? {
                working(CONTINUING)?;
            }
            Ok(())
        }
        "PreInvocation" => {
            w.run("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
            working("Antigravity is working on your request.")?;
            w.run(
                "UPDATE agy_terminals SET turns=turns+1,started=?2 WHERE id=?1",
                params![key, w.now],
            )?;
            w.turns().began(key, w.event.unwrap_or(w.now))
        }
        _ => Ok(()),
    }
}
