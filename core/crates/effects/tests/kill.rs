//! Every kind of outside action, killed at every point and finished by `resume`, against a fake gh, a fake Linear on a
//! local port and a fake terminal. Nothing may happen twice there, and nothing may be called done that is not.

use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use meridian_effects::Effects;
use rusqlite::Connection;
use serde_json::{Value, json};

const KINDS: [&str; 5] = [
    "github-merge",
    "github-pull-create",
    "github-pull-close",
    "linear-comment",
    "linear-attachment",
];

/// Made up, and in no other program's arguments, such as those of a shell that wrote this file.
fn key() -> String {
    format!("lin_api_{}_made_up", std::process::id())
}

/// Kills its caller before or after it acts, and in the first case acts later, when its caller is long dead.
const GH: &str = r#"#!/bin/sh
cd "$FAKE" || exit 9
base= state=open limit=30 json= last=
for arg; do case "$last" in --base) base=$arg;; --state) state=$arg;; --limit) limit=$arg;; --json) json=$arg;; esac; last=$arg; done
if [ -f hold ]; then : > looking; while [ -f hold ]; do sleep 0.02; done; fi
case "$1 $2" in
"pr view") printf '{"state":"%s","url":"u","baseRefName":"%s"}' "$(cat state)" "$(cat base)"; exit;;
"pr list") sort -rn pulls | awk -v state="$state" -v base="$base" -v limit="$limit" -v json="$json" 'BEGIN { printf "[" }
    (state == "all" || tolower($2) == state) && (base == "" || $3 == base) && n++ < limit {
        fork = json ~ /isCrossRepository/ && $4 != "unsaid" ? ",\"isCrossRepository\":" ($4 == "fork" ? "true" : "false") : ""
        printf "%s{\"number\":%s,\"state\":\"%s\",\"url\":\"u%s\"%s}", comma, $1, $2, $1, fork; comma = "," }
    END { print "]" }'; exit;;
esac
echo "$2" >> asked
[ "$MODE" = slow ] && sleep 0.4
[ "$MODE" = before ] && kill -9 $PPID && sleep 0.3
if [ "$MODE" = refuse ]; then echo "Head branch was modified.
Review and try the merge again." >&2; exit 1; fi
echo "$2" >> acts
case "$2" in merge) echo MERGED > state;; close) echo CLOSED > state;; create) echo "$((100 + $(wc -l < pulls))) OPEN $base" >> pulls;; esac
[ "$MODE" = after ] && kill -9 $PPID && sleep 0.3
[ "$MODE" = lost ] && { echo "connection reset" >&2; exit 1; }
echo u
"#;

/// The outside, and a data folder.
struct World {
    folder: PathBuf,
    linear: String,
    shared: Arc<Mutex<Linear>>,
}

#[derive(Default)]
struct Linear {
    mode: String,
    /// The process to kill.
    pid: u32,
    /// The ids of comments, in the order they were made.
    comments: Vec<String>,
    /// The title that each attachment was last given.
    titles: Vec<String>,
    /// The issue and URL of each attachment.
    attachments: Vec<(String, String)>,
    asked: usize,
    /// Whether to note the command lines of all programs while Linear is asked.
    watched: bool,
    commands: String,
}

impl World {
    fn new() -> World {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let number = NEXT.fetch_add(1, Ordering::Relaxed);
        let folder = std::env::temp_dir().join(format!("meffects-{}-{number}", std::process::id()));
        fs::create_dir_all(folder.join("bin")).unwrap();
        fs::create_dir_all(folder.join("home")).unwrap();
        fs::write(folder.join("bin/gh"), GH).unwrap();
        fs::set_permissions(folder.join("bin/gh"), fs::Permissions::from_mode(0o755)).unwrap();
        fs::write(folder.join("state"), "OPEN").unwrap();
        fs::write(folder.join("base"), "epic").unwrap();
        // The pull requests of the branch: number, state, base, and `fork` for one from there or `unsaid`.
        fs::write(folder.join("pulls"), "").unwrap();
        // Python creates it.
        let db = Connection::open(folder.join("home/activity.sqlite")).unwrap();
        db.execute_batch("PRAGMA user_version = 3").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let linear = format!("http://{}/graphql", listener.local_addr().unwrap());
        let shared = Arc::new(Mutex::new(Linear::default()));
        let server = shared.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let server = server.clone();
                thread::spawn(move || answer(stream.unwrap(), &server));
            }
        });
        World {
            folder,
            linear,
            shared,
        }
    }

    fn home(&self) -> PathBuf {
        self.folder.join("home")
    }

    /// Start a process that does one command and is killed at step `at`, or by the outside if `mode` says so.
    fn start(&self, command: &str, input: Value, at: u32, mode: &str) -> Child {
        let path = std::env::var("PATH").unwrap();
        let mut shared = self.shared.lock().unwrap();
        let child = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "child", "--nocapture"])
            .env(
                "PATH",
                format!("{}:{path}", self.folder.join("bin").display()),
            )
            .env("FAKE", &self.folder)
            .env("MODE", mode)
            .env("KILL_AT", at.to_string())
            .env("COMMAND", command)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        (shared.mode, shared.pid) = (mode.to_owned(), child.id());
        drop(shared);
        let mut input = input;
        input["linear"] = json!({"key": key(), "url": self.linear});
        let mut child = child;
        let mut stdin = child.stdin.take().unwrap();
        // A child that is killed at once does not read it.
        let _ = stdin.write_all(input.to_string().as_bytes());
        child
    }

    fn command(&self, command: &str, input: Value, at: u32, mode: &str) -> End {
        End::of(self.start(command, input, at, mode))
    }

    fn state(&self) -> Option<String> {
        let db = Connection::open(self.home().join("activity.sqlite")).unwrap();
        db.busy_timeout(Duration::from_secs(10)).unwrap();
        db.query_row("SELECT state FROM effects", [], |row| row.get(0))
            .ok()
    }

    /// What `resume` leaves once nothing of a killed process runs any more.
    fn resumed(&self, mode: &str) -> Option<String> {
        let start = Instant::now();
        loop {
            assert!(matches!(
                self.command("resume", json!({}), 0, mode),
                End::Answer(..)
            ));
            let state = self.state();
            if !matches!(state.as_deref(), Some("stored" | "running")) {
                return state;
            }
            assert!(
                start.elapsed() < Duration::from_secs(20),
                "it stays {state:?}"
            );
            thread::sleep(Duration::from_millis(20));
        }
    }

    fn lines(&self, name: &str) -> usize {
        let text = fs::read_to_string(self.folder.join(name)).unwrap_or_default();
        text.lines().count()
    }

    /// How often the action happened outside. The same attachment again is no second one.
    fn happened(&self, kind: &str) -> usize {
        let linear = self.shared.lock().unwrap();
        match kind {
            "linear-comment" => linear.comments.len(),
            "linear-attachment" => linear.attachments.len(),
            "agent-message" => self.lines("typed"),
            _ => self.lines("acts"),
        }
    }

    /// How often it was asked for.
    fn asked(&self, kind: &str) -> usize {
        match kind {
            "linear-comment" | "linear-attachment" => self.shared.lock().unwrap().asked,
            _ => self.lines("asked"),
        }
    }
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.folder);
    }
}

#[derive(Debug, PartialEq)]
enum End {
    Killed,
    /// The answer, and how many steps it took.
    Answer(Result<Value, String>, u32),
}

impl End {
    fn of(child: Child) -> End {
        let done = child.wait_with_output().unwrap();
        let out = String::from_utf8(done.stdout).unwrap();
        if done.status.signal() == Some(libc::SIGKILL) {
            return End::Killed;
        }
        assert!(
            done.status.success(),
            "{out}{}",
            String::from_utf8_lossy(&done.stderr)
        );
        let (_, answer) = out.split_once("answer: ").unwrap();
        let answer: Value = serde_json::from_str(answer.lines().next().unwrap()).unwrap();
        let steps = answer["steps"].as_u64().unwrap() as u32;
        End::Answer(
            match answer["error"].as_str() {
                Some(error) => Err(error.to_owned()),
                None => Ok(answer["ok"].clone()),
            },
            steps,
        )
    }

    fn ok(&self) -> &Value {
        match self {
            End::Answer(Ok(value), _) => value,
            other => panic!("{other:?}"),
        }
    }

    fn error(&self) -> &str {
        match self {
            End::Answer(Err(error), _) => error,
            other => panic!("{other:?}"),
        }
    }

    fn steps(&self) -> u32 {
        match self {
            End::Answer(_, steps) => *steps,
            other => panic!("{other:?}"),
        }
    }
}

static STEPS: AtomicU32 = AtomicU32::new(0);

fn step() {
    let at: u32 = std::env::var("KILL_AT").unwrap().parse().unwrap();
    if STEPS.fetch_add(1, Ordering::Relaxed) + 1 == at {
        // SAFETY: a plain system call.
        unsafe { libc::kill(libc::getpid(), libc::SIGKILL) };
        thread::sleep(Duration::from_secs(60));
    }
}

/// Not a test of its own: the process that the others start and kill.
#[test]
fn child() {
    let Ok(command) = std::env::var("COMMAND") else {
        return;
    };
    let folder = PathBuf::from(std::env::var("FAKE").unwrap());
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input).unwrap();
    let input: Value = serde_json::from_str(&input).unwrap();
    let mut effects = Effects::open(&folder.join("home"), &input).unwrap();
    effects.step = step;
    let answer = match command.as_str() {
        "run" => effects.run(&input),
        "resume" => effects.resume(&input),
        "unfinished" => effects.unfinished(&input),
        "dismiss" => effects.dismiss(&input),
        "tell" => Ok(tell(&effects, &folder, &input)),
        _ => panic!("{command}"),
    };
    let steps = STEPS.load(Ordering::Relaxed);
    let answer = match answer {
        Ok(value) => json!({"ok": value, "steps": steps}),
        Err(error) => json!({"error": error.to_string(), "steps": steps}),
    };
    println!("\nanswer: {answer}");
}

/// What `_tell` in manager.py does, with a file as the terminal.
fn tell(effects: &Effects, folder: &Path, input: &Value) -> Value {
    let lock = File::create(folder.join("home/tell.lock")).unwrap();
    lock.lock().unwrap();
    let began = effects.begin(input).unwrap();
    step();
    if began["state"] != "running" {
        return began;
    }
    let mut terminal = OpenOptions::new();
    let mut terminal = terminal
        .append(true)
        .create(true)
        .open(folder.join("typed"))
        .unwrap();
    terminal.write_all(b"text").unwrap();
    step();
    terminal.write_all(b"\n").unwrap();
    step();
    let end = json!({"key": input["key"], "state": "done"});
    assert_eq!(effects.finish(&end).unwrap(), true);
    step();
    json!({"state": "typed"})
}

/// One request to the fake Linear.
fn answer(mut stream: TcpStream, shared: &Mutex<Linear>) {
    let mut reader = BufReader::new(stream.try_clone().unwrap());
    let (mut length, mut given) = (0, String::new());
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" {
            break;
        }
        let (name, value) = line.trim().split_once(": ").unwrap_or_default();
        match name.to_lowercase().as_str() {
            "content-length" => length = value.parse().unwrap(),
            "authorization" => given = value.to_owned(),
            _ => (),
        }
    }
    let mut body = vec![0; length];
    reader.read_exact(&mut body).unwrap();
    let body: Value = serde_json::from_slice(&body).unwrap();
    let (query, variables) = (body["query"].as_str().unwrap(), &body["variables"]);
    assert_eq!(given, key());
    let (mode, pid) = {
        let shared = shared.lock().unwrap();
        (shared.mode.clone(), shared.pid as libc::pid_t)
    };
    // SAFETY: a plain system call.
    let kill = || unsafe { libc::kill(pid, libc::SIGKILL) };
    let mut status = "200 OK";
    let data = if query.starts_with("query") {
        let shared = shared.lock().unwrap();
        let id = variables["id"].as_str().unwrap().to_owned();
        let found = shared.comments.contains(&id);
        let node = json!({"url": "u", "issue": {"id": "issue"}});
        json!({"data": {"comments": {"nodes": if found { vec![node] } else { vec![] }}}})
    } else {
        {
            let mut shared = shared.lock().unwrap();
            shared.asked += 1;
            if shared.watched {
                let commands = Command::new("ps").args(["-axww", "-o", "args"]).output();
                shared.commands += &String::from_utf8_lossy(&commands.unwrap().stdout);
            }
        }
        if mode == "slow" {
            thread::sleep(Duration::from_millis(400));
        }
        if mode == "before" {
            kill();
            thread::sleep(Duration::from_millis(300));
        }
        let data = if mode == "refuse" {
            json!({"errors": [{"message": format!("Not allowed with {given}.")}]})
        } else {
            act(&variables["input"], &mut shared.lock().unwrap())
        };
        if mode == "after" {
            kill();
        }
        if mode == "lost" {
            status = "502 Bad Gateway";
        }
        data
    };
    let data = data.to_string();
    let _ = write!(
        stream,
        "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{data}",
        data.len()
    );
}

fn act(input: &Value, linear: &mut Linear) -> Value {
    let text = |name: &str| input[name].as_str().unwrap_or_default().to_owned();
    if input["id"].is_null() {
        let attachment = (text("issueId"), text("url"));
        linear.titles.push(text("title"));
        if !linear.attachments.contains(&attachment) {
            linear.attachments.push(attachment);
        }
        return json!({"data": {"attachmentCreate": {"success": true}}});
    }
    if linear.comments.contains(&text("id")) {
        return json!({"errors": [{"message": "This id is taken."}]});
    }
    linear.comments.push(text("id"));
    json!({"data": {"commentCreate": {"success": true, "comment": {"url": "u"}}}})
}

fn ask(world: &World, kind: &str) -> Value {
    let folder = &world.folder;
    let payload = match kind {
        "github-merge" => json!({"folder": folder, "number": "12", "head": "abc", "base": "epic"}),
        "github-pull-close" => json!({"folder": folder, "number": "12"}),
        "github-pull-create" => {
            json!({"folder": folder, "branch": "epic", "base": "main", "after": 0, "title": "Title", "body": "Body"})
        }
        "linear-comment" => {
            json!({"id": "chosen", "issueId": "issue", "body": "A \"question\"\\\n- one"})
        }
        "linear-attachment" => {
            json!({"url": "https://example.com/1", "issueId": "issue", "title": "Review"})
        }
        _ => json!({"agent": "Claude", "lock": "tell.lock"}),
    };
    json!({"key": format!("{kind}:1"), "kind": kind, "stream": "mx-1", "payload": payload})
}

/// How many steps `command` takes.
fn steps(kind: &str, command: &str, mode: &str) -> u32 {
    let world = World::new();
    let steps = world.command(command, ask(&world, kind), 0, mode).steps();
    assert!(steps >= 4, "{kind} {mode}: {steps}");
    steps
}

/// After a kill, whoever asked asks again, `first` or after `resume` looked. It happened once, and both know the result.
fn once(world: &World, kind: &str, first: bool, what: &str) {
    if first {
        let again = world.command("run", ask(world, kind), 0, "");
        assert!(again.ok().is_object(), "{what}: {again:?}");
    }
    let asked = world.asked(kind);
    let state = world.resumed("").unwrap();
    let there = world.happened(kind) == 1;
    match kind {
        // Nothing shows whether an attachment is there.
        "linear-attachment" => assert!(state == "unknown" || there == (state == "done"), "{what}"),
        _ => assert_eq!(state, if there { "done" } else { "failed" }, "{what}"),
    }
    let again = world.command("run", ask(world, kind), 0, "");
    assert!(again.ok().is_object(), "{what}: {again:?}");
    assert_eq!(world.happened(kind), 1, "{what}");
    // An attachment is replaced by the same one. Everything else is asked for only once.
    if kind != "linear-attachment" {
        assert_eq!(world.asked(kind), 1, "{what}");
        assert!(!first || asked == 1, "{what}");
    }
}

#[test]
fn killed_at_every_step() {
    for kind in KINDS {
        let mut kills = 0;
        // With `lost`, the action is done but its answer says that it failed.
        for mode in ["", "lost"] {
            if (kind, mode) == ("linear-attachment", "lost") {
                continue; // Nothing shows whether it is there, so it stays unknown: see below.
            }
            for at in 1..=steps(kind, "run", mode) {
                for first in [true, false] {
                    let world = World::new();
                    let end = world.command("run", ask(&world, kind), at, mode);
                    assert_eq!(end, End::Killed);
                    let what =
                        format!("{kind} {mode} killed at step {at}, asked again first: {first}");
                    once(&world, kind, first, &what);
                    kills += 1;
                }
            }
        }
        println!("{kind}: {kills} kills at its own steps");
    }
}

#[test]
fn killed_at_every_step_and_again_while_resuming() {
    for kind in KINDS {
        let mut kills = 0;
        for at in 1..=steps(kind, "run", "") {
            for resumed in 1.. {
                let world = World::new();
                assert_eq!(world.command("run", ask(&world, kind), at, ""), End::Killed);
                if world.command("resume", json!({}), resumed, "") != End::Killed {
                    break; // It has no such step any more.
                }
                kills += 1;
                once(
                    &world,
                    kind,
                    false,
                    &format!("{kind} killed at step {at}, then at step {resumed}"),
                );
            }
        }
        println!("{kind}: {kills} kills while resuming");
    }
}

#[test]
fn killed_while_the_other_side_acts() {
    for kind in KINDS {
        for (mode, first) in ["before", "after"]
            .map(|mode| [(mode, true), (mode, false)])
            .concat()
        {
            let world = World::new();
            assert_eq!(
                world.command("run", ask(&world, kind), 0, mode),
                End::Killed
            );
            let what = format!("{kind} killed {mode} the action, asked again first: {first}");
            once(&world, kind, first, &what);
        }
    }
}

#[test]
fn a_refused_action_is_never_called_done() {
    for kind in KINDS {
        for at in 1..=steps(kind, "run", "refuse") {
            let world = World::new();
            assert_eq!(
                world.command("run", ask(&world, kind), at, "refuse"),
                End::Killed
            );
            let state = world.resumed("refuse").unwrap();
            let hidden = kind == "linear-attachment" && state == "unknown";
            assert!(state == "failed" || hidden, "{kind} at step {at}: {state}");
            assert_eq!(world.happened(kind), 0);
        }
    }
}

#[test]
fn a_merge_into_another_branch_is_refused() {
    let world = World::new();
    fs::write(world.folder.join("base"), "main").unwrap();
    let merge = world.command("run", ask(&world, "github-merge"), 0, "");
    assert_eq!(
        merge.error(),
        "PR #12 targets main, not the epic branch epic. Retarget it first."
    );
    assert_eq!(world.asked("github-merge"), 0);
}

#[test]
fn a_killed_action_waits_for_whoever_asked() {
    // Only the caller knows whether it is still right, such as a merge whose checks have failed since.
    for kind in KINDS {
        let world = World::new();
        let run = ask(&world, kind);
        assert_eq!(world.command("run", run, 1, ""), End::Killed);
        assert_eq!(world.resumed("").as_deref(), Some("failed"), "{kind}");
        assert_eq!(world.asked(kind), 0, "{kind}");
        let shown = world.command("unfinished", json!({}), 0, "");
        let line = shown.ok()[0]["line"].as_str().unwrap();
        let why = ": Meridian was stopped before it had the answer. Try again.";
        assert!(line.ends_with(why), "{line}");
    }
}

#[test]
fn a_pull_request_that_was_opened_is_found_whatever_became_of_it() {
    for (state, first) in ["OPEN", "CLOSED", "MERGED"]
        .map(|s| [(s, true), (s, false)])
        .concat()
    {
        let world = World::new();
        let create = ask(&world, "github-pull-create");
        assert_eq!(world.command("run", create, 0, "after"), End::Killed);
        fs::write(world.folder.join("pulls"), format!("100 {state} main\n")).unwrap();
        let what = format!("{state}, asked again first: {first}");
        once(&world, "github-pull-create", first, &what);
    }
}

#[test]
fn newer_pull_requests_from_a_fork_do_not_hide_the_one_that_was_opened() {
    let world = World::new();
    let create = ask(&world, "github-pull-create");
    assert_eq!(world.command("run", create, 0, "after"), End::Killed);
    let forks: String = (101..251)
        .map(|n| format!("{n} OPEN main fork\n"))
        .collect();
    fs::write(
        world.folder.join("pulls"),
        format!("100 OPEN main\n{forks}"),
    )
    .unwrap();
    let again = world.command("run", ask(&world, "github-pull-create"), 0, "");
    assert_eq!(again.ok()["url"], "u100");
    assert_eq!(world.happened("github-pull-create"), 1);
}

#[test]
fn another_pull_request_of_the_branch_is_not_taken_for_it() {
    for other in [
        "100 OPEN other",
        "6 CLOSED main",
        "100 OPEN main fork",
        "100 MERGED main fork",
        "100 OPEN main unsaid",
    ] {
        let world = World::new();
        let mut create = ask(&world, "github-pull-create");
        create["payload"]["after"] = json!(6);
        assert_eq!(world.command("run", create.clone(), 4, ""), End::Killed);
        assert_eq!(world.asked("github-pull-create"), 0);
        fs::write(world.folder.join("pulls"), format!("{other}\n")).unwrap();
        assert_eq!(world.resumed("").as_deref(), Some("failed"), "{other}");
        world.command("run", create, 0, "").ok();
        assert_eq!(world.happened("github-pull-create"), 1, "{other}");
    }
}

#[test]
fn a_pull_request_that_the_owner_reopened_is_not_closed_again() {
    let world = World::new();
    let close = ask(&world, "github-pull-close");
    assert_eq!(world.command("run", close, 0, "after"), End::Killed);
    fs::write(world.folder.join("state"), "OPEN").unwrap();
    assert_eq!(world.resumed("").as_deref(), Some("failed"));
    assert_eq!(world.happened("github-pull-close"), 1);
}

#[test]
fn a_dismissal_during_the_look_outside_stays() {
    for outside in ["OPEN", "MERGED"] {
        let world = World::new();
        let merge = ask(&world, "github-merge");
        world.command("run", merge.clone(), 0, "refuse").error();
        let db = Connection::open(world.home().join("activity.sqlite")).unwrap();
        db.execute("UPDATE effects SET updated = 0", []).unwrap();
        fs::write(world.folder.join("state"), outside).unwrap();
        fs::write(world.folder.join("hold"), "").unwrap();
        let resume = world.start("resume", json!({}), 0, "");
        let start = Instant::now();
        while !world.folder.join("looking").exists() {
            assert!(start.elapsed() < Duration::from_secs(20));
            thread::sleep(Duration::from_millis(5));
        }
        let dismissed = world.command("dismiss", merge, 0, "");
        assert_eq!(dismissed.ok(), &json!(true));
        fs::remove_file(world.folder.join("hold")).unwrap();
        End::of(resume).ok();
        assert_eq!(world.state().as_deref(), Some("dismissed"), "{outside}");
    }
}

#[test]
fn a_message_is_typed_at_most_once() {
    // The next try may come before `resume` or after it.
    let points = 1..=steps("agent-message", "tell", "");
    for (at, first) in points.flat_map(|at| [(at, true), (at, false)]) {
        let world = World::new();
        assert_eq!(
            world.command("tell", ask(&world, "agent-message"), at, ""),
            End::Killed
        );
        if first {
            world
                .command("tell", ask(&world, "agent-message"), 0, "")
                .ok();
        }
        let state = world.resumed("").unwrap();
        let typed = fs::read_to_string(world.folder.join("typed")).unwrap_or_default();
        assert_eq!(
            state == "done",
            at == 4,
            "{state} after a kill at step {at}"
        );
        assert!(state == "unknown" || typed == "text\n", "{state}: {typed}");
        let again = world.command("tell", ask(&world, "agent-message"), 0, "");
        assert_eq!(again.ok()["state"], state);
        let after = fs::read_to_string(world.folder.join("typed")).unwrap_or_default();
        assert_eq!(typed, after, "typed again after a kill at step {at}");
        let shown = world.command("unfinished", json!({}), 0, "");
        assert_eq!(
            shown.ok().as_array().unwrap().len(),
            usize::from(state == "unknown")
        );
    }
}

#[test]
fn a_message_that_is_being_typed_is_left_alone() {
    let world = World::new();
    let lock = File::create(world.home().join("tell.lock")).unwrap();
    lock.lock().unwrap();
    let input = ask(&world, "agent-message");
    let effects = Effects::open(&world.home(), &input).unwrap();
    assert_eq!(effects.begin(&input).unwrap()["state"], "running");
    effects.resume(&input).unwrap();
    assert_eq!(world.state().as_deref(), Some("running"));
    let failed = json!({"key": input["key"], "state": "failed"});
    assert_eq!(effects.finish(&failed).unwrap(), true);
    // Nothing was typed, so the next try may.
    assert_eq!(effects.begin(&input).unwrap()["state"], "running");
    lock.unlock().unwrap(); // Not only dropped: a process that another test starts may still share it.
    effects.resume(&input).unwrap();
    assert_eq!(world.state().as_deref(), Some("unknown"));
    // One that nobody tries again is its caller's to report.
    let other = json!({"key": "other", "stream": "mx-2", "payload": input["payload"], "state": "dismissed"});
    effects.begin(&other).unwrap();
    assert_eq!(effects.finish(&other).unwrap(), true);
    assert_eq!(effects.unfinished(&other).unwrap(), json!([]));
}

#[test]
fn two_processes_that_ask_at_once_act_once() {
    for kind in KINDS {
        for mode in ["slow", "refuse"] {
            let world = World::new();
            let both = [(); 2].map(|()| world.start("run", ask(&world, kind), 0, mode));
            let [one, two] = both.map(|child| match End::of(child) {
                End::Answer(answer, _) => answer,
                End::Killed => panic!(),
            });
            assert_eq!(one, two, "{kind}");
            assert_eq!(one.is_ok(), mode == "slow", "{kind}: {one:?}");
            if mode == "slow" {
                assert_eq!((world.asked(kind), world.happened(kind)), (1, 1), "{kind}");
            }
        }
    }
}

#[test]
fn an_unfinished_action_shows_until_it_is_resolved_or_dismissed() {
    let world = World::new();
    let merge = ask(&world, "github-merge");
    let refused = world.command("run", merge.clone(), 0, "refuse");
    // The caller hears the words of gh as they are, and the owner one line.
    assert_eq!(
        refused.error(),
        "Head branch was modified.\nReview and try the merge again."
    );
    let shown = |stream: &str| {
        let shown = world.command("unfinished", json!({"stream": stream}), 0, "");
        let lines = shown.ok().as_array().unwrap().iter();
        lines
            .map(|row| row["line"].as_str().unwrap().to_owned())
            .collect::<Vec<_>>()
    };
    let line = "PR #12 was not merged: Head branch was modified. Review and try the merge again.";
    assert_eq!(shown("mx-1"), [line]);
    assert!(shown("mx-2").is_empty());
    // It is looked at once a minute, and merged by hand it is resolved.
    let db = Connection::open(world.home().join("activity.sqlite")).unwrap();
    fs::write(world.folder.join("state"), "MERGED").unwrap();
    world.command("resume", json!({}), 0, "").ok();
    assert_eq!(shown("mx-1"), [line]);
    db.execute("UPDATE effects SET updated = 0", []).unwrap();
    world.command("resume", json!({}), 0, "").ok();
    assert!(shown("mx-1").is_empty());
    assert_eq!(world.state().as_deref(), Some("done"));

    let share = ask(&world, "linear-attachment");
    let lost = world.command("run", share.clone(), 0, "lost");
    assert_eq!(lost.error(), "Linear returned HTTP 502. Retry the request.");
    let line = "Meridian does not know whether the review was shared on Linear: Linear returned HTTP 502. Retry the request.";
    assert_eq!(shown("mx-1"), [line]);
    let key = json!({"key": share["key"]});
    assert_eq!(
        world.command("dismiss", key.clone(), 0, "").ok(),
        &json!(true)
    );
    assert!(shown("mx-1").is_empty());
    assert_eq!(world.command("dismiss", key, 0, "").ok(), &json!(false));
    // Asked for again, it is done and the old trouble stays gone.
    world.command("run", share, 0, "").ok();
    assert!(shown("mx-1").is_empty());
}

#[test]
fn sharing_again_replaces_what_was_shared() {
    let next = |world: &World| {
        let mut share = ask(world, "linear-attachment");
        world.command("run", share.clone(), 0, "").ok();
        share["payload"]["title"] = json!("Next");
        share
    };
    let world = World::new();
    let steps = world.command("run", next(&world), 0, "").steps();
    assert_eq!(world.happened("linear-attachment"), 1);
    assert_eq!(world.shared.lock().unwrap().titles, ["Review", "Next"]);
    // Killed at any point, the record never says that the next one is shared while Linear shows the first.
    for at in 1..=steps {
        let world = World::new();
        assert_eq!(world.command("run", next(&world), at, ""), End::Killed);
        let done = world.resumed("").as_deref() == Some("done");
        let db = Connection::open(world.home().join("activity.sqlite")).unwrap();
        let title: String = db
            .query_row("SELECT payload ->> 'title' FROM effects", [], |row| {
                row.get(0)
            })
            .unwrap();
        let linear = world.shared.lock().unwrap();
        assert!(
            !done || linear.titles.last() == Some(&title),
            "killed at step {at}: {title} is not what Linear shows"
        );
    }
}

#[test]
fn the_linear_key_stays_out_of_everything_that_is_kept_or_shown() {
    let world = World::new();
    world.shared.lock().unwrap().watched = true;
    for kind in ["linear-comment", "linear-attachment"] {
        for mode in ["refuse", "lost", ""] {
            // The refusal repeats the key.
            let end = format!("{:?}", world.command("run", ask(&world, kind), 0, mode));
            assert!(!end.contains(&key()), "{end}");
            assert_eq!(
                end.contains("Not allowed with (key)."),
                mode == "refuse",
                "{end}"
            );
            let shown = format!("{:?}", world.command("unfinished", json!({}), 0, ""));
            assert!(!shown.contains(&key()), "{shown}");
            for entry in fs::read_dir(world.home()).unwrap() {
                let path = entry.unwrap().path();
                let bytes = fs::read(&path).unwrap_or_default();
                let found = bytes
                    .windows(key().len())
                    .any(|part| part == key().as_bytes());
                assert!(!found, "{}", path.display());
            }
        }
    }
    let shared = world.shared.lock().unwrap();
    assert!(shared.commands.contains("curl"), "{}", shared.commands);
    assert!(!shared.commands.contains(&key()));
}
