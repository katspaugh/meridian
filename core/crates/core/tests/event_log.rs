//! The file of the event log while the core writes it: its limits, and what becomes of a line whose hook never ends. That
//! the lines are Python's is in Tests/test_core_log.py, and the kills between the database and the file in owner_kill.rs.

mod common;

use common::*;
use meridian_core::owner::{Answer, Hook, Owner, Request};
use serde_json::{Value, json};
use std::fs::{self, OpenOptions};

const MINUTE: f64 = 60.0;
const DAYS: f64 = 24.0 * 60.0 * MINUTE;

fn send(core: &mut Owner, id: &str, event: Value, now: f64) {
    let line = json!({"version": 2, "time": now, "provider": "claude", "terminal": "t-1", "session": "s", "event": event});
    let hook: Hook = serde_json::from_value(json!({"id": id, "hook": line})).unwrap();
    let done = core.hook(&hook, false, now).unwrap();
    assert_eq!(done, Answer::Done(Value::Null));
}

fn notice(core: &mut Owner, id: &str, now: f64) {
    send(
        core,
        id,
        json!({"hook_event_name": "Notification", "message": id}),
        now,
    );
}

/// What Python says at the end of a hook.
fn ended(core: &mut Owner, id: &str, now: f64) {
    let line = json!({"version": 2, "time": now, "seconds": 2.5, "provider": "claude", "terminal": "t-1", "session": "s",
                      "event": {"hook_event_name": "Stop"},
                      "decision": {"state": null, "detail": null, "output": null}});
    let request = json!({"command": "log_event", "args": {"id": id, "line": line}});
    let request: Request = serde_json::from_value(request).unwrap();
    core.request(&request, now).unwrap();
}

fn lines(home: &Home, day: &str) -> Vec<Value> {
    let text = fs::read_to_string(home.file(day)).unwrap_or_default();
    text.lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}

fn ids(home: &Home, day: &str) -> Vec<String> {
    (lines(home, day).iter())
        .map(|line| line["event"]["message"].as_str().unwrap().to_owned())
        .collect()
}

#[test]
fn a_line_goes_to_the_utc_day_it_is_written_on_and_old_days_go() {
    let home = Home::new();
    home.bridge();
    for day in ["2025-12-18", "2025-12-19", "2026-01-01"] {
        home.add(day, "{}\n");
    }
    fs::write(home.0.join("events/notes.jsonl"), "{}\n").unwrap();
    let mut core = home.owner();
    notice(&mut core, "1", START - 0.5);
    core.write_log(START - 0.5).unwrap();
    assert!(home.file("2025-12-18").exists(), "the day's file was there");
    notice(&mut core, "2", START - 0.25);
    core.write_log(START + 0.25).unwrap();
    assert_eq!(
        fs::read_to_string(home.file("2026-01-01"))
            .unwrap()
            .lines()
            .count(),
        2
    );
    assert_eq!(ids(&home, DAY), ["2"]);
    let mut left: Vec<_> = fs::read_dir(home.0.join("events"))
        .unwrap()
        .map(|entry| entry.unwrap().file_name().into_string().unwrap())
        .collect();
    left.sort();
    assert_eq!(
        left,
        [
            "2025-12-19.jsonl",
            "2026-01-01.jsonl",
            "2026-01-02.jsonl",
            "notes.jsonl"
        ]
    );
}

#[test]
fn a_full_day_takes_no_more() {
    let home = Home::new();
    let db = home.bridge();
    let mut core = home.owner();
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(home.file(DAY))
        .unwrap();
    file.set_len(50_000_000).unwrap();
    notice(&mut core, "1", START);
    core.write_log(START).unwrap();
    assert_eq!(file.metadata().unwrap().len(), 50_000_000);
    // And it does not wait for tomorrow.
    assert_eq!(
        all(&db, "SELECT count(*) FROM core_log WHERE line IS NOT NULL"),
        [json!([0])]
    );
}

#[test]
fn a_file_that_cannot_be_written_delays_nothing_and_gets_its_lines_later() {
    let home = Home::new();
    home.bridge();
    let mut core = home.owner();
    let events = home.0.join("events");
    fs::remove_dir(&events).unwrap();
    fs::write(&events, "in the way").unwrap();
    notice(&mut core, "1", START);
    assert!(core.write_log(START).is_err());
    notice(&mut core, "2", START);
    fs::remove_file(&events).unwrap();
    core.write_log(START).unwrap();
    core.write_log(START).unwrap();
    assert_eq!(ids(&home, DAY), ["1", "2"]);
}

#[test]
fn a_line_that_waited_for_days_without_a_core_is_written() {
    let home = Home::new();
    home.bridge();
    let mut core = home.owner();
    notice(&mut core, "1", START);
    // Its hook is killed together with the core.
    let killed = format!("{START}-{}", i32::MAX);
    send(
        &mut core,
        &killed,
        json!({"hook_event_name": "Stop", "message": "2"}),
        START,
    );
    drop(core);
    let later = START + 3.0 * DAYS;
    let mut core = Owner::open(&home.0, later).unwrap();
    core.write_log(later).unwrap();
    assert_eq!(ids(&home, "2026-01-05"), ["1", "2"]);
}

#[test]
fn a_line_that_cannot_be_written_is_dropped_after_a_day() {
    let home = Home::new();
    let db = home.bridge();
    let mut core = home.owner();
    let events = home.0.join("events");
    fs::remove_dir(&events).unwrap();
    fs::write(&events, "in the way").unwrap();
    notice(&mut core, "1", START);
    for (days, left) in [(0.9, 1), (1.1, 0)] {
        let now = START + days * DAYS;
        core.drain(now).unwrap();
        assert!(core.write_log(now).is_err());
        let waiting = "SELECT count(*) FROM core_log WHERE line IS NOT NULL";
        assert_eq!(all(&db, waiting), [json!([left])], "after {days} days");
    }
}

#[test]
fn a_line_that_was_written_halfway_is_taken_back_and_written_again() {
    let home = Home::new();
    let db = home.bridge();
    let mut core = home.owner();
    notice(&mut core, "1", START);
    notice(&mut core, "2", START);
    let waiting = all(&db, "SELECT line FROM core_log ORDER BY number");
    let text = |row: &Value| row[0].as_str().unwrap().to_owned();
    // The core was killed after the first line and in the middle of the second.
    let half = &text(&waiting[1])[..40];
    home.add(DAY, &format!("{}\n{half}", text(&waiting[0])));
    drop(core);
    home.owner().write_log(START).unwrap();
    let written = fs::read_to_string(home.file(DAY)).unwrap();
    let expected = format!("{}\n{}\n", text(&waiting[0]), text(&waiting[1]));
    assert_eq!(written, expected);
}

#[test]
fn a_hook_that_says_nothing_more_is_taken_for_killed_once() {
    let home = Home::new();
    let db = home.bridge();
    db.execute(
        "INSERT INTO activity VALUES ('t-1','s','Working','Busy.',NULL)",
        [],
    )
    .unwrap();
    let mut core = home.owner();
    // This process runs, and no process has the largest number.
    let running = format!("{START}-{}", std::process::id());
    let gone = format!("{START}-{}", i32::MAX);
    let stop = json!({"hook_event_name": "Stop", "last_assistant_message": "x".repeat(5000)});
    for id in [&running, &gone] {
        send(&mut core, id, stop.clone(), START);
    }
    core.drain(START + MINUTE).unwrap();
    core.write_log(START + MINUTE).unwrap();
    let found = lines(&home, DAY);
    assert_eq!(found.len(), 1);
    assert_eq!(found[0]["failed"], json!("Killed"));
    assert_eq!(found[0].get("seconds"), None);
    let cut = format!("{}…[cut]", "x".repeat(4000));
    assert_eq!(found[0]["event"]["last_assistant_message"], json!(cut));
    let busy = json!(["s", "Working", "Busy.", null]);
    assert_eq!(
        [
            &found[0]["before"]["activity"],
            &found[0]["after"]["activity"]
        ],
        [&busy, &busy]
    );

    // Its Python went on without it, and is late.
    ended(&mut core, &gone, START + MINUTE);
    // The other one takes its time, and has it.
    ended(&mut core, &running, START + 10.0 * MINUTE);
    ended(&mut core, &running, START + 10.0 * MINUTE);
    core.write_log(START + 10.0 * MINUTE).unwrap();
    let found = lines(&home, DAY);
    assert_eq!(found.len(), 2);
    assert_eq!(
        (found[1].get("failed"), &found[1]["seconds"]),
        (None, &json!(2.5))
    );

    // A process number can be another program's by then.
    let lost = format!("{}-{}", START + 1.0, std::process::id());
    send(&mut core, &lost, stop, START);
    for (minutes, count) in [(14.0, 2), (16.0, 3)] {
        core.drain(START + minutes * MINUTE).unwrap();
        core.write_log(START + minutes * MINUTE).unwrap();
        assert_eq!(lines(&home, DAY).len(), count);
    }
}
