//! The built `meridian serve`, as the owner and as a shadow, and `meridian shadow-status`: what they write, whom they
//! answer, when they end.

#[path = "../../core/tests/common/mod.rs"]
mod common;

use common::*;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::process::{Child, Command, Output, Stdio};
use std::time::{Duration, Instant};

struct Core(Child);

impl Drop for Core {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// `meridian` as the app runs it, under the usual umask, which would let others read what it writes.
fn command(home: &Home, args: &str) -> Command {
    let mut command = Command::new("/bin/sh");
    let program = env!("CARGO_BIN_EXE_meridian");
    command.args(["-c", &format!("umask 022; exec \"$0\" {args}"), program]);
    command.env("HOME", &home.0).env("MERIDIAN_HOME", &home.0);
    command.stdin(Stdio::null());
    command
}

fn status(home: &Home, args: &str) -> Output {
    command(home, &format!("shadow-status {args}"))
        .output()
        .unwrap()
}

fn serve(home: &Home, stdin: Stdio) -> Core {
    start(home, "serve --shadow", stdin)
}

fn start(home: &Home, args: &str, stdin: Stdio) -> Core {
    let mut command = command(home, args);
    let core = Core(command.stdin(stdin).stderr(Stdio::null()).spawn().unwrap());
    wait(|| UnixStream::connect(home.0.join("core.sock")).is_ok());
    core
}

fn wait(done: impl Fn() -> bool) {
    let end = Instant::now() + Duration::from_secs(30);
    while !done() {
        assert!(Instant::now() < end, "it took too long");
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// Every file of the home with its mode.
fn files(home: &Home) -> BTreeMap<String, u32> {
    let entries = fs::read_dir(&home.0).unwrap().map(Result::unwrap);
    let mode = |entry: &fs::DirEntry| entry.metadata().unwrap().permissions().mode() & 0o777;
    entries
        .map(|entry| (entry.file_name().into_string().unwrap(), mode(&entry)))
        .collect()
}

struct Client(BufReader<UnixStream>);

impl Client {
    fn connect(home: &Home) -> Client {
        let stream = UnixStream::connect(home.0.join("core.sock")).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(20)))
            .unwrap();
        Client(BufReader::new(stream))
    }

    fn say(&mut self, text: &str) {
        self.0.get_mut().write_all(text.as_bytes()).unwrap();
    }

    fn hear(&mut self) -> Value {
        let mut line = String::new();
        self.0.read_line(&mut line).unwrap();
        serde_json::from_str(&line).unwrap()
    }

    fn ask(home: &Home, request: &Value) -> Client {
        let mut client = Client::connect(home);
        client.say(&format!("{{\"hello\":1}}\n{request}\n"));
        assert_eq!(client.hear(), json!({"hello": 1}));
        client
    }
}

/// A home whose log has one difference, next to what the bridge keeps there.
fn home() -> Home {
    let home = Home::new();
    let mut wrong = prompt(1.0);
    wrong["after"]["activity"] = shown(("Review", "Other."));
    home.add(DAY, &text(&[wrong]));
    fs::write(home.0.join("activity.sqlite"), "The bridge's.").unwrap();
    home
}

#[test]
fn it_writes_its_own_files_only_and_nobody_else_can_read_them() {
    let home = home();
    let old = files(&home);
    let log = fs::read(home.file(DAY)).unwrap();
    let core = serve(&home, Stdio::null());
    wait(|| !home.log().is_empty());
    let mut new = files(&home);
    new.retain(|name, mode| old.get(name) != Some(mode));
    let own = [
        "core.lock",
        "core.sock",
        "shadow.log",
        "shadow.sqlite",
        "shadow.sqlite-shm",
        "shadow.sqlite-wal",
    ];
    assert_eq!(new, own.map(|name| (name.to_owned(), 0o600)).into());
    assert_eq!(fs::read(home.file(DAY)).unwrap(), log);
    assert_eq!(
        fs::read(home.0.join("activity.sqlite")).unwrap(),
        b"The bridge's."
    );

    let short = String::from_utf8(status(&home, "--short").stdout).unwrap();
    assert_eq!(short, "1 day compared, 1 difference\n");
    drop(core);
    // Reading the status writes nothing, also when nobody else has the database open.
    let before = files(&home);
    let short = String::from_utf8(status(&home, "--short").stdout).unwrap();
    assert_eq!(short, "Not running. 1 day compared, 1 difference\n");
    let long = String::from_utf8(status(&home, "").stdout).unwrap();
    assert!(long.starts_with("Running: no\n"), "{long}");
    assert_eq!(files(&home), before);
}

#[test]
fn the_status_needs_no_shadow() {
    let home = Home::new();
    let done = status(&home, "--short");
    assert_eq!(
        (done.status.code(), done.stdout),
        (Some(0), b"Not running\n".to_vec())
    );
    assert_eq!(files(&home).len(), 1); // The log's folder.
}

#[test]
fn there_is_one_core_for_a_home_and_a_killed_one_is_replaced() {
    let home = home();
    let first = serve(&home, Stdio::null());
    let second = command(&home, "serve --shadow").output().unwrap();
    assert_eq!(
        (second.status.code(), second.stderr),
        (Some(1), b"a core already runs for this home\n".to_vec())
    );
    Client::ask(&home, &json!({"follow": true}));
    drop(first);
    assert!(UnixStream::connect(home.0.join("core.sock")).is_err());
    serve(&home, Stdio::null());
    // It takes over nothing of the bridge's yet.
    let owner = command(&home, "serve").output().unwrap();
    assert_eq!(owner.status.code(), Some(1));
}

#[test]
fn a_follower_gets_every_row_and_then_what_changes() {
    let home = home();
    let _core = serve(&home, Stdio::null());
    // One that never ends its hello keeps nobody waiting.
    let mut silent = Client::connect(&home);
    silent.say("{\"hel");
    wait(|| home.found()[0] == 1);
    let mut client = Client::ask(&home, &json!({"follow": true}));
    let working = shown(WORKING);
    let rows = |tool: Value| json!([{"terminal": "t-1", "rows": rows(working.clone(), tool)}]);
    assert_eq!(client.hear(), json!({"snapshot": rows(json!(null))}));
    home.add(DAY, &text(&[tool(5.0, "a.md", None, "a.md")]));
    let changed = rows(json!(["s", "Reading a.md"]));
    assert_eq!(client.hear(), json!({"changed": changed}));
}

#[test]
fn it_answers_no_hook_and_refuses_what_it_does_not_know() {
    let home = home();
    let _core = serve(&home, Stdio::null());
    let hook = json!({"id": "1.000001-2", "hook": prompt(9.0)});
    assert_eq!(Client::ask(&home, &hook).hear(), json!({"python": true}));
    let unknown = Client::ask(&home, &json!({"later": true})).hear();
    assert!(unknown["error"].is_string(), "{unknown}");
    let mut other = Client::connect(&home);
    other.say("{\"hello\":2}\n");
    assert_eq!(
        other.hear(),
        json!({"error": "This core speaks version 1."})
    );
    // The event was not taken: the bridge writes it to the log.
    wait(|| home.status().contains("Events: 1, "));
}

#[test]
fn the_owner_stores_events_and_commands() {
    let home = Home::new();
    let db = home.bridge();
    let row =
        "INSERT INTO activity VALUES ('t-1','s','Ready','Claude is ready for a prompt.',NULL)";
    db.execute(row, []).unwrap();
    let _core = start(&home, "serve", Stdio::null());
    let second = command(&home, "serve").output().unwrap();
    assert_eq!(second.stderr, b"a core already runs for this home\n");
    let state = || all(&db, "SELECT state,detail FROM activity")[0].clone();
    let ask = |request: Value| Client::ask(&home, &request).hear();
    let hook = |id: &str, name: &str| {
        let mut line = prompt(0.0);
        line["time"] = json!(START * 2.0);
        line["event"] = json!({"hook_event_name": name, "error_details": id});
        json!({"id": id, "hook": line})
    };
    assert_eq!(ask(hook("1", "StopFailure")), json!({"done": null}));
    assert_eq!(state(), json!(["Needs you", "1"]));
    // Python answers a prompt, and says with a command what follows from it.
    assert_eq!(ask(hook("2", "UserPromptSubmit")), json!({"python": true}));
    assert_eq!(state(), json!(["Needs you", "1"]));
    let close = json!({"id": "3", "event": "2", "time": 1.0, "command": "close_terminal", "args": {"key": "t-1"}});
    assert_eq!(ask(close.clone()), json!({"done": true}));
    assert_eq!(ask(close), json!({"done": true}));
    let unknown = ask(json!({"command": "forget", "args": {}}));
    assert!(unknown["error"].is_string(), "{unknown}");

    // A hook that got no answer left its event.
    leave(&home, "4", &hook("4", "StopFailure").to_string());
    wait(|| state() == json!(["Needs you", "4"]));
    db.execute("UPDATE activity_owner SET owner='python'", [])
        .unwrap();
    assert_eq!(ask(hook("5", "StopFailure")), json!({"python": true}));
    let reopen = json!({"command": "reopen_terminal", "args": {"key": "t-1"}});
    assert_eq!(ask(reopen), json!({"python": true}));
}

/// Leave a file in the spool. The core never sees half of it.
fn leave(home: &Home, id: &str, text: &str) {
    let folder = home.0.join("spool");
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join(format!("{id}.partial")), text).unwrap();
    let done = folder.join(format!("{id}.json"));
    fs::rename(folder.join(format!("{id}.partial")), done).unwrap();
}

/// The built `meridian hook`, as Claude runs it for terminal t-1. A checkout has no bridge beside the program.
fn hook(home: &Home, error: &str) -> Output {
    let mut hook = command(home, "hook t-1 s");
    hook.stdin(Stdio::piped()).stdout(Stdio::piped());
    let mut child = hook.stderr(Stdio::piped()).spawn().unwrap();
    let event =
        json!({"session_id": "s", "hook_event_name": "StopFailure", "error_details": error});
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(event.to_string().as_bytes()).unwrap();
    drop(stdin);
    child.wait_with_output().unwrap()
}

#[test]
fn the_owner_takes_what_the_real_hook_sends_and_leaves() {
    let home = Home::new();
    let db = home.bridge();
    let row = "INSERT INTO activity VALUES ('t-1','s','Ready','Ready.',NULL)";
    db.execute(row, []).unwrap();
    let state = || all(&db, "SELECT state,detail FROM activity")[0].clone();
    let applied = || all(&db, "SELECT count(*) FROM core_applied")[0].clone();
    let quiet = |done: Output| {
        let said = [done.stdout, done.stderr].concat();
        assert_eq!(
            (done.status.code(), String::from_utf8(said).unwrap()),
            (Some(0), String::new())
        );
    };
    let core = start(&home, "serve", Stdio::null());
    quiet(hook(&home, "Over the socket."));
    assert_eq!(state(), json!(["Needs you", "Over the socket."]));
    drop(core);

    // Without a core each leaves a file. The names give the order, whatever order the folder has.
    for text in ["First.", "Second.", "The last."] {
        quiet(hook(&home, text));
    }
    assert_eq!(state(), json!(["Needs you", "Over the socket."]));
    assert_eq!(fs::read_dir(home.0.join("spool")).unwrap().count(), 3);
    let _core = start(&home, "serve", Stdio::null());
    wait(|| fs::read_dir(home.0.join("spool")).unwrap().count() == 0);
    assert_eq!(state(), json!(["Needs you", "The last."]));
    assert_eq!(applied(), json!([4]));
}

#[test]
fn the_owner_says_which_file_it_sets_aside() {
    let home = Home::new();
    home.bridge();
    leave(&home, "1", "{");
    let mut serve = command(&home, "serve");
    let mut core = Core(serve.stderr(Stdio::piped()).spawn().unwrap());
    let mut said = String::new();
    let mut lines = BufReader::new(core.0.stderr.take().unwrap());
    lines.read_line(&mut said).unwrap();
    assert!(said.contains("1.unreadable: EOF while parsing"), "{said:?}");
    assert!(home.0.join("spool/1.unreadable").exists());
}

#[test]
fn it_ends_with_the_app() {
    let home = home();
    let mut core = serve(&home, Stdio::piped());
    std::thread::sleep(Duration::from_millis(300));
    assert!(core.0.try_wait().unwrap().is_none());
    drop(core.0.stdin.take());
    let end = Instant::now() + Duration::from_secs(5);
    while core.0.try_wait().unwrap().is_none() {
        assert!(Instant::now() < end, "it still runs");
        std::thread::sleep(Duration::from_millis(20));
    }
}
