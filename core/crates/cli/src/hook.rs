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
//! Without an answer in time, an event that never has one is kept in the spool under the same id, so a core that did
//! take it can tell, and Python answers every other event as it did before the core.

use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::{self, BufRead, BufReader, Read, Seek, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use std::{env, fs, process};

use meridian_proto::{Decision, Line, Provider};
use serde::Serialize;
use serde_json::{Map, Value};

use crate::gates::{self, Unknown, Verdict};
use crate::{home, spool};

/// How long the core may take to answer.
const ANSWER_WAIT: Duration = Duration::from_secs(2);
/// The same for a held call, and how long it then waits for Python to write the terminal's state. Claude asks the owner
/// only when this process ends, so both together stay under ANSWER_WAIT; Python finishes on its own if it needs longer.
const HELD_WAIT: Duration = Duration::from_secs(1);
const ANSWER_LIMIT: u64 = 16 * 1024 * 1024;
/// The interpreter the app runs the bridge with.
const PYTHON: &str = "/usr/bin/python3";
/// What the reducer reads: `event_log.CLAUDE`. Of `tool_input` only `told_input`.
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
];
/// The events Python only records: it never prints an answer to them, and nothing but the terminal's rows and a
/// checkpoint follows from them. PostToolUseFailure is not one: it takes back a one-off approval.
const NEVER_ANSWERED: &[&str] = &[
    "Notification",
    "StopFailure",
    "SubagentStart",
    "SubagentStop",
];

#[derive(Serialize)]
struct Message<'a> {
    id: &'a str,
    hook: Line,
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
        return unanswered(None);
    }
    // Python also reads what serde does not, such as half a surrogate pair.
    let event = match serde_json::from_slice(&call.stdin) {
        Ok(Value::Object(event)) => event,
        _ => return call.python(None),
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
            return self.python(Some(&name));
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
        let decision = match verdict {
            Verdict::Python => return self.python(Some(&name)),
            Verdict::Refuse(output) => {
                print(&output);
                return 0;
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
        if event.get("session_id").and_then(Value::as_str) != Some(session) {
            return 0;
        }
        let Some(home) = home else {
            return if held {
                self.record()
            } else {
                self.python(Some(&name))
            };
        };
        let id = id();
        let message = message(&id, key, session, event, decision);
        let wait = if held { HELD_WAIT } else { ANSWER_WAIT };
        match ask(home.join("core.sock"), message.clone(), wait) {
            Answer::Done(_) if held => 0,
            _ if held => self.record(),
            Answer::Done(output) => {
                if !output.is_null() && (!only_owner || only_adds_context(&output)) {
                    print(&output);
                }
                0
            }
            Answer::Nobody
                if NEVER_ANSWERED.contains(&name.as_str())
                    && spool::save(&home, &id, &message).is_ok() =>
            {
                0
            }
            _ => self.python(Some(&name)),
        }
    }

    /// Become `streams.py hook` with the same arguments and stdin: its output, exit status and signals are Claude's.
    fn python(&self, name: Option<&str>) -> i32 {
        if let Ok(mut bridge) = self.bridge() {
            let _ = bridge.exec();
        }
        unanswered(name)
    }

    /// Let Python write what the owner has already been asked. Its own answer is the same one, and is dropped.
    fn record(&self) -> i32 {
        let child = self
            .bridge()
            .and_then(|mut bridge| bridge.stdout(Stdio::null()).stderr(Stdio::null()).spawn());
        if let Ok(mut child) = child {
            let end = Instant::now() + HELD_WAIT;
            while matches!(child.try_wait(), Ok(None)) && Instant::now() < end {
                thread::sleep(Duration::from_millis(5));
            }
        }
        0 // Claude reads the answer only from a hook that succeeds.
    }

    fn bridge(&self) -> io::Result<Command> {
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

/// Neither the gates nor Python could judge this event. A tool call, or what may be one, waits for the owner.
fn unanswered(name: Option<&str>) -> i32 {
    if name.is_none_or(|name| name == "PreToolUse")
        && let Some(output) = gates::unjudged().output
    {
        print(&output);
        return 0;
    }
    eprintln!("Meridian could not run its bridge for this event.");
    1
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

fn message(
    id: &str,
    key: &str,
    session: &str,
    mut event: Map<String, Value>,
    decision: Option<Decision>,
) -> Vec<u8> {
    event.retain(|name, _| FIELDS.contains(&name.as_str()));
    if let Some(input) = event.get_mut("tool_input") {
        *input = told_input(input);
    }
    let line = Line {
        version: 1,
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
    };
    // Writing plain values to memory cannot fail; an empty message would only go unanswered.
    let mut message = serde_json::to_vec(&Message { id, hook: line }).unwrap_or_default();
    message.push(b'\n');
    message
}

/// Give the core the event. On a thread of its own, because connecting and writing can also hang: the process ends or
/// becomes Python without waiting for it.
fn ask(socket: PathBuf, message: Vec<u8>, wait: Duration) -> Answer {
    let (send, receive) = mpsc::channel();
    let started = thread::Builder::new().spawn(move || {
        let _ = send.send(exchange(&socket, &message));
    });
    match started.map(|_| receive.recv_timeout(wait)) {
        Ok(Ok(Ok(answer))) => answer,
        _ => Answer::Nobody,
    }
}

fn exchange(socket: &Path, message: &[u8]) -> io::Result<Answer> {
    let mut stream = UnixStream::connect(socket)?;
    stream.write_all(&[b"{\"hello\":1}\n", message].concat())?;
    let mut lines = BufReader::new(stream.take(ANSWER_LIMIT));
    if line(&mut lines)?.get("hello").and_then(Value::as_u64) != Some(1) {
        return Ok(Answer::Nobody);
    }
    let answer = line(&mut lines)?;
    Ok(match (answer.get("done"), answer.get("python")) {
        (Some(output @ (Value::Null | Value::Object(_))), None) => Answer::Done(output.clone()),
        (None, Some(Value::Bool(true))) => Answer::Python,
        _ => Answer::Nobody,
    })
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
