//! The core as the owner: how the tables are handed over and back, and that an event is applied once and never late.

mod common;

use common::*;
use meridian_core::owner::{Answer, Owner, Request, Who, switch};
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::fs;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::Duration;

fn version(db: &Connection) -> i64 {
    db.pragma_query_value(None, "user_version", |row| row.get(0))
        .unwrap()
}

fn command(name: &str, args: Value) -> Request {
    serde_json::from_value(json!({"command": name, "args": args})).unwrap()
}

fn event(core: &mut Owner, id: &str, line: &Value) {
    let line = serde_json::from_value(line.clone()).unwrap();
    let done = core.event(id, &line, false, START).unwrap();
    assert_eq!(done, Answer::Done(Value::Null));
}

/// An event that never has an answer. The two failures differ in their text.
fn failure(at: f64, text: &str) -> Value {
    let event = json!({"hook_event_name": "StopFailure", "error_details": text});
    line(at, event, json!(null), json!(null))
}

/// Leave an event in the spool, as `meridian hook` does.
fn spool(home: &Home, id: &str, line: &Value) {
    fs::create_dir_all(home.0.join("spool")).unwrap();
    let message = format!("{}\n", json!({"id": id, "hook": line}));
    fs::write(home.0.join(format!("spool/{id}.json")), message).unwrap();
}

fn spooled(home: &Home) -> Vec<String> {
    let entries = fs::read_dir(home.0.join("spool")).unwrap();
    let mut names: Vec<_> = entries
        .map(|entry| entry.unwrap().file_name().into_string().unwrap())
        .collect();
    names.sort();
    names
}

/// A database with terminal t-1, whose conversation is "s".
fn opened(home: &Home) -> Connection {
    let db = home.bridge();
    let row = params!["t-1", "s", READY.0, READY.1];
    db.execute("INSERT INTO activity VALUES (?1,?2,?3,?4,NULL)", row)
        .unwrap();
    db
}

fn state(db: &Connection) -> Value {
    all(db, "SELECT state,detail FROM activity WHERE id='t-1'")[0].clone()
}

#[test]
fn the_core_owns_the_tables_only_when_it_is_asked_to() {
    let home = Home::new();
    assert!(Owner::open(&home.0, START).is_err());
    assert!(!home.0.join("activity.sqlite").exists());
    let db = home.bridge();
    let schema = "SELECT name,sql FROM sqlite_master ORDER BY name";
    let old = all(&db, schema);
    fs::remove_file(home.0.join("activity-owner")).unwrap();
    assert!(Owner::open(&home.0, START).is_err());
    for asked in ["python", "both"] {
        home.ask(asked);
        assert!(Owner::open(&home.0, START).is_err());
        assert_eq!((version(&db), all(&db, schema)), (3, old.clone()));
    }

    home.ask("core");
    home.owner();
    assert_eq!(version(&db), 4);
    // Everything that was there is as it was, so the previous version goes on with it.
    let new = all(&db, schema);
    assert!(old.iter().all(|entry| new.contains(entry)));
    let mut names: Vec<&str> = (new.iter().filter(|entry| !old.contains(entry)))
        .map(|entry| entry[0].as_str().unwrap())
        .collect();
    names.retain(|name| !name.starts_with("sqlite_"));
    assert_eq!(
        names,
        [
            "activity_owner",
            "core_applied",
            "core_applied_time",
            "core_turns"
        ]
    );

    // The owner stays without the file, which only asks.
    fs::remove_file(home.0.join("activity-owner")).unwrap();
    let mut core = home.owner();
    home.ask("python");
    assert!(Owner::open(&home.0, START).is_err());
    let owner = "SELECT owner FROM activity_owner";
    assert_eq!(all(&db, owner), [json!(["python"])]);
    // One that still ran sees it at its next write.
    let close = command("close_terminal", json!({"key": "t-1"}));
    assert_eq!(core.request(&close, START).unwrap(), Answer::NotOwner);
    assert!(all(&db, "SELECT * FROM closed_terminals").is_empty());
}

#[test]
fn only_version_3_is_upgraded() {
    for other in [0, 1, 2, 5] {
        let home = Home::new();
        let db = home.bridge();
        db.pragma_update(None, "user_version", other).unwrap();
        assert!(Owner::open(&home.0, START).is_err());
        assert_eq!(version(&db), other);
    }
}

#[test]
fn an_event_and_a_command_are_applied_once() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    event(&mut core, "1", &failure(1.0, "One."));
    let error = json!(["Needs you", "One."]);
    assert_eq!(state(&db), error);
    assert_eq!(
        all(&db, "SELECT * FROM agent_errors"),
        [json!(["t-1", "One."])]
    );
    let reasons = "SELECT * FROM activity_reasons";
    assert_eq!(all(&db, reasons), [json!(["t-1", "One.", "error"])]);
    db.execute("UPDATE activity SET state='Working'", [])
        .unwrap();
    event(&mut core, "1", &failure(1.0, "One."));
    assert_eq!(state(&db), json!(["Working", "One."]));

    // A command that is sent again gets its first answer.
    let mut close = command("close_terminal", json!({"key": "t-1"}));
    close.id = Some("2".into());
    for _ in 0..2 {
        assert_eq!(
            core.request(&close, START).unwrap(),
            Answer::Done(json!(true))
        );
    }

    // Python handled the event of hook 3 after the core was silent. The hook's own copy is then dropped.
    let state_of = |id: &str, detail: &str| {
        let event = json!({"hook_event_name": "StopFailure"});
        let args = json!({"key": "t-1", "session": "s", "event": event, "state": "Needs you",
                          "detail": detail, "decided": false});
        let mut request = command("claude_state", args);
        (request.event, request.time) = (Some(id.into()), Some(START + 3.0));
        request
    };
    let request = state_of("3", "Python's.");
    // Every command of the event counts, not only its first.
    for _ in 0..2 {
        db.execute("UPDATE activity SET state='Working'", [])
            .unwrap();
        core.request(&request, START).unwrap();
        assert_eq!(state(&db), json!(["Needs you", "Python's."]));
    }
    spool(&home, "3", &failure(3.0, "The hook's."));
    core.drain(START).unwrap();
    assert_eq!(state(&db), json!(["Needs you", "Python's."]));
    assert!(spooled(&home).is_empty());

    // And the other way round: the core had taken it, and answered too late.
    event(&mut core, "4", &failure(4.0, "The hook's."));
    core.request(&state_of("4", "Python's again."), START)
        .unwrap();
    assert_eq!(state(&db), json!(["Needs you", "The hook's."]));
}

#[test]
fn a_late_event_changes_no_state() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    event(&mut core, "1", &prompt(10.0));
    let working = json!([WORKING.0, WORKING.1]);
    assert_eq!(state(&db), working);
    // Of the turn before: from a hook, from the spool, and from a command after a long handoff.
    event(&mut core, "2", &failure(5.0, "Late."));
    spool(&home, "3", &failure(6.0, "Late."));
    core.drain(START).unwrap();
    let args = json!({"key": "t-1", "session": "s", "event": {"hook_event_name": "Stop"}, "state": "Review",
                      "detail": "Late.", "decided": false});
    let mut stop = command("claude_state", args);
    stop.time = Some(START + 7.0);
    core.request(&stop, START).unwrap();
    assert_eq!(state(&db), working);
    assert!(all(&db, "SELECT * FROM agent_errors").is_empty());

    // Its subagent has a row of its own.
    let mut subagent = failure(8.0, "");
    subagent["event"] =
        json!({"hook_event_name": "SubagentStart", "agent_id": "a1", "agent_type": "Explore"});
    event(&mut core, "4", &subagent);
    assert_eq!(all(&db, "SELECT state FROM agents"), [json!(["Working"])]);

    // An event of this turn counts, but not one from the spool that a newer one has overtaken.
    event(&mut core, "5", &failure(12.0, "This turn's."));
    spool(&home, "6", &failure(11.0, "Overtaken."));
    core.drain(START).unwrap();
    let failed = json!(["Needs you", "This turn's."]);
    assert_eq!(state(&db), failed);
    spool(&home, "7", &failure(13.0, "The last."));
    core.drain(START).unwrap();
    assert_eq!(state(&db), json!(["Needs you", "The last."]));

    // The terminal starts anew, so what its last agent still says is late.
    let open = json!({"key": "t-1", "detail": "Claude is ready for a prompt.", "session": "s",
                      "transcript": null, "keep": false});
    core.request(&command("open_terminal", open), START + 20.0)
        .unwrap();
    event(&mut core, "8", &failure(14.0, "Late."));
    assert_eq!(state(&db), json!([READY.0, READY.1]));
}

#[test]
fn a_late_command_changes_no_state() {
    let home = Home::new();
    let db = opened(&home);
    db.execute_batch(
        "INSERT INTO workstream_terminals VALUES ('t-1','t-1','agy','A');
         INSERT INTO agy_terminals (id,launch,pid,turns) VALUES ('t-1','L',7,3);",
    )
    .unwrap();
    let mut core = home.owner();
    let turn = json!({"conversationId": "s", "hookEventName": "PreInvocation", "invocationNum": 0});
    let commands = [
        (
            "reviewing",
            json!({"session": "s", "line": "Meridian is reviewing a command."}),
            json!(null),
        ),
        (
            "claude_tool",
            json!({"session": "s", "event": {"hook_event_name": "PreToolUse"}, "phrase": "Reading a.md"}),
            json!(true),
        ),
        (
            "agy_event",
            json!({"launch": "L", "pid": 7, "event": turn, "tool": null, "held": null, "trusted": true}),
            json!(3),
        ),
    ];
    let content = || {
        [
            "activity",
            "activity_reasons",
            "manager_tools",
            "agy_terminals",
        ]
        .map(|table| all(&db, &format!("SELECT * FROM {table}")))
    };
    event(&mut core, "1", &prompt(10.0));
    let before = content();
    for (at, late) in [(5.0, true), (11.0, false)] {
        for (name, args, answer) in &commands {
            let mut args = args.clone();
            args["key"] = json!("t-1");
            let mut request = command(name, args);
            request.time = Some(START + at);
            let done = core.request(&request, START + 12.0).unwrap();
            assert_eq!(done, Answer::Done(answer.clone()), "{name}");
            assert_eq!(content() == before, late, "{name} at {at}");
            if !late {
                break; // The first of this turn shows that the time makes the difference.
            }
        }
    }
}

#[test]
fn the_spool_is_read_at_the_start_and_later_in_the_order_of_time() {
    let home = Home::new();
    let db = opened(&home);
    home.owner();
    let times = [9.0, 10.0, 11.0];
    // Names sort as times do: they have the same length until the year 2286.
    for at in [11.0, 9.0, 10.0] {
        spool(
            &home,
            &format!("{}.000001-7", START + at),
            &failure(at, &format!("At {at}.")),
        );
    }
    fs::write(home.0.join("spool/1.partial"), "{").unwrap();
    fs::write(home.0.join("spool/1.json"), "{").unwrap();
    // Half a surrogate pair, as an agent that cuts its own text leaves it.
    let text = failure(12.0, "HALF")
        .to_string()
        .replace("HALF", "Half \\ud83d");
    let half = format!("{{\"id\":\"9\",\"hook\":{text}}}\n");
    let mut core = home.owner();
    assert_eq!(state(&db), json!(["Needs you", "At 11."]));
    let applied = "SELECT id FROM core_applied ORDER BY id";
    let ids = times.map(|at| json!([format!("{}.000001-7", START + at)]));
    assert_eq!(all(&db, applied), ids);
    // What is no event is kept aside, and in nobody's way.
    assert_eq!(spooled(&home), ["1.partial", "1.unreadable"]);
    fs::write(home.0.join("spool/9.json"), half).unwrap();
    core.drain(START).unwrap();
    assert_eq!(state(&db), json!(["Needs you", "Half \u{fffd}"]));

    // Events wait while Python is the owner.
    switch(&home.0, Who::Python, START).unwrap();
    spool(&home, "8", &failure(20.0, "Waits."));
    core.drain(START).unwrap();
    assert_eq!(spooled(&home), ["1.partial", "1.unreadable", "8.json"]);
}

#[test]
fn an_event_that_the_database_refuses_holds_up_no_other() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    db.execute_batch(
        "CREATE TRIGGER refuse BEFORE UPDATE ON activity WHEN new.detail='No.' BEGIN SELECT RAISE(ABORT,'no'); END",
    )
    .unwrap();
    spool(&home, "1", &failure(9.0, "No."));
    spool(&home, "2", &failure(10.0, "Yes."));
    core.drain(START).unwrap();
    assert_eq!(state(&db), json!(["Needs you", "Yes."]));
    assert_eq!(spooled(&home), ["1.unreadable"]);
}

#[test]
fn an_event_from_before_the_switch_is_late_in_the_spool() {
    let home = Home::new();
    let db = opened(&home);
    // Python went on without the hook, so newer events may have come through it.
    spool(&home, "1", &failure(-5.0, "Late."));
    home.owner();
    assert_eq!(state(&db), json!([READY.0, READY.1]));
    assert!(spooled(&home).is_empty());
}

#[test]
fn old_ids_are_forgotten() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    event(&mut core, "1", &failure(1.0, "One."));
    core.drain(START + 3600.0).unwrap();
    assert_eq!(all(&db, "SELECT id FROM core_applied").len(), 1);
    core.drain(START + 90_000.0).unwrap();
    assert!(all(&db, "SELECT id FROM core_applied").is_empty());
}

#[test]
fn another_writer_is_noticed_and_its_rows_are_read() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    event(&mut core, "1", &prompt(1.0));
    assert!(!core.written_elsewhere().unwrap());
    db.execute("UPDATE activity SET session='other'", [])
        .unwrap();
    assert!(core.written_elsewhere().unwrap());
    assert!(!core.written_elsewhere().unwrap());
    // The event is of a conversation that the terminal has left.
    event(&mut core, "2", &failure(2.0, "Old."));
    assert_eq!(state(&db), json!([WORKING.0, WORKING.1]));
}

#[test]
fn a_switch_while_both_write_loses_and_repeats_nothing() {
    let home = Home::new();
    let db = home.bridge();
    switch(&home.0, Who::Core, START).unwrap();
    // The owner at the moment of each write.
    db.execute_batch(
        "CREATE TABLE seen (id TEXT, owner TEXT);
         CREATE TRIGGER see AFTER INSERT ON workstream_terminals
         BEGIN INSERT INTO seen SELECT NEW.id,owner FROM activity_owner; END;",
    )
    .unwrap();
    let ended = &AtomicBool::new(false);
    let path = &home.0;
    let written: Vec<String> = thread::scope(|scope| {
        let core = |number: usize| {
            move || {
                let mut core = loop {
                    // The owner may be Python just now.
                    if let Ok(core) = Owner::open(path, START) {
                        break core;
                    }
                };
                let (mut keys, mut refused, mut count) = (Vec::new(), 0, 0);
                while !ended.load(Ordering::Relaxed) {
                    count += 1;
                    let key = format!("core-{number}-{count}");
                    let args = json!({"key": key, "stream": "s", "provider": "p", "title": "T"});
                    match core.request(&command("register", args), START).unwrap() {
                        Answer::Done(_) => keys.push(key),
                        Answer::NotOwner => refused += 1,
                    }
                    thread::sleep(Duration::from_millis(1));
                }
                assert!(!keys.is_empty() && refused > 0);
                keys
            }
        };
        // As activity_writes.py will: the owner is read in the transaction of the write.
        let python = |number: usize| {
            move || {
                let db = Connection::open(path.join("activity.sqlite")).unwrap();
                db.busy_timeout(Duration::from_secs(10)).unwrap();
                let (mut keys, mut refused, mut count) = (Vec::new(), 0, 0);
                while !ended.load(Ordering::Relaxed) {
                    count += 1;
                    let key = format!("python-{number}-{count}");
                    db.execute_batch("BEGIN IMMEDIATE").unwrap();
                    if all(&db, "SELECT owner FROM activity_owner") == [json!(["python"])] {
                        let sql = "INSERT INTO workstream_terminals VALUES (?1,'s','p','T')";
                        db.execute(sql, [&key]).unwrap();
                        keys.push(key);
                    } else {
                        refused += 1;
                    }
                    db.execute_batch("COMMIT").unwrap();
                    thread::sleep(Duration::from_millis(1));
                }
                assert!(!keys.is_empty() && refused > 0);
                keys
            }
        };
        fs::remove_file(path.join("activity-owner")).unwrap();
        let writers = [
            scope.spawn(core(1)),
            scope.spawn(core(2)),
            scope.spawn(python(1)),
            scope.spawn(python(2)),
        ];
        for _ in 0..40 {
            for who in [Who::Python, Who::Core] {
                switch(path, who, START).unwrap();
                thread::sleep(Duration::from_millis(20));
            }
        }
        ended.store(true, Ordering::Relaxed);
        (writers.into_iter())
            .flat_map(|writer| writer.join().unwrap())
            .collect()
    });
    let mut expected: Vec<Value> = (written.iter())
        .map(|key| json!([key, key.split('-').next().unwrap()]))
        .collect();
    expected.sort_by_key(Value::to_string);
    let mut seen = all(&db, "SELECT * FROM seen");
    seen.sort_by_key(Value::to_string);
    assert!(seen == expected);
    println!("{} writes in 80 switches", seen.len());
}
