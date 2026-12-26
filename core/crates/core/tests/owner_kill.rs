//! The owner is killed at every step of taking the tables over, applying the spool, running commands and handing the
//! tables back, and started again. In the end the database holds exactly what one that was never killed holds. What waited
//! in the spool has its effect wherever the core was killed in a switch, and wherever the next one was.

mod common;

use common::*;
use meridian_core::owner::{Owner, Request, Who, current};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;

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
    run_as("child", home, at, 0.0)
}

fn run_as(child: &str, home: &Home, at: u32, now: f64) -> Option<u32> {
    let done = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", child, "--nocapture"])
        .env("KILL_HOME", &home.0)
        .env("KILL_AT", at.to_string())
        .env("KILL_NOW", now.to_string())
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
            // When the core gave the tables back is another time in each run.
            "manager_settings" => "key,CASE WHEN key NOT GLOB 'core_owned:*' THEN value END",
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

/// The core gives the tables back from then on, and the next one starts then, in seconds after START.
const GIVES: f64 = 10.0;
const NEXT: f64 = 60.0;

/// The home of the core that gives the tables back, until a hook has left its event beside the switch.
static BESIDE: Mutex<Option<PathBuf>> = Mutex::new(None);

fn leave(home: &Path, terminal: &str, at: f64) {
    let event = json!({"hook_event_name": "StopFailure", "error_details": "Counts."});
    let mut line = line(at, event, json!(null), json!(null));
    line["terminal"] = terminal.into();
    let message = json!({"id": terminal, "hook": line}).to_string();
    fs::write(home.join(format!("spool/{terminal}.json")), message).unwrap();
    append(&home.join("left"), &format!("{terminal}\n"));
}

/// The events that hooks have left in this home, whatever became of them.
fn left(home: &Home) -> Vec<String> {
    let mut left: Vec<String> = (fs::read_to_string(home.0.join("left")).unwrap().lines())
        .map(str::to_owned)
        .collect();
    left.sort();
    left
}

/// The spool takes a while. Then a hook that saw the core own the tables just before the switch leaves its event, which is
/// newer than the start of this core.
fn step_beside() {
    if STEPS.load(Ordering::Relaxed) == 0 {
        std::thread::sleep(Duration::from_millis(200));
    }
    let mut beside = BESIDE.lock().unwrap();
    if let Some(home) = beside.take_if(|home| current(home).unwrap() == Who::Python) {
        leave(&home, "beside", GIVES + 0.15);
    }
    drop(beside);
    step();
}

/// Not a test of its own: a core that starts, and gives the tables back if the file says so.
#[test]
fn starting() {
    let Ok(home) = std::env::var("KILL_HOME") else {
        return;
    };
    let number = |name: &str| std::env::var(name).unwrap().parse::<f64>().unwrap();
    KILL_AT.store(number("KILL_AT") as u32, Ordering::Relaxed);
    let (home, now) = (PathBuf::from(home), number("KILL_NOW"));
    let mut step: fn() = step;
    if now == GIVES {
        *BESIDE.lock().unwrap() = Some(home.clone());
        step = step_beside;
    }
    opened(&home, Owner::open_with(&home, START + now, step).map(drop));
    println!("steps: {}", STEPS.load(Ordering::Relaxed));
}

/// A core that starts takes the tables, or gives them back and ends.
fn opened(home: &Path, result: meridian_core::Result<()>) {
    if fs::read_to_string(home.join("activity-owner"))
        .unwrap()
        .trim()
        == "core"
    {
        result.unwrap();
        assert_eq!(current(home).unwrap(), Who::Core);
    } else {
        let why = result.unwrap_err().to_string();
        assert!(
            why.starts_with("Python writes the activity tables"),
            "{why}"
        );
        assert_eq!(current(home).unwrap(), Who::Python);
    }
}

/// A home whose core was killed at step `gives` of giving the tables back, and whether it was.
fn half_given(gives: u32) -> (Home, bool) {
    let home = Home::new();
    let db = home.bridge();
    for terminal in ["waits", "beside", "python"] {
        let sql = "INSERT INTO activity VALUES (?1,'s','Ready','Before.',NULL)";
        db.execute(sql, [terminal]).unwrap();
    }
    home.owner();
    fs::create_dir(home.0.join("spool")).unwrap();
    leave(&home.0, "waits", 5.0);
    home.ask("python");
    let killed = run_as("starting", &home, gives, GIVES).is_none();
    let python = current(&home.0).unwrap() == Who::Python;
    let handed: &[&str] = match (python, left(&home).len()) {
        (true, _) => &["beside", "waits"], // The switch was made, so the hook beside it ran.
        (false, 1) => &["waits"],
        (false, _) => &["beside", "waits"], // The core has taken the tables once more.
    };
    assert_eq!(left(&home), handed, "killed at {gives}");
    if python {
        // Its hook began while Python owned the tables.
        leave(&home.0, "python", 30.0);
    }
    (home, killed)
}

fn copy(from: &Path, to: &Path) {
    fs::create_dir_all(to).unwrap();
    for entry in fs::read_dir(from).unwrap() {
        let (path, to) = {
            let entry = entry.unwrap();
            (entry.path(), to.join(entry.file_name()))
        };
        if path.is_dir() {
            copy(&path, &to);
        } else if !path.ends_with("activity.sqlite-shm") {
            fs::copy(&path, &to).unwrap();
        }
    }
}

/// Every event that was left is applied and gone from the spool, and only the one of Python's time has no effect.
fn all_count(home: &Home, db: &Connection, when: &str) {
    let left = left(home);
    let applied = all(db, "SELECT id FROM core_applied ORDER BY id");
    let expected: Vec<Value> = left.iter().map(|id| json!([id])).collect();
    assert_eq!(applied, expected, "{when}");
    assert_eq!(
        fs::read_dir(home.0.join("spool")).unwrap().count(),
        0,
        "{when}"
    );
    for id in &left {
        let shown = all(db, &format!("SELECT detail FROM activity WHERE id='{id}'"));
        let detail = if id == "python" { "Before." } else { "Counts." };
        assert_eq!(shown, [json!([detail])], "{id}, {when}");
    }
}

/// The next core is killed at step `next` of its start, and the one after that ends the work, or first one that stands in
/// for it. Returns whether the next one was killed.
fn killed_again(half: &Home, next: u32, asks: [&str; 2], stands_in: bool) -> bool {
    let home = Home::new();
    copy(&half.0, &home.0);
    let db = Connection::open(home.0.join("activity.sqlite")).unwrap();
    home.ask(asks[0]);
    let killed = run_as("starting", &home, next, NEXT).is_none();
    let when = format!("then killed at {next}, {asks:?} asked, stands in: {stands_in}");
    if stands_in {
        let owner = current(&home.0).unwrap();
        let core = Owner::stand_in(&home.0, START + NEXT + 10.0).unwrap();
        assert_eq!(core.is_some(), owner == Who::Core, "{when}");
        if core.is_some() {
            all_count(
                &home,
                &db,
                &format!("{when}, and nobody has opened it since"),
            );
        }
    }
    home.ask(asks[1]);
    opened(&home.0, Owner::open(&home.0, START + NEXT + 20.0).map(drop));
    all_count(&home, &db, &when);
    killed
}

#[test]
fn what_waits_counts_wherever_the_core_was_killed_in_a_switch() {
    let ways = [
        (["python", "python"], false),
        (["python", "core"], true),
        (["core", "core"], true),
        (["core", "python"], false),
    ];
    let steps = (1..).find(|gives| !half_given(*gives).1).unwrap() - 1;
    assert!(steps > 0);
    let twice = AtomicU32::new(0);
    std::thread::scope(|scope| {
        for part in 0..4 {
            let twice = &twice;
            scope.spawn(move || {
                for gives in (1..=steps).filter(|gives| gives % 4 == part) {
                    let (half, killed) = half_given(gives);
                    assert!(killed);
                    for (asks, stands_in) in ways {
                        let next = (1..).find(|next| !killed_again(&half, *next, asks, stands_in));
                        let kills = next.unwrap() - 1;
                        assert!(kills > 0, "{asks:?} asked after a kill at {gives}");
                        twice.fetch_add(kills, Ordering::Relaxed);
                    }
                }
            });
        }
    });
    println!(
        "{steps} steps, killed twice {} times",
        twice.load(Ordering::Relaxed)
    );
}
