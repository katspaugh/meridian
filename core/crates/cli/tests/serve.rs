//! The built `meridian serve`, as the owner and as a shadow, and the two status commands: what they write, whom they
//! answer, when they end. And `meridian call core request`, which stands in for a core that does not run.

#[path = "../../core/tests/common/mod.rs"]
mod common;

use common::*;
use meridian_core::owner::Owner;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read, Write};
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

fn status(home: &Home) -> Output {
    command(home, "shadow-status").output().unwrap()
}

/// The line in the app's settings.
fn line(home: &Home) -> String {
    let done = command(home, "status").output().unwrap();
    String::from_utf8(done.stdout).unwrap()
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

    let found = String::from_utf8(status(&home).stdout).unwrap();
    assert!(found.starts_with("Running: yes\n"), "{found}");
    drop(core);
    // Reading the status writes nothing, also when nobody else has the database open.
    let before = files(&home);
    let found = String::from_utf8(status(&home).stdout).unwrap();
    assert!(found.starts_with("Running: no\n"), "{found}");
    assert_eq!(files(&home), before);
}

#[test]
fn the_status_needs_no_shadow() {
    let home = Home::new();
    let done = status(&home);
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
        line["event"] = json!({"hook_event_name": name, "message": id, "notification_type": "permission_prompt"});
        json!({"id": id, "hook": line})
    };
    assert_eq!(ask(hook("1", "Notification")), json!({"done": null}));
    assert_eq!(state(), json!(["Needs you", "1"]));
    // What a finished turn means is Python's to decide, and it says so with a command.
    let kept = json!({"python": true, "kept": true});
    assert_eq!(ask(hook("2", "Stop")), kept);
    assert_eq!(state(), json!(["Needs you", "1"]));
    let close = json!({"id": "3", "event": "2", "time": 1.0, "command": "close_terminal", "args": {"key": "t-1"}});
    assert_eq!(ask(close.clone()), json!({"done": true}));
    assert_eq!(ask(close), json!({"done": true}));
    let unknown = ask(json!({"command": "forget", "args": {}}));
    assert!(unknown["error"].is_string(), "{unknown}");

    // A hook that got no answer left its event.
    leave(&home, "4", &hook("4", "Notification").to_string());
    wait(|| state() == json!(["Needs you", "4"]));
    db.execute("UPDATE activity_owner SET owner='python'", [])
        .unwrap();
    assert_eq!(ask(hook("5", "Notification")), json!({"python": true}));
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
fn hook(home: &Home, message: &str) -> Output {
    let mut hook = command(home, "hook t-1 s");
    hook.stdin(Stdio::piped()).stdout(Stdio::piped());
    let mut child = hook.stderr(Stdio::piped()).spawn().unwrap();
    let event = json!({"session_id": "s", "hook_event_name": "Notification", "message": message});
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

    // While another process is the core and does not answer, each leaves a file. The names give the order, whatever
    // order the folder has.
    let lock = File::open(home.0.join("core.lock")).unwrap();
    lock.lock().unwrap();
    for text in ["First.", "Second.", "The last."] {
        quiet(hook(&home, text));
    }
    assert_eq!(state(), json!(["Needs you", "Over the socket."]));
    assert_eq!(fs::read_dir(home.0.join("spool")).unwrap().count(), 3);
    drop(lock);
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
fn a_state_that_nobody_has_to_decide_is_stored_with_its_event_before_python_starts() {
    let home = Home::new();
    let db = home.bridge();
    db.execute(
        "INSERT INTO activity VALUES ('t-1','s','Ready','Ready.',NULL)",
        [],
    )
    .unwrap();
    let _core = start(&home, "serve", Stdio::null());
    let ask = |request: Value| Client::ask(&home, &request).hear();
    let state = || all(&db, "SELECT state,detail FROM activity")[0].clone();
    let send = |id: &str, event: Value| {
        let mut line = prompt(0.0);
        (line["time"], line["event"]) = (json!(START * 2.0), event);
        ask(json!({"id": id, "hook": line}))
    };
    let continuing = json!(["Working", "Claude is continuing."]);
    let failed = "Claude is continuing after a tool error.";
    let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "a.md"}});
    for (id, event, expected) in [
        (
            "1",
            json!({"hook_event_name": "SessionStart"}),
            json!(READY),
        ),
        (
            "2",
            json!({"hook_event_name": "UserPromptSubmit"}),
            json!(WORKING),
        ),
        ("3", called, json!(WORKING)),
        (
            "4",
            json!({"hook_event_name": "PostToolUseFailure"}),
            json!(["Working", failed]),
        ),
        (
            "5",
            json!({"hook_event_name": "StopFailure", "error_details": "Overloaded."}),
            json!(["Needs you", "Overloaded."]),
        ),
        (
            "6",
            json!({"hook_event_name": "PostToolUse"}),
            continuing.clone(),
        ),
    ] {
        assert_eq!(send(id, event), json!({"python": true, "kept": true}));
        assert_eq!(state(), expected, "event {id}");
        let applied = format!("SELECT count(*) FROM core_applied WHERE id='{id}'");
        assert_eq!(all(&db, &applied), [json!([1])], "event {id}");
        if id == "3" {
            let tool = all(&db, "SELECT phrase FROM manager_tools");
            assert_eq!(tool, [json!(["Reading a.md"])]);
        }
    }
    // These wait for a decision: the terminal shows none before it.
    for (id, name, tool) in [
        ("7", "PermissionRequest", "Bash"),
        ("8", "PreToolUse", "ExitPlanMode"),
        ("9", "Stop", ""),
        ("10", "PermissionDenied", "Bash"),
    ] {
        assert_eq!(
            send(id, json!({"hook_event_name": name, "tool_name": tool})),
            json!({"python": true, "kept": true})
        );
        assert_eq!(state(), continuing);
    }

    // Python repeats the state at its end. By then the terminal may show something newer, which stays.
    let notice = json!({"hook_event_name": "Notification", "message": "Permission?", "notification_type": "permission_prompt"});
    assert_eq!(send("11", notice), json!({"done": null}));
    let mut write = json!({"id": "6-1", "event": "6", "time": START * 2.0, "command": "claude_state", "args": {
        "key": "t-1", "session": "s", "event": {"hook_event_name": "PostToolUse"}, "state": "Working",
        "detail": "Claude is continuing.", "decided": false}});
    assert_eq!(ask(write.clone()), json!({"done": null}));
    assert_eq!(state(), json!(["Needs you", "Permission?"]));
    // What Python decides itself is written.
    write["id"] = json!("6-2");
    write["args"]["decided"] = json!(true);
    write["args"]["detail"] = json!("Decided.");
    assert_eq!(ask(write.clone()), json!({"done": null}));
    assert_eq!(state(), json!(["Working", "Decided."]));
    // And the event stays one whose own state is not written again.
    write["id"] = json!("6-3");
    write["args"]["decided"] = json!(false);
    assert_eq!(ask(write.clone()), json!({"done": null}));
    assert_eq!(state(), json!(["Working", "Decided."]));
}

#[test]
fn an_event_that_could_not_be_stored_is_not_called_stored() {
    let home = Home::new();
    let db = home.bridge();
    let _core = start(&home, "serve", Stdio::null());
    db.execute_batch("ALTER TABLE core_log RENAME TO gone")
        .unwrap();
    for name in ["UserPromptSubmit", "Stop", "Notification"] {
        let mut line = prompt(0.0);
        (line["time"], line["event"]) = (json!(START * 2.0), json!({"hook_event_name": name}));
        let answer = Client::ask(&home, &json!({"id": name, "hook": line})).hear();
        assert!(answer["error"].is_string(), "{name}: {answer}");
    }
    assert!(all(&db, "SELECT * FROM core_applied").is_empty());
}

#[test]
fn what_hooks_leave_during_switches_is_applied_once_or_given_back() {
    let home = Home::new();
    let db = home.bridge();
    db.execute_batch(
        "INSERT INTO activity VALUES ('t-1','s','Working','Busy.',NULL);
         CREATE TABLE seen (agent TEXT);
         CREATE TRIGGER see AFTER INSERT ON agents BEGIN INSERT INTO seen VALUES (NEW.agent); END;",
    )
    .unwrap();
    let (path, ended) = (&home.0, &std::sync::atomic::AtomicBool::new(false));
    let relaxed = std::sync::atomic::Ordering::Relaxed;
    let now = || std::time::UNIX_EPOCH.elapsed().unwrap().as_secs_f64();
    drop(Owner::open(path, now()).unwrap());
    let kept: Vec<(String, bool)> = std::thread::scope(|scope| {
        let hook = |number: usize| {
            move || {
                let mut done = Vec::new();
                while !ended.load(relaxed) {
                    let agent = format!("a-{number}-{}", done.len());
                    let mut line = prompt(0.0);
                    line["time"] = json!(now());
                    line["event"] = json!({"hook_event_name": "SubagentStart", "agent_id": agent, "agent_type": "Explore"});
                    let id = format!("{:.6}-{number}", now());
                    let message = json!({"id": id, "hook": line}).to_string();
                    let saved = meridian_cli::spool::save(path, &id, message.as_bytes()).is_ok();
                    done.push((agent, saved));
                }
                done
            }
        };
        let hooks: Vec<_> = (0..4).map(|number| scope.spawn(hook(number))).collect();
        for _ in 0..100 {
            home.ask("python");
            assert!(Owner::open(path, now()).is_err());
            home.ask("core");
            drop(Owner::open(path, now()).unwrap());
        }
        ended.store(true, relaxed);
        hooks
            .into_iter()
            .flat_map(|hook| hook.join().unwrap())
            .collect()
    });
    drop(Owner::open(path, now()).unwrap());
    let mut expected: Vec<Value> = (kept.iter().filter(|(_, saved)| *saved))
        .map(|(agent, _)| json!([agent]))
        .collect();
    let refused = kept.len() - expected.len();
    assert!(expected.len() > 100 && refused > 100, "{refused}");
    expected.sort_by_key(Value::to_string);
    let mut seen = all(&db, "SELECT agent FROM seen");
    seen.sort_by_key(Value::to_string);
    assert!(seen == expected, "{} and {}", seen.len(), expected.len());
    assert_eq!(fs::read_dir(path.join("spool")).unwrap().count(), 0);
    println!("{} kept, {refused} given back", seen.len());
}

#[test]
fn an_event_is_kept_when_the_owner_cannot_be_read_after_it_was_left() {
    let home = Home::new();
    let db = home.bridge();
    db.execute(
        "INSERT INTO activity VALUES ('t-1','s','Working','Busy.',NULL)",
        [],
    )
    .unwrap();
    let now = || std::time::UNIX_EPOCH.elapsed().unwrap().as_secs_f64();
    drop(Owner::open(&home.0, now()).unwrap());
    let (path, away) = (home.0.join("activity.sqlite"), home.0.join("away"));
    let mut failed = false;
    for number in 0..100 {
        let mut line = prompt(0.0);
        line["time"] = json!(now());
        line["event"] = json!({"hook_event_name": "SubagentStart", "agent_id": format!("a-{number}"), "agent_type": "Explore"});
        // Large, so that writing it takes longer than it takes to move the database away.
        let message =
            json!({"id": format!("{number}"), "hook": line, "padding": "x".repeat(1 << 20)});
        let message = message.to_string();
        let [partial, left] =
            ["partial", "json"].map(|end| home.0.join(format!("spool/{number}.{end}")));
        let done = std::sync::atomic::AtomicBool::new(false);
        let relaxed = std::sync::atomic::Ordering::Relaxed;
        std::thread::scope(|scope| {
            let mover = scope.spawn(|| {
                while !partial.exists() && !done.load(relaxed) {}
                fs::rename(&path, &away).unwrap();
                !left.exists() // Then the read after it fails for sure.
            });
            let saved = meridian_cli::spool::save(&home.0, &number.to_string(), message.as_bytes());
            done.store(true, relaxed);
            failed = mover.join().unwrap();
            fs::rename(&away, &path).unwrap();
            assert!(saved.is_ok() && left.exists(), "{saved:?}");
        });
        drop(Owner::open(&home.0, now()).unwrap());
        let agent = format!("SELECT count(*) FROM agents WHERE agent='a-{number}'");
        assert_eq!(all(&db, &agent), [json!([1])]);
        if failed {
            break;
        }
    }
    assert!(failed, "the owner could be read every time");
}

/// `meridian call core request`, with its exit status.
fn once(home: &Home, request: &Value) -> (bool, String) {
    let mut call = command(home, "call core request");
    call.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = call.spawn().unwrap();
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(request.to_string().as_bytes()).unwrap();
    drop(stdin);
    let done = child.wait_with_output().unwrap();
    let text = [done.stdout, done.stderr].concat();
    (
        done.status.success(),
        String::from_utf8(text).unwrap().trim_end().into(),
    )
}

#[test]
fn one_request_is_answered_while_no_core_runs() {
    let home = Home::new();
    let db = home.bridge();
    let close = |key: &str| json!({"id": key, "command": "close_terminal", "args": {"key": key}});
    let closed = || all(&db, "SELECT id FROM closed_terminals ORDER BY id");
    // It asks for no switch, whatever the file says.
    assert_eq!(
        once(&home, &close("1")),
        (true, r#"{"python":true}"#.into())
    );
    assert_eq!(line(&home), "Off. Python writes it.\n");
    assert!(closed().is_empty());

    drop(start(&home, "serve", Stdio::null()));
    let done = (true, r#"{"done":true}"#.to_owned());
    leave(&home, "2", &close("2").to_string());
    assert_eq!(line(&home), "Not running, 1 waiting\n");
    // What waits comes first.
    assert_eq!(
        [once(&home, &close("1")), once(&home, &close("1"))],
        [done.clone(), done]
    );
    assert_eq!(closed(), [json!(["1"]), json!(["2"])]);
    assert_eq!(line(&home), "Not running\n");
    let mode = fs::metadata(home.0.join("core.lock"))
        .unwrap()
        .permissions();
    assert_eq!(mode.mode() & 0o777, 0o600);

    // What is wrong with a request is an answer, as on the socket: nobody shall send it again.
    let unknown = json!({"command": "forget", "args": {}});
    let (answered, text) = once(&home, &unknown);
    assert!(
        answered && text.contains("unknown variant `forget`"),
        "{text}"
    );

    let _core = start(&home, "serve", Stdio::null());
    let refused = (false, "a core already runs for this home".to_owned());
    assert_eq!(once(&home, &close("3")), refused);
    assert_eq!(line(&home), "Running\n");
}

#[test]
fn a_new_core_waits_for_the_one_before_it() {
    let home = Home::new();
    home.bridge();
    let first = serve(&home, Stdio::null());
    let mut second = command(&home, "serve").spawn().unwrap();
    std::thread::sleep(Duration::from_millis(500));
    assert!(second.try_wait().unwrap().is_none());
    drop(first);
    let _second = Core(second);
    wait(|| line(&home) == "Running\n");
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

/// Longer than the core waits for a lock at once.
const LOCKED: Duration = Duration::from_secs(12);

/// Start a core that says on stderr why it ends.
fn begin(home: &Home) -> Core {
    let mut serve = command(home, "serve");
    let serve = serve.stdin(Stdio::piped()).stderr(Stdio::piped());
    Core(serve.spawn().unwrap())
}

/// The database stays locked, and the core may not end meanwhile.
fn runs_on(core: &mut Core) {
    let end = Instant::now() + LOCKED;
    while Instant::now() < end {
        if let Some(status) = core.0.try_wait().unwrap() {
            let mut said = String::new();
            let mut stderr = core.0.stderr.take().unwrap();
            stderr.read_to_string(&mut said).unwrap();
            let left = end - Instant::now();
            panic!("the core ended {left:?} before the lock did, with {status}: {said}");
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// The bridge's database with a terminal, once a core has owned it.
fn owned(home: &Home) -> rusqlite::Connection {
    let db = home.bridge();
    let row = "INSERT INTO activity VALUES ('t-1','s','Ready','Ready.',NULL)";
    db.execute(row, []).unwrap();
    drop(Owner::open(&home.0, START).unwrap());
    db
}

fn notice(id: &str) -> String {
    let mut line = prompt(0.0);
    line["time"] = json!(START * 2.0);
    line["event"] = json!({"hook_event_name": "Notification", "message": id, "notification_type": "permission_prompt"});
    json!({"id": id, "hook": line}).to_string()
}

#[test]
fn a_core_that_starts_while_the_database_is_locked_goes_on_once_it_is_free() {
    let home = Home::new();
    let db = owned(&home);
    leave(&home, "1", &notice("1"));
    db.execute_batch("BEGIN IMMEDIATE").unwrap();
    let mut core = begin(&home);
    runs_on(&mut core);
    db.execute_batch("COMMIT").unwrap();
    wait(|| line(&home) == "Running\n");
    let state = all(&db, "SELECT state,detail FROM activity");
    assert_eq!(state, [json!(["Needs you", "1"])]);
    assert!(core.0.try_wait().unwrap().is_none());
}

#[test]
fn a_core_that_gives_the_tables_back_waits_for_a_locked_database() {
    let home = Home::new();
    let db = owned(&home);
    leave(&home, "1", &notice("1"));
    home.ask("python");
    db.execute_batch("BEGIN IMMEDIATE").unwrap();
    let mut core = begin(&home);
    runs_on(&mut core);
    db.execute_batch("COMMIT").unwrap();
    assert_eq!(core.0.wait().unwrap().code(), Some(1));
    let state = all(
        &db,
        "SELECT owner,state,detail FROM activity_owner,activity",
    );
    assert_eq!(state, [json!(["python", "Needs you", "1"])]);
}

#[test]
fn a_running_core_outlives_a_locked_database() {
    let home = Home::new();
    let db = owned(&home);
    let mut core = begin(&home);
    wait(|| line(&home) == "Running\n");
    db.execute_batch("BEGIN IMMEDIATE").unwrap();
    leave(&home, "1", &notice("1"));
    runs_on(&mut core);
    db.execute_batch("COMMIT").unwrap();
    wait(|| all(&db, "SELECT detail FROM activity") == [json!(["1"])]);
}

#[test]
fn a_core_that_waits_for_a_locked_database_ends_with_the_app() {
    let home = Home::new();
    let db = owned(&home);
    db.execute_batch("BEGIN IMMEDIATE").unwrap();
    let mut core = begin(&home);
    std::thread::sleep(Duration::from_millis(500));
    assert!(core.0.try_wait().unwrap().is_none());
    drop(core.0.stdin.take());
    let end = Instant::now() + Duration::from_secs(5);
    while core.0.try_wait().unwrap().is_none() {
        assert!(Instant::now() < end, "it still runs");
        std::thread::sleep(Duration::from_millis(20));
    }
}
