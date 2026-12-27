//! `meridian hook KEY SESSION [question]`: answers one Claude hook event as `streams.py hook` does.
//!
//! The owner's gates are judged first, here, and their answer is printed before anything else can fail. Then the event
//! goes to the core. The conversation is JSON lines, each side starting with `{"hello":1}`:
//!
//! ```text
//! hook: {"id":"<time>-<pid>","hook":<Line>}
//! core: {"done":<output or null>}    the event is stored; print the output
//!       {"python":true}              Python answers this one
//! ```
//!
//! While the app is closed no core runs, and this process answers itself as one (`server::once`).
//!
//! The core may take one second of a hook, Python's part included. Without an answer in time, an event that the core
//! settles alone is kept in the spool under the same id, so a core that did take it can tell. Python answers every other
//! event. It is told the event's id and time and how long it may still wait (`activity_writes.handling`), and what it
//! wants to write goes to the core or the spool. The event itself is left in the spool too, for the log alone, so that it
//! has its line there whatever becomes of Python. A call that the gates refuse is sent for the log as well. A tool call
//! for which Python gives no answer waits for the owner.

use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::{self, BufRead, BufReader, Read, Seek, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::net::UnixStream;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use std::{env, fs, process};

use meridian_core::owner::{note, settles};
use meridian_core::{log, server};
use meridian_proto::{Decision, Line, Provider};
use serde::Serialize;
use serde_json::{Map, Value};

use crate::gates::{self, Unknown, Verdict};
use crate::{home, queue, spool};

/// How long a hook waits for the core, all of its requests together. After the first silence it waits no more.
const ANSWER_WAIT: Duration = Duration::from_secs(1);
/// Between two looks for a core that is just starting, or a hook that stands in for one.
const LOOK: Duration = Duration::from_millis(10);
/// How long a held call waits for Python to write the terminal's state, where Python owns the tables. Claude asks the
/// owner only when this process ends; Python finishes on its own if it needs longer.
const HELD_WAIT: Duration = Duration::from_secs(1);
const ANSWER_LIMIT: u64 = 16 * 1024 * 1024;
/// The last line of a bridge that has come to its end, when it is asked for it. Claude does not see it.
const JUDGED: &[u8] = b"{\"judged\":true}\n";
/// The interpreter the app runs the bridge with.
const PYTHON: &str = "/usr/bin/python3";
/// What the reducer reads: `event_log.CLAUDE`, without `queue` and `notice`, which `about_queue` and `line_of` add. Of
/// `tool_input` only `told_input`.
const FIELDS: &[&str] = &[
    "hook_event_name",
    "session_id",
    "agent_id",
    "agent_type",
    "tool_name",
    "tool_input",
    "message",
    "notification_type",
    "error_details",
    "last_assistant_message",
    "transcript_path",
    "agent_transcript_path",
    "reason",
    "source",
    "prompt_id",
];

/// The words that a SessionStart's `source` may be: `event_log.SOURCES`. Any other is left out.
const SOURCES: [&str; 4] = ["startup", "resume", "clear", "compact"];

#[derive(Serialize)]
struct Message<'a> {
    id: &'a str,
    hook: &'a Line,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    python: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    refused: bool,
    #[serde(skip_serializing_if = "Clone::clone")]
    log: bool,
}

/// The event as the core knows it, for Python to go on with.
struct Known {
    home: PathBuf,
    id: String,
    time: f64,
    /// How long the hook may still wait for the core.
    left: Duration,
    message: Vec<u8>,
    /// The same for the log alone, because Python handles the event.
    logged: Vec<u8>,
}

impl Known {
    fn keep(&self) -> bool {
        spool::save(&self.home, &self.id, &self.message).is_ok()
    }

    fn keep_for_the_log(&self) {
        let _ = spool::save(&self.home, &self.id, &self.logged);
    }
}

enum Answer {
    Done(Value),
    Python,
    /// No core, or one that is silent, ends early or speaks another version.
    Nobody,
}

/// The call as Claude made it, kept as it came so that Python can be given the same.
struct Call {
    args: Vec<OsString>,
    stdin: Vec<u8>,
}

/// Handle the event on stdin. Returns the exit status, unless Python takes this process over.
pub fn run(args: Vec<OsString>) -> i32 {
    if !(2..=3).contains(&args.len()) {
        eprintln!("Use meridian hook KEY SESSION [question].");
        return 1;
    }
    let mut stdin = Vec::new();
    let read = io::stdin().lock().read_to_end(&mut stdin);
    let call = Call { args, stdin };
    if read.is_err() {
        return call.decide(None);
    }
    // Python also reads what serde does not, such as half a surrogate pair.
    let event = match serde_json::from_slice(&call.stdin) {
        Ok(Value::Object(event)) => event,
        _ => return call.python(None, None),
    };
    call.handle(event)
}

impl Call {
    fn handle(&self, event: Map<String, Value>) -> i32 {
        let name = event
            .get("hook_event_name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let (Some(key), Some(session)) = (self.args[0].to_str(), self.args[1].to_str()) else {
            return self.python(Some(&name), None);
        };
        let marked = self.args.get(2).is_some_and(|mode| mode == "question");
        let home = home::find();
        let judged = catch_unwind(AssertUnwindSafe(|| {
            gates::judge(&event, marked, || {
                home::question(home.as_deref().ok_or(Unknown::NotReady)?, key)
            })
        }));
        // A gate that broke down holds the call like one that failed.
        let verdict = judged.unwrap_or_else(|_| match name.as_str() {
            "PreToolUse" => Verdict::Hold(gates::unjudged()),
            _ => Verdict::Python,
        });
        let mut refused = false;
        let decision = match verdict {
            Verdict::Python => return self.python(Some(&name), None),
            Verdict::Refuse(output) => {
                print(&output);
                refused = true;
                Some(Decision {
                    output: Some(output),
                    ..Decision::default()
                })
            }
            Verdict::Open => None,
            Verdict::Owner => Some(Decision::default()),
            Verdict::Hold(decision) => {
                if let Some(output) = &decision.output {
                    print(output);
                }
                Some(decision)
            }
        };
        let held = decision
            .as_ref()
            .is_some_and(|decision| decision.output.is_some());
        let only_owner = decision.is_some();
        // After /clear the gates still hold, but the event is not this terminal's.
        if !refused && event.get("session_id").and_then(Value::as_str) != Some(session) {
            return 0;
        }
        let Some(home) = home else {
            return if held {
                self.record(None)
            } else {
                self.python(Some(&name), None)
            };
        };
        let id = id();
        let mut line = line_of(key, session, event, decision);
        about_queue(&home, &mut line);
        let started = Instant::now();
        let settled = settles(&line);
        let mut known = Known {
            message: message(&id, &line, false, refused),
            logged: message(&id, &line, true, false),
            time: line.time,
            left: ANSWER_WAIT,
            home,
            id,
        };
        let answer = ask(known.home.clone(), known.message.clone(), ANSWER_WAIT);
        known.left = match answer {
            Answer::Nobody => Duration::ZERO,
            _ => ANSWER_WAIT.saturating_sub(started.elapsed()),
        };
        match answer {
            Answer::Done(_) if held => 0,
            Answer::Done(output) => {
                if !output.is_null() && (!only_owner || only_adds_context(&output)) {
                    print(&output);
                }
                0
            }
            Answer::Nobody if settled && known.keep() => 0,
            _ if held => self.record(Some(&known)),
            Answer::Nobody => {
                known.keep_for_the_log();
                self.python(Some(&name), Some(&known))
            }
            Answer::Python => self.python(Some(&name), Some(&known)),
        }
    }

    /// Let `streams.py hook` answer, with the same arguments and stdin.
    fn python(&self, name: Option<&str>, known: Option<&Known>) -> i32 {
        if name.is_none_or(|name| name == "PreToolUse") {
            return self.decide(known);
        }
        // This process becomes it: its output, exit status and signals are Claude's.
        if let Ok(mut bridge) = self.bridge(known) {
            let _ = bridge.exec();
        }
        if known.is_some_and(Known::keep) {
            return 0; // Without what Python would have added to it.
        }
        eprintln!("Meridian could not run its bridge for this event.");
        1
    }

    /// Python's answer to a tool call, or to what may be one. When it fails, whatever the reason, or ends without saying
    /// that it has judged the call (`JUDGED`), the call waits for the owner: Claude would let it pass after an error or
    /// without an answer.
    fn decide(&self, known: Option<&Known>) -> i32 {
        for signal in [libc::SIGTERM, libc::SIGINT, libc::SIGHUP] {
            // SAFETY: the handler only uses atomics and kill, which a handler may.
            unsafe { libc::signal(signal, pass_on as *const () as libc::sighandler_t) };
        }
        let answer = self.bridge(known).and_then(|mut bridge| {
            bridge.env("MERIDIAN_JUDGED", "1");
            let child = bridge.stdout(Stdio::piped()).spawn()?;
            CHILD.store(child.id() as i32, Ordering::SeqCst);
            match STOPPED.load(Ordering::SeqCst) {
                0 => {}
                signal => pass_on(signal), // It came before the child.
            }
            child.wait_with_output()
        });
        CHILD.store(0, Ordering::SeqCst);
        if let Ok(Output { status, stdout, .. }) = &answer
            && status.success()
            && let Some(said) = stdout.strip_suffix(JUDGED)
            && whole(said)
        {
            let _ = io::stdout().lock().write_all(said);
            return 0;
        }
        match answer {
            // Claude has given the call up.
            Ok(Output { status, .. }) if STOPPED.load(Ordering::SeqCst) != 0 => {
                status.code().unwrap_or(128 + status.signal().unwrap_or(0))
            }
            _ => {
                if let Some(output) = gates::unjudged().output {
                    print(&output);
                }
                0
            }
        }
    }

    /// Let Python write what the owner has already been asked. Its own answer is the same one, and is dropped.
    fn record(&self, known: Option<&Known>) -> i32 {
        let child = self
            .bridge(known)
            .and_then(|mut bridge| bridge.stdout(Stdio::null()).stderr(Stdio::null()).spawn());
        if let Ok(mut child) = child {
            let end = Instant::now() + HELD_WAIT;
            while matches!(child.try_wait(), Ok(None)) && Instant::now() < end {
                thread::sleep(Duration::from_millis(5));
            }
        }
        0 // Claude reads the answer only from a hook that succeeds.
    }

    fn bridge(&self, known: Option<&Known>) -> io::Result<Command> {
        let program = env::current_exe()?.canonicalize()?;
        let contents = program.ancestors().nth(2).unwrap_or(Path::new("/"));
        let bridge = contents.join("Resources/streams.py");
        if !bridge.is_file() {
            return Err(io::ErrorKind::NotFound.into());
        }
        let mut command = Command::new(PYTHON);
        command
            .arg(bridge)
            .arg("hook")
            .args(&self.args)
            .stdin(self.replay()?);
        if let Some(Known { id, time, left, .. }) = known {
            let left = left.as_secs_f64();
            command.env("MERIDIAN_HOOK", format!("{id} {time} {left}"));
        }
        Ok(command)
    }

    /// The same stdin again, from a file that has no name any more: a pipe would hold only its first 64 KB.
    fn replay(&self) -> io::Result<fs::File> {
        let path = env::temp_dir().join(format!("meridian-hook-{}", id()));
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&path)?;
        fs::remove_file(&path)?;
        file.write_all(&self.stdin)?;
        file.rewind()?;
        Ok(file)
    }
}

/// Python's process, and the signal that this one got.
static CHILD: AtomicI32 = AtomicI32::new(0);
static STOPPED: AtomicI32 = AtomicI32::new(0);

/// Claude stops a hook by a signal, and Python then takes back what it showed.
extern "C" fn pass_on(signal: libc::c_int) {
    STOPPED.store(signal, Ordering::SeqCst);
    let child = CHILD.load(Ordering::SeqCst);
    if child > 0 {
        // SAFETY: it only sends a signal, to the child that this process still waits for.
        unsafe { libc::kill(child, signal) };
    }
}

/// Whether this is nothing, or lines of JSON.
fn whole(output: &[u8]) -> bool {
    let mut lines = output.split(|&byte| byte == b'\n');
    lines.all(|line| {
        line.trim_ascii().is_empty()
            || serde_json::from_slice::<serde::de::IgnoredAny>(line).is_ok()
    })
}

fn print(output: &Value) {
    let mut stdout = io::stdout().lock();
    // Nobody is left to tell when Claude has closed the pipe.
    let _ = writeln!(stdout, "{output}").and_then(|()| stdout.flush());
}

/// Whether the output decides nothing. An owner's call gets no other answer, whoever gives it.
fn only_adds_context(output: &Value) -> bool {
    let only = |value: &Value, names: &[&str]| {
        value
            .as_object()
            .is_some_and(|fields| fields.keys().all(|name| names.contains(&name.as_str())))
    };
    only(output, &["hookSpecificOutput"])
        && only(
            &output["hookSpecificOutput"],
            &["hookEventName", "additionalContext"],
        )
}

/// `<time>-<pid>`, sorted by time.
fn id() -> String {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    format!(
        "{}.{:06}-{}",
        now.as_secs(),
        now.subsec_micros(),
        process::id()
    )
}

/// What `event_log.told` keeps of a tool's input: what the terminal's "now" line is made of. Commands and file contents
/// can hold passwords, and no state depends on them; an event that needs them goes to Python, which has the original.
fn told_input(input: &Value) -> Value {
    let mut kept = Map::new();
    for name in ["file_path", "path"] {
        if let Some(path) = input.get(name).and_then(Value::as_str)
            && !path.is_empty()
        {
            kept.insert(name.into(), file_name(path).into());
        }
    }
    if let Some(description) = input.get("description").and_then(Value::as_str)
        && !description.is_empty()
    {
        kept.insert("description".into(), description.into());
    }
    Value::Object(kept)
}

/// Python's `Path(path).name`.
fn file_name(path: &str) -> String {
    match Path::new(path).components().next_back() {
        Some(Component::Normal(name)) => name.to_string_lossy().into_owned(),
        Some(Component::ParentDir) => "..".into(),
        _ => String::new(),
    }
}

fn line_of(
    key: &str,
    session: &str,
    mut event: Map<String, Value>,
    decision: Option<Decision>,
) -> Line {
    let notice = queue::notice(event.get("prompt"));
    event.retain(|name, _| FIELDS.contains(&name.as_str()));
    let name = event.get("hook_event_name").and_then(Value::as_str);
    let source = event.get("source").and_then(Value::as_str);
    let notice = notice && name == Some("UserPromptSubmit");
    let interrupt = name == Some("Interrupt");
    let start = name == Some("SessionStart") && source.is_some_and(|word| SOURCES.contains(&word));
    if !interrupt {
        event.remove("reason"); // It can quote a command.
    }
    if !start {
        event.remove("source");
    }
    if let Some(input) = event.get_mut("tool_input") {
        *input = told_input(input);
    }
    if notice {
        event.insert("notice".into(), true.into());
    }
    Line {
        version: log::VERSION,
        time: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64(),
        seconds: None,
        provider: Provider::Claude,
        terminal: key.to_owned(),
        source: None,
        session: Some(session.to_owned()),
        event: Value::Object(event),
        decision,
        handoff: None,
        skipped: None,
        untrusted: false,
        before: None,
        after: None,
        failed: None,
    }
}

/// Put on an Interrupt what the transcript says about the prompts that are noted as queued: `streams.about_queue`.
fn about_queue(home: &Path, line: &mut Line) {
    let word = |name: &str| line.event.get(name).and_then(Value::as_str);
    if word("hook_event_name") != Some("Interrupt")
        || word("session_id") != line.session.as_deref()
        || word("agent_id").is_some_and(|agent| !agent.is_empty())
    {
        return;
    }
    let found = home::queued(home, &line.terminal)
        .and_then(|value| note(&value))
        .zip(word("transcript_path"))
        .and_then(|((since, ..), path)| queue::read(Path::new(path), since, line.time));
    if let Some(found) = found {
        line.event["queue"] = found;
    }
}

fn message(id: &str, line: &Line, python: bool, refused: bool) -> Vec<u8> {
    // Writing plain values to memory cannot fail; an empty message would only go unanswered.
    let mut message = serde_json::to_vec(&Message {
        id,
        hook: line,
        python,
        refused,
        log: log::on(),
    })
    .unwrap_or_default();
    message.push(b'\n');
    message
}

/// Give the core the event. On a thread of its own, because connecting and writing can also hang: the process ends or
/// becomes Python without waiting for it.
fn ask(home: PathBuf, message: Vec<u8>, wait: Duration) -> Answer {
    let (send, receive) = mpsc::channel();
    let started = thread::Builder::new().spawn(move || {
        let _ = send.send(answer(&home, &message).unwrap_or(Answer::Nobody));
    });
    match started.map(|_| receive.recv_timeout(wait)) {
        Ok(Ok(answer)) => answer,
        _ => Answer::Nobody,
    }
}

/// The core's answer, or this process's own when no core runs.
fn answer(home: &Path, message: &[u8]) -> meridian_core::Result<Answer> {
    let request = String::from_utf8_lossy(message);
    loop {
        match exchange(&home.join("core.sock"), message) {
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused
                ) => {}
            other => return Ok(other?),
        }
        if let Some(answer) = server::once(home, &request)? {
            return Ok(known_answer(&answer));
        }
        thread::sleep(LOOK); // Another one is the core for now.
    }
}

fn exchange(socket: &Path, message: &[u8]) -> io::Result<Answer> {
    let mut stream = UnixStream::connect(socket)?;
    stream.write_all(&[b"{\"hello\":1}\n", message].concat())?;
    let mut lines = BufReader::new(stream.take(ANSWER_LIMIT));
    if line(&mut lines)?.get("hello").and_then(Value::as_u64) != Some(1) {
        return Ok(Answer::Nobody);
    }
    Ok(known_answer(&line(&mut lines)?))
}

fn known_answer(answer: &Value) -> Answer {
    match (answer.get("done"), answer.get("python")) {
        (Some(output @ (Value::Null | Value::Object(_))), None) => Answer::Done(output.clone()),
        (None, Some(Value::Bool(true))) => Answer::Python,
        _ => Answer::Nobody,
    }
}

/// One whole line: a core that died while writing has not answered.
fn line(lines: &mut impl BufRead) -> io::Result<Value> {
    let mut line = Vec::new();
    lines.read_until(b'\n', &mut line)?;
    if line.pop() != Some(b'\n') {
        return Err(io::ErrorKind::UnexpectedEof.into());
    }
    Ok(serde_json::from_slice(&line)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use serde_json::json;

    #[test]
    fn only_an_interrupt_of_the_terminals_session_reads_the_transcript() {
        let home = env::temp_dir().join(format!("meridian-about-queue-{}", process::id()));
        fs::create_dir_all(&home).unwrap();
        let db = Connection::open(home.join("activity.sqlite")).unwrap();
        db.execute_batch(
            "CREATE TABLE manager_settings (key TEXT PRIMARY KEY, value TEXT);
             INSERT INTO manager_settings VALUES ('claude_queued:t-1','1.0 1 1.0');",
        )
        .unwrap();
        let path = home.join("transcript.jsonl");
        fs::write(&path, "").unwrap();
        for (session, name, agent, read) in [
            ("s", "Interrupt", "", true),
            ("another", "Interrupt", "", false),
            ("s", "Interrupt", "a1", false),
            ("s", "Stop", "", false),
        ] {
            let event = json!({"hook_event_name": name, "session_id": session, "agent_id": agent, "transcript_path": path});
            let Value::Object(event) = event else {
                unreachable!()
            };
            let mut line = line_of("t-1", "s", event, None);
            about_queue(&home, &mut line);
            assert_eq!(line.event.get("queue").is_some(), read, "{}", line.event);
        }
        fs::remove_dir_all(&home).unwrap();
    }
}
