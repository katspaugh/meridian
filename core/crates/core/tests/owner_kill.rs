//! The owner is killed at every step of taking the tables over, applying the spool, running commands and handing the
//! tables back, and started again. In the end the database holds exactly what one that was never killed holds.

mod common;

use common::*;
use meridian_core::owner::{Owner, Request};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::os::unix::process::ExitStatusExt;
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};

static STEPS: AtomicU32 = AtomicU32::new(0);
static KILL_AT: AtomicU32 = AtomicU32::new(0);

fn step() {
    if STEPS.fetch_add(1, Ordering::Relaxed) + 1 == KILL_AT.load(Ordering::Relaxed) {
        // SAFETY: it ends this process at once, as a kill from outside does.
        unsafe { libc::kill(libc::getpid(), libc::SIGKILL) };
        // This thread may go on for a moment.
        loop {
            std::thread::park();
        }
    }
}

/// Not a test of its own: the process that is killed.
#[test]
fn child() {
    let Ok(home) = std::env::var("KILL_HOME") else {
        return;
    };
    let home = Path::new(&home);
    let at = std::env::var("KILL_AT").unwrap().parse().unwrap();
    KILL_AT.store(at, Ordering::Relaxed);
    let ask = |owner: &str| fs::write(home.join("activity-owner"), owner).unwrap();
    ask("core");
    let mut core = Owner::open_with(home, START, step).unwrap();
    let event = json!({"hook_event_name": "StopFailure"});
    let state = json!({"key": "t-1", "session": "s", "event": event, "state": "Needs you", "detail": "Overloaded.",
                       "decided": false});
    // Its title is another one each time it runs.
    let add = json!({"key": "KEY", "stream": "t-1", "provider": "claude", "name": "Claude"});
    let commands = [
        json!({"id": "a", "command": "add_terminal", "args": add}),
        json!({"id": "b", "event": "7", "time": START + 70.0, "command": "claude_state", "args": state}),
    ];
    for (number, mut command) in commands.into_iter().enumerate() {
        if number == 0 {
            // A second run would fail on the key alone, so it gets another.
            command["args"]["key"] = format!("t-{}", std::process::id()).into();
        }
        let request: Request = serde_json::from_value(command).unwrap();
        core.request(&request, START).unwrap();
    }
    core.write_log(START).unwrap();
    ask("python");
    assert!(Owner::open_with(home, START, step).is_err());
    println!("steps: {}", STEPS.load(Ordering::Relaxed));
}

fn home() -> (Home, Connection) {
    let home = Home::new();
    let db = home.bridge();
    db.execute_batch(
        "INSERT INTO activity VALUES ('t-1','s','Ready','Claude is ready for a prompt.',NULL);
         CREATE TABLE written (what TEXT);
         CREATE TRIGGER tool AFTER INSERT ON manager_tools BEGIN INSERT INTO written VALUES (NEW.phrase); END;",
    )
    .unwrap();
    fs::create_dir(home.0.join("spool")).unwrap();
    // Each call of a tool writes its row anew, also when it is the same one.
    let mut lines = vec![prompt(1.0)];
    for number in 2..6 {
        lines.push(tool(f64::from(number), "a.md", None, "a.md"));
    }
    // The one that Python handles with a command: of the two, one counts.
    let mut own = tool(70.0, "b.md", None, "b.md");
    own["event"] = json!({"hook_event_name": "StopFailure", "error_details": "Overloaded."});
    lines.push(own);
    for (number, line) in lines.iter().enumerate() {
        let id = number + 2;
        let message = json!({"id": id.to_string(), "hook": line});
        fs::write(home.0.join(format!("spool/{id}.json")), message.to_string()).unwrap();
    }
    (home, db)
}

/// Run the child over `home` and kill it at a step. Returns how many steps it did if it reached the end.
fn run(home: &Home, at: u32) -> Option<u32> {
    let done = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "child", "--nocapture"])
        .env("KILL_HOME", &home.0)
        .env("KILL_AT", at.to_string())
        .output()
        .unwrap();
    let out = String::from_utf8(done.stdout).unwrap();
    if done.status.success() {
        let (_, steps) = out.split_once("steps: ").unwrap();
        return Some(steps.lines().next().unwrap().parse().unwrap());
    }
    let error = String::from_utf8_lossy(&done.stderr);
    assert_eq!(done.status.signal(), Some(libc::SIGKILL), "{out}{error}");
    None
}

fn content(home: &Home, db: &Connection) -> Vec<Value> {
    let tables = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name";
    let mut content = vec![json!(fs::read_dir(home.0.join("spool")).unwrap().count())];
    for table in all(db, tables) {
        let table = table[0].as_str().unwrap();
        let columns = match table {
            "workstream_terminals" => "stream,provider,title",
            "core_log" => "id,line",
            _ => "*",
        };
        let rows = all(db, &format!("SELECT {columns} FROM {table} ORDER BY 1"));
        content.push(json!([table, rows]));
    }
    // Each line of the event log once, also when the kill came between the file and the database.
    let log = fs::read_to_string(home.file(DAY)).unwrap_or_default();
    content.push(log.lines().collect());
    content
}

#[test]
fn killed_at_each_step() {
    let (whole, db) = home();
    let steps = run(&whole, 0).unwrap();
    let expected = content(&whole, &db);
    assert_eq!(
        all(&db, "SELECT count(*) FROM written"),
        [json!([4])],
        "{expected:?}"
    );
    assert_eq!(expected[0], json!(0));
    assert_eq!(expected.last().unwrap().as_array().unwrap().len(), 6);
    println!("{steps} steps");
    std::thread::scope(|scope| {
        for part in 0..4 {
            let expected = &expected;
            scope.spawn(move || {
                for at in (1..=steps).filter(|at| at % 4 == part) {
                    let (home, db) = home();
                    let mut kills = 0;
                    while kills < 3 && run(&home, at).is_none() {
                        kills += 1;
                    }
                    assert!(kills > 0);
                    assert!(run(&home, 0).is_some());
                    assert_eq!(&content(&home, &db), expected, "killed at step {at}");
                }
            });
        }
    });
}
