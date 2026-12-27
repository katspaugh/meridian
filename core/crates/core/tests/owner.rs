//! The core as the owner: how the tables are handed over and back, and that an event is applied once and never late.

mod common;

use common::*;
use meridian_core::owner::{Answer, Owner, Request, Who, current, switch};
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;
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
fn the_core_owns_the_tables_unless_the_file_says_python() {
    let home = Home::new();
    assert!(Owner::open(&home.0, START).is_err());
    assert!(!home.0.join("activity.sqlite").exists());
    let db = home.bridge();
    let schema = "SELECT name,sql FROM sqlite_master ORDER BY name";
    let old = all(&db, schema);
    for asked in ["python", "both"] {
        home.ask(asked);
        assert!(Owner::open(&home.0, START).is_err());
        assert!(Owner::stand_in(&home.0, START).unwrap().is_none());
        assert_eq!((version(&db), all(&db, schema)), (3, old.clone()));
    }

    fs::remove_file(home.0.join("activity-owner")).unwrap();
    assert!(Owner::stand_in(&home.0, START).unwrap().is_none());
    assert_eq!(version(&db), 3);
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
            "core_log",
            "core_log_time",
            "core_log_waits",
            "core_turns"
        ]
    );

    // Who stands in for a core makes no switch.
    let mut core = home.owner();
    home.ask("python");
    assert!(Owner::stand_in(&home.0, START).unwrap().is_some());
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

/// The No is the last thing of its turn: neither the notification of the prompt, which can start just before it, nor
/// what Python still writes about it, brings the prompt back.
#[test]
fn a_refused_permission_ends_the_turn() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    let ended = json!(["Ready", "Turn interrupted."]);
    let of = |at: f64, event: Value| line(at, event, json!(null), json!(null));
    let interrupt = |at, reason: &str| {
        of(
            at,
            json!({"hook_event_name": "Interrupt", "reason": reason}),
        )
    };
    let notice = |at| {
        of(
            at,
            json!({"hook_event_name": "Notification", "message": "Permission?",
                          "notification_type": "permission_prompt"}),
        )
    };
    let asks = json!({"hook_event_name": "PermissionRequest", "tool_name": "Bash"});
    let args = json!({"key": "t-1", "session": "s", "event": asks, "state": "Needs you", "detail": "Late.",
                      "decided": false});
    let needs = json!(["Needs you", "Permission?"]);
    let tools = "SELECT phrase FROM manager_tools";
    let reasons = "SELECT reason FROM activity_reasons";

    event(&mut core, "1", &prompt(1.0));
    let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read"});
    event(&mut core, "2", &of(2.0, called));
    event(&mut core, "3", &notice(3.0));
    event(&mut core, "4", &interrupt(4.0, "rewind"));
    assert_eq!(state(&db), needs);
    assert_eq!((all(&db, tools).len(), all(&db, reasons).len()), (1, 1));
    event(&mut core, "5", &interrupt(5.0, "permission_denied"));
    assert_eq!(state(&db), ended);
    assert_eq!((all(&db, tools).len(), all(&db, reasons).len()), (0, 0));

    event(&mut core, "6", &notice(4.9));
    let mut late = command("claude_state", args);
    (late.event, late.time) = (Some("7".into()), Some(START + 4.8));
    core.request(&late, START).unwrap();
    assert_eq!(state(&db), ended);

    // One that comes after the next prompt, also when that turn asks again.
    event(&mut core, "8", &prompt(8.0));
    event(&mut core, "9", &notice(9.0));
    event(&mut core, "10", &interrupt(7.0, "permission_denied"));
    assert_eq!(state(&db), needs);
}

/// Claude goes on with a prompt that was queued when the owner refused the permission, and sends nothing about it before
/// the turn ends. The refused prompt is over all the same.
#[test]
fn a_refused_permission_with_a_prompt_queued_leaves_claude_at_work() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    let of = |at: f64, event: Value| line(at, event, json!(null), json!(null));
    let no = |at| {
        of(
            at,
            json!({"hook_event_name": "Interrupt", "reason": "permission_denied"}),
        )
    };
    let asks = json!({"hook_event_name": "Notification", "message": "Permission?",
                      "notification_type": "permission_prompt"});
    let working = json!(["Working", "Claude is working on your request."]);
    let tools = "SELECT phrase FROM manager_tools";
    let reasons = "SELECT reason FROM activity_reasons";

    event(&mut core, "1", &prompt(1.0));
    event(&mut core, "2", &prompt(2.0));
    let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read"});
    event(&mut core, "3", &of(3.0, called));
    event(&mut core, "4", &of(4.0, asks.clone()));
    assert_eq!(state(&db), json!(["Needs you", "Permission?"]));
    event(&mut core, "5", &no(5.0));
    assert_eq!(state(&db), working);
    assert_eq!((all(&db, tools).len(), all(&db, reasons).len()), (0, 0));
    event(&mut core, "6", &of(4.9, asks.clone()));
    assert_eq!(state(&db), working);

    // The next turn has none queued.
    let stop = json!({"hook_event_name": "StopFailure", "error_details": "Overloaded."});
    event(&mut core, "7", &of(7.0, stop));
    event(&mut core, "8", &prompt(8.0));
    event(&mut core, "9", &of(9.0, asks));
    event(&mut core, "10", &no(10.0));
    assert_eq!(state(&db), json!(["Ready", "Turn interrupted."]));
}

/// The event as a hook sends it at a time after `START`, as `line` has it: the times in what it says about the queue too.
fn since_start(mut event: Value) -> Value {
    for name in ["since", "last", "left"] {
        if let Some(at) = event["queue"].get(name).and_then(Value::as_f64) {
            event["queue"][name] = json!(START + at);
        }
    }
    event
}

/// An Interrupt that says what became of the queued prompts ends the turn only when its numbers fit the note.
#[test]
fn an_interrupt_ends_the_turn_when_every_queued_prompt_was_taken() {
    let taken = json!({"since": 3.0, "entered": 1, "last": 3.2, "waiting": 0, "left": null});
    let with = |name: &str, value: Value| {
        let mut queue = taken.clone();
        queue[name] = value;
        Some(queue)
    };
    let mut half = taken.clone();
    half.as_object_mut().unwrap().remove("left");
    for (note, queue, state_after) in [
        (None, Some(taken.clone()), "Ready"),
        (None, with("left", json!(3.5)), "Ready"),
        (None, None, "Working"), // An older hook does not say it.
        (Some("1"), Some(taken.clone()), "Working"), // An older version's note.
        (Some("two"), Some(taken.clone()), "Working"),
        (None, with("since", json!(2.0)), "Working"),
        (None, with("entered", json!(0)), "Working"),
        (None, with("last", json!(2.9)), "Working"), // Before the newest prompt came: it is another one.
        (None, with("last", json!(null)), "Working"),
        (None, with("waiting", json!(1)), "Working"),
        (None, with("waiting", json!("0")), "Working"),
        (None, with("left", json!(4.5)), "Working"), // After the tool began, which was at 4.
        (None, Some(half), "Working"),
        (None, Some(json!("private")), "Working"),
    ] {
        let home = Home::new();
        let db = opened(&home);
        let mut core = home.owner();
        let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read"});
        let call = |at| line(at, called.clone(), json!(null), json!(null));
        event(&mut core, "1", &prompt(1.0));
        event(&mut core, "2", &call(2.0));
        event(&mut core, "3", &prompt(3.0));
        event(&mut core, "4", &call(4.0));
        let sql = "SELECT value FROM manager_settings WHERE key='claude_queued:t-1'";
        assert_eq!(
            all(&db, sql),
            [json!([format!("{0:?} 1 {0:?}", START + 3.0)])]
        );
        if let Some(note) = note {
            let two = format!("{0:?} 2 {0:?}", START + 3.0);
            let note = if note == "two" { &two } else { note };
            db.execute(
                "UPDATE manager_settings SET value=?1 WHERE key='claude_queued:t-1'",
                [note],
            )
            .unwrap();
        }
        let mut stop = json!({"hook_event_name": "Interrupt", "reason": "stop"});
        let shown = format!("{note:?} {queue:?}");
        if let Some(queue) = queue {
            stop["queue"] = queue;
        }
        event(
            &mut core,
            "5",
            &line(5.0, since_start(stop), json!(null), json!(null)),
        );
        assert_eq!(state(&db)[0], json!(state_after), "{shown}");
        assert_eq!(all(&db, sql).is_empty(), state_after == "Ready", "{shown}");
    }
}

/// The hook of a second refusal ends before the first one's. It finds in the transcript that the queued prompt had begun its
/// turn before the refused tool, so it ends that turn. Without a transcript the core says Working until a turn ends, and
/// Python says Ready (`test_the_hook_of_a_second_refusal_ends_first`).
#[test]
fn the_hook_of_a_second_refusal_ends_first() {
    for (queue, state_after) in [
        (
            Some(json!({"since": 2.0, "entered": 1, "last": 2.2, "waiting": 0, "left": 5.0})),
            "Ready",
        ),
        (None, "Working"),
    ] {
        let home = Home::new();
        let db = opened(&home);
        let mut core = home.owner();
        let of = |at: f64, event: Value| line(at, event, json!(null), json!(null));
        let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read"});
        let asks = json!({"hook_event_name": "Notification", "message": "Permission?",
                          "notification_type": "permission_prompt"});
        let first = json!({"hook_event_name": "Interrupt", "reason": "permission_denied"});
        let mut second = first.clone();
        if let Some(queue) = queue {
            second["queue"] = queue;
        }
        let events = [
            prompt(1.0),
            prompt(2.0),
            of(3.0, called.clone()),
            of(4.0, asks.clone()),
            of(6.0, called),
            of(7.0, asks),
            of(8.0, since_start(second)),
            of(5.1, first),
        ];
        for (id, line) in events.iter().enumerate() {
            event(&mut core, &id.to_string(), line);
        }
        assert_eq!(state(&db)[0], json!(state_after));
    }
}

/// With a prompt whose hook began before the Interrupt's and was slower: it is late, so it says nothing itself.
#[test]
fn a_tool_that_begins_after_an_interrupt_shows_that_claude_goes_on() {
    for noted in [true, false] {
        let home = Home::new();
        let db = opened(&home);
        let mut core = home.owner();
        let of = |at: f64, event: Value| line(at, event, json!(null), json!(null));
        let tool =
            |name: &str| json!({"hook_event_name": name, "tool_name": "Read", "prompt_id": "p2"});
        let mut stop = json!({"hook_event_name": "Interrupt", "reason": "stop", "prompt_id": "p1"});
        if noted {
            stop["queue"] =
                json!({"since": 3.0, "entered": 1, "last": 3.2, "waiting": 0, "left": null});
        }
        let mut events = vec![prompt(1.0), of(2.0, tool("PreToolUse"))];
        if noted {
            events.push(prompt(3.0));
        }
        events.push(of(6.0, since_start(stop)));
        events.extend([
            prompt(5.9),
            of(7.0, tool("PreToolUse")),
            of(8.0, tool("PostToolUse")),
        ]);
        let mut found = Vec::new();
        for (id, line) in events.iter().enumerate() {
            event(&mut core, &id.to_string(), line);
            found.push(state(&db)[0].clone());
        }
        let shown = &found[found.len() - 4..];
        assert_eq!(shown, ["Ready", "Ready", "Working", "Working"], "{noted}");
    }
}

/// A subagent in the background goes on after Esc, and the hook of a tool can be slower than the Interrupt's.
#[test]
fn a_tool_of_a_subagent_or_of_the_turn_before_leaves_an_interrupted_terminal_ready() {
    let called = json!({"hook_event_name": "PreToolUse", "tool_name": "Read", "prompt_id": "p2"});
    let mut subagents = called.clone();
    subagents["agent_id"] = json!("a1");
    // Claude starts the tool's hook before the Interrupt's, but it can look at its clock after it.
    let (mut same, mut unnamed) = (called.clone(), called.clone());
    same["prompt_id"] = json!("p1");
    unnamed.as_object_mut().unwrap().remove("prompt_id"); // An older Claude Code's.
    let mut asks = same.clone();
    asks["tool_name"] = json!("AskUserQuestion");
    for (at, tool) in [
        (7.0, subagents),
        (5.9, called),
        (6.004, same),
        (6.004, asks),
        (6.004, unnamed),
    ] {
        let home = Home::new();
        let db = opened(&home);
        let mut core = home.owner();
        let stop = json!({"hook_event_name": "Interrupt", "reason": "stop", "prompt_id": "p1"});
        event(&mut core, "1", &prompt(1.0));
        event(&mut core, "2", &line(6.0, stop, json!(null), json!(null)));
        event(&mut core, "3", &line(at, tool, json!(null), json!(null)));
        assert_eq!(state(&db), json!(["Ready", "Turn interrupted."]));
    }
}

/// `turns.jsonl` holds what `scripts/probes/core_cases.py` got from Python for hooks that came in another order than they
/// began.
#[test]
fn hooks_out_of_order_leave_pythons_rows() {
    for turn in include_str!("turns.jsonl").lines() {
        let steps: Vec<Value> = serde_json::from_str(turn).unwrap();
        assert!(steps.len() > 4);
        let home = Home::new();
        let db = opened(&home);
        let mut core = home.owner();
        for (place, step) in steps.iter().enumerate() {
            let at = step["at"].as_f64().unwrap();
            let hook = line(
                at,
                since_start(step["event"].clone()),
                json!(null),
                json!(null),
            );
            event(&mut core, &place.to_string(), &hook);
            let row = |sql| all(&db, sql).pop().unwrap_or_default();
            let after = json!({
                "activity": row("SELECT session,state,detail,transcript FROM activity WHERE id='t-1'"),
                "reason": row("SELECT detail,reason FROM activity_reasons WHERE id='t-1'"),
                "tool": row("SELECT session,phrase FROM manager_tools WHERE terminal='t-1'"),
            });
            assert_eq!(after, step["after"], "event {place} of {turn}");
        }
    }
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
fn a_report_of_opencode_that_waited_does_not_replace_a_newer_one() {
    let home = Home::new();
    let db = opened(&home);
    db.execute_batch(
        "UPDATE activity SET session='s' WHERE id='t-1';
         INSERT INTO workstream_terminals VALUES ('t-1','t-1','opencode','O');
         INSERT INTO manager_settings VALUES ('opencode_launch:t-1','L');",
    )
    .unwrap();
    let mut core = home.owner();
    let report = |detail: &str| json!({"key": "t-1", "session": "s", "launch": "L", "state": "Working", "detail": detail, "failed": false});
    core.request(&command("opencode_state", report("Newer.")), START + 10.0)
        .unwrap();
    for (id, at, shown) in [("1", 5.0, "Newer."), ("2", 11.0, "The last.")] {
        spool_command(&home, id, at, "opencode_state", report("The last."));
        core.drain(START + 12.0).unwrap();
        assert_eq!(state(&db), json!(["Working", shown]), "made at {at}");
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
    assert_eq!(
        spooled(&home),
        ["1.partial", "1.unreadable", "8.taken.json"]
    );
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

/// Leave a command in the spool, as Python does.
fn spool_command(home: &Home, id: &str, at: f64, name: &str, args: Value) -> Value {
    fs::create_dir_all(home.0.join("spool")).unwrap();
    let request = json!({"id": id, "command": name, "args": args, "at": START + at});
    fs::write(home.0.join(format!("spool/{id}.json")), request.to_string()).unwrap();
    request
}

#[test]
fn a_command_waits_in_the_spool_like_an_event() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    let add =
        |key: &str| json!({"key": key, "stream": "s", "provider": "claude", "name": "Claude"});
    let request = spool_command(&home, "1", 1.0, "add_terminal", add("one"));
    // The core had it after all.
    let request: Request = serde_json::from_value(request).unwrap();
    core.request(&request, START + 1.0).unwrap();
    spool_command(&home, "2", 2.0, "add_terminal", add("two"));
    spool_command(&home, "3", 3.0, "forget", json!({}));
    core.drain(START + 4.0).unwrap();
    let titles = "SELECT id,title FROM workstream_terminals";
    let both = [json!(["one", "Claude"]), json!(["two", "Claude 2"])];
    assert_eq!(all(&db, titles), both);
    assert_eq!(spooled(&home), ["3.unreadable"]);

    // The caller of this one has told the owner that it failed.
    let mut late = command("add_terminal", add("three"));
    late.until = Some(START + 10.0);
    assert!(core.request(&late, START + 10.1).is_err());
    assert_eq!(all(&db, titles), both);
}

#[test]
fn a_command_that_waited_changes_no_newer_state() {
    let home = Home::new();
    let db = opened(&home);
    let mut core = home.owner();
    let state_of = |at: f64, detail: &str| {
        let args = json!({"key": "t-1", "session": "s", "event": {"hook_event_name": "PostToolUse"},
                          "state": "Working", "detail": detail, "decided": false});
        let mut request = command("claude_state", args);
        (request.event, request.time, request.at) = (None, Some(START + 1.0), Some(START + at));
        request
    };
    let shows = |detail: &str| assert_eq!(state(&db), json!(["Working", detail]));
    core.request(&state_of(5.0, "Newer."), START + 5.0).unwrap();
    // A stopped core goes on, and finds a request whose hook has long given up.
    core.request(&state_of(4.0, "Older."), START + 9.0).unwrap();
    shows("Newer.");
    // Two that come at the same time count as they come.
    core.request(&state_of(4.9, "Beside it."), START + 5.1)
        .unwrap();
    shows("Beside it.");
    core.request(&state_of(6.0, "The last."), START + 9.0)
        .unwrap();
    shows("The last.");
}

#[test]
fn an_antigravity_turn_that_waited_whole_ends() {
    let home = Home::new();
    let db = opened(&home);
    db.execute_batch(
        "INSERT INTO workstream_terminals VALUES ('t-1','t-1','agy','A');
         INSERT INTO agy_terminals (id,launch,pid,turns) VALUES ('t-1','L',7,3);",
    )
    .unwrap();
    let mut core = home.owner();
    // Python saw three turns both times, because the first of these had not been applied.
    let hook = |home: &Home, id: &str, at: f64, name: &str, mut args: Value| {
        for (field, value) in [
            ("key", json!("t-1")),
            ("launch", json!("L")),
            ("trusted", json!(true)),
        ] {
            args[field] = value;
        }
        let mut request = spool_command(home, id, at, name, args);
        (request["event"], request["time"]) =
            (json!(format!("hook-{id}")), json!(START + at - 0.1));
        let path = home.0.join(format!("spool/{id}.json"));
        fs::write(path, request.to_string()).unwrap();
    };
    let prompt = |home: &Home, id: &str, at: f64| {
        let event =
            json!({"conversationId": "s", "hookEventName": "PreInvocation", "invocationNum": 0});
        hook(
            home,
            id,
            at,
            "agy_event",
            json!({"pid": 7, "event": event, "tool": null, "held": null}),
        );
    };
    let stop = |home: &Home, id: &str, at: f64| {
        let args = json!({"turns": 3, "conversation": "s", "state": "Review", "detail": id});
        hook(home, id, at, "agy_stopped", args);
    };
    prompt(&home, "1", 1.0);
    stop(&home, "2", 2.0);
    core.drain(START + 3.0).unwrap();
    assert_eq!(state(&db), json!(["Review", "2"]));
    assert_eq!(all(&db, "SELECT turns FROM agy_terminals"), [json!([4])]);
    // A turn that began after the stop goes on.
    prompt(&home, "3", 5.0);
    core.drain(START + 6.0).unwrap();
    stop(&home, "4", 4.0);
    core.drain(START + 6.0).unwrap();
    assert_eq!(
        state(&db),
        json!(["Working", "Antigravity is working on your request."])
    );
    assert!(spooled(&home).is_empty());
}

/// The home of the test that runs `write_beside_the_switch`.
static BESIDE: Mutex<Option<PathBuf>> = Mutex::new(None);

/// Once Python owns the tables, a hook that saw the core own them just before leaves its event.
fn write_beside_the_switch() {
    let mut home = BESIDE.lock().unwrap();
    let Some(path) = home.as_ref() else { return };
    if current(path).unwrap() == Who::Python {
        let message = json!({"id": "1", "hook": failure(5.0, "Just in time.")});
        fs::write(path.join("spool/1.json"), message.to_string()).unwrap();
        *home = None;
    }
}

#[test]
fn what_is_left_in_the_spool_during_a_switch_is_found() {
    let home = Home::new();
    let db = opened(&home);
    home.owner();
    fs::create_dir_all(home.0.join("spool")).unwrap();
    home.ask("python");
    *BESIDE.lock().unwrap() = Some(home.0.clone());
    assert!(Owner::open_with(&home.0, START, write_beside_the_switch).is_err());
    let owner = "SELECT owner FROM activity_owner";
    assert_eq!(all(&db, owner), [json!(["python"])]);
    assert_eq!(state(&db), json!(["Needs you", "Just in time."]));
    assert!(spooled(&home).is_empty());
    // One that was killed there is found by the next start. Python has gone on since, so its state is late.
    spool(&home, "2", &failure(6.0, "Too late."));
    assert!(Owner::open(&home.0, START + 60.0).is_err());
    assert_eq!(all(&db, owner), [json!(["python"])]);
    assert_eq!(state(&db), json!(["Needs you", "Just in time."]));
    assert!(spooled(&home).is_empty());
    let known = all(&db, "SELECT id FROM core_applied ORDER BY id");
    assert_eq!(known, [json!(["1"]), json!(["2"])]);
}

#[test]
fn the_way_back_needs_no_event_that_can_be_applied() {
    let home = Home::new();
    let db = opened(&home);
    home.owner();
    // The event that fails is no fault of the event: the core cannot write what every one of its kind needs.
    db.execute_batch("ALTER TABLE agent_errors RENAME TO gone")
        .unwrap();
    spool(&home, "1", &failure(1.0, "One."));
    spool(&home, "2", &prompt(2.0));
    assert!(Owner::open(&home.0, START).is_err()); // It is kept, and tried again.
    assert_eq!(spooled(&home), ["1.taken.json", "2.json"]);
    home.ask("python");
    assert!(Owner::open(&home.0, START).is_err());
    let owner = "SELECT owner FROM activity_owner";
    assert_eq!(all(&db, owner), [json!(["python"])]);
    assert_eq!(state(&db), json!([WORKING.0, WORKING.1]));
    assert_eq!(spooled(&home), ["1.unreadable"]);
}

/// The home of the test that runs `fail_on_the_first`.
static FAILING: Mutex<Option<PathBuf>> = Mutex::new(None);

/// The core has a mistake that shows with the event of the file `1.json`.
fn fail_on_the_first() {
    let home = FAILING.lock().unwrap().clone();
    if home.is_some_and(|home| home.join("spool/1.taken.json").exists()) {
        panic!("as the test wants it");
    }
}

#[test]
fn the_way_back_survives_an_event_on_which_the_core_fails() {
    let home = Home::new();
    let db = opened(&home);
    home.owner();
    spool(&home, "1", &failure(1.0, "One."));
    spool(&home, "2", &prompt(2.0));
    home.ask("python");
    *FAILING.lock().unwrap() = Some(home.0.clone());
    assert!(Owner::open_with(&home.0, START, fail_on_the_first).is_err());
    let owner = "SELECT owner FROM activity_owner";
    assert_eq!(all(&db, owner), [json!(["python"])]);
    assert_eq!(state(&db), json!([WORKING.0, WORKING.1]));
    assert_eq!(all(&db, "SELECT id FROM core_applied"), [json!(["2"])]);
    assert_eq!(spooled(&home), ["1.unreadable"]);
}

#[test]
fn a_core_from_before_the_log_gets_the_log() {
    // Version 4 as the core first had it.
    let first = |owner: Who| {
        let home = Home::new();
        let db = opened(&home);
        switch(&home.0, Who::Core, START).unwrap();
        switch(&home.0, owner, START).unwrap();
        db.execute_batch("DROP TABLE core_log").unwrap();
        (home, db)
    };
    let logged = "SELECT id FROM core_log";
    for owner in [Who::Core, Who::Python] {
        let (home, db) = first(owner);
        event(&mut home.owner(), "1", &prompt(1.0));
        assert_eq!(all(&db, logged), [json!(["1"])]);
        let (home, db) = first(owner);
        home.ask("python");
        assert!(Owner::open(&home.0, START).is_err());
        assert_eq!(
            all(&db, "SELECT owner FROM activity_owner"),
            [json!(["python"])]
        );
        assert!(all(&db, logged).is_empty());
    }
    let (home, db) = first(Who::Core);
    let mut core = Owner::stand_in(&home.0, START).unwrap().unwrap();
    event(&mut core, "1", &prompt(1.0));
    assert_eq!(all(&db, logged), [json!(["1"])]);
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
                    if let Ok(Some(core)) = Owner::stand_in(path, START) {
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
