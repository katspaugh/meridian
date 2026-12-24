//! The process is killed at every step of a write, 100 times each, and started again. In the end the shadow must hold
//! exactly what one that was never killed holds: no event is missing, and none was applied twice.

mod common;

use common::*;
use serde_json::{Value, json};
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};

const KILLS: usize = 100;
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

/// Lines whose rows depend on how often each was applied: every third differs, and every fifth leaves a change out.
fn lines(count: usize) -> Vec<Value> {
    let mut lines = vec![prompt(1.0)];
    for number in 1..count {
        let at = number as f64 * 4.0;
        let file = |number: usize| match number {
            0 => None,
            _ if number.is_multiple_of(3) => Some("wrong.md".to_owned()),
            _ => Some(format!("{number}.md")),
        };
        let before = if number.is_multiple_of(5) {
            Some("unseen.md".to_owned())
        } else {
            file(number - 1)
        };
        let own = format!("{number}.md");
        lines.push(tool(at, &own, before.as_deref(), &file(number).unwrap()));
    }
    lines
}

/// Everything in the database but the numbers that SQLite gives.
fn content(home: &Home) -> Value {
    let db = rusqlite::Connection::open(home.0.join("shadow.sqlite")).unwrap();
    let all = |query: &str| {
        let mut query = db.prepare(query).unwrap();
        let columns = query.column_count();
        let rows = query.query_map([], |row| {
            (0..columns)
                .map(|column| Ok(format!("{:?}", row.get_ref(column)?)))
                .collect::<rusqlite::Result<Vec<_>>>()
        });
        rows.unwrap().map(Result::unwrap).collect::<Vec<_>>()
    };
    json!([
        all("SELECT * FROM state"),
        all("SELECT * FROM files"),
        all("SELECT * FROM applied"),
        all("SELECT * FROM days"),
        all("SELECT * FROM gaps"),
        all("SELECT line FROM unlogged"),
        all("SELECT terminal,start,end,line,own,differs,unrecorded FROM events ORDER BY end"),
        home.log()
    ])
}

/// Not a test of its own: the process that is killed.
#[test]
fn child() {
    let Ok(home) = std::env::var("KILL_HOME") else {
        return;
    };
    KILL_AT.store(
        std::env::var("KILL_AT").unwrap().parse().unwrap(),
        Ordering::Relaxed,
    );
    let mut shadow = meridian_core::shadow::Shadow::open(std::path::Path::new(&home), 1).unwrap();
    shadow.store.step = step;
    read(&mut shadow, START + 80_000.0);
    println!("steps: {}", STEPS.load(Ordering::Relaxed));
}

/// Run the shadow over `home` and kill it at a step. Returns how many steps it did if it reached the end.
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
    use std::os::unix::process::ExitStatusExt;
    assert_eq!(done.status.signal(), Some(libc::SIGKILL), "{out}");
    None
}

fn home(count: usize) -> Home {
    let home = Home::new();
    home.add(DAY, &text(&lines(count)));
    home
}

/// How many steps the first event and one more take.
fn steps() -> (u32, u32) {
    let [one, two, three] = [1, 2, 3].map(|count| {
        let home = home(count);
        let mut shadow = home.open();
        shadow.store.step = step;
        STEPS.store(0, Ordering::Relaxed);
        shadow.poll(0.0).unwrap(); // So early that nothing is settled.
        STEPS.load(Ordering::Relaxed)
    });
    assert_eq!(two - one, three - two);
    (one, two - one)
}

#[test]
fn killed_at_each_step_of_apply() {
    let whole = home(2 * KILLS + 5);
    assert!(run(&whole, 0).is_some());
    let expected = content(&whole);
    let (first, each) = steps();
    assert!(each >= 8, "{each}");
    println!("{each} steps for an event");
    let kill = |step: u32| {
        let home = home(2 * KILLS + 5);
        let mut kills = 0;
        // Every process applies one event whole and is killed in the next one.
        while kills < KILLS {
            let at = if kills == 0 { first } else { each } + step;
            assert!(
                run(&home, at).is_none(),
                "it ended after {kills} kills at step {step}"
            );
            kills += 1;
        }
        assert!(run(&home, 0).is_some());
        assert!(content(&home) == expected, "killed at step {step}");
    };
    std::thread::scope(|scope| {
        for part in 0..4 {
            let steps = (1..=each).filter(move |step| step % 4 == part);
            scope.spawn(move || steps.for_each(kill));
        }
    });
}

#[test]
fn killed_at_each_step_of_the_end() {
    // Settling and shadow.log: here each kill comes at another step of what follows the last event.
    let whole = home(30);
    let all = run(&whole, 0).unwrap();
    let expected = content(&whole);
    assert!(home_log_is_full(&whole));
    for at in (all - 40..=all).rev() {
        let home = home(30);
        for _ in 0..3 {
            if run(&home, at).is_some() {
                break;
            }
        }
        assert!(run(&home, 0).is_some());
        assert!(content(&home) == expected, "killed at step {at} of {all}");
    }
}

fn home_log_is_full(home: &Home) -> bool {
    home.log().lines().count() == 9 + 5
}
