//! `replay` over made-up event logs: what it counts, what it reports, and that it never prints a text.

use serde_json::{Value, json};
use std::process::Command;

/// A line of one second's length whose event is a Claude hook. `rows` are activity, reason and tool.
fn line(time: f64, event: Value, before: Value, after: Value) -> Value {
    let rows = |value: Value| json!({"activity": value[0], "reason": value[1], "tool": value[2]});
    json!({"version": 2, "time": time, "seconds": 1.0, "provider": "claude", "terminal": "t-1", "session": "s", "event": event,
           "decision": {"state": null, "detail": null, "output": null}, "before": rows(before), "after": rows(after)})
}

fn shown(state: &str, detail: &str) -> Value {
    json!([["s", state, detail, null], null, null])
}

const READY: (&str, &str) = ("Ready", "Claude is ready for a prompt.");
const PROMPT: (&str, &str) = ("Working", "Claude is working on your request.");

fn replay(name: &str, lines: &[Value]) -> (i32, String) {
    let text = lines
        .iter()
        .map(|line| format!("{line}\n"))
        .collect::<String>();
    raw(name, &text)
}

fn raw(name: &str, text: &str) -> (i32, String) {
    let path = std::path::Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("{name}.jsonl"));
    std::fs::write(&path, text).unwrap();
    let done = Command::new(env!("CARGO_BIN_EXE_replay"))
        .arg(&path)
        .output()
        .unwrap();
    (
        done.status.code().unwrap(),
        String::from_utf8(done.stdout).unwrap(),
    )
}

fn prompt(time: f64) -> Value {
    line(
        time,
        json!({"hook_event_name": "UserPromptSubmit"}),
        shown(READY.0, READY.1),
        shown(PROMPT.0, PROMPT.1),
    )
}

fn tool(time: f64, file: &str, before: Value, after: &str) -> Value {
    let rows = |tool: Value| json!([["s", PROMPT.0, PROMPT.1, null], null, tool]);
    let event = json!({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": file}});
    line(
        time,
        event,
        rows(before),
        rows(json!(["s", format!("Reading {after}")])),
    )
}

#[test]
fn the_same_rows_pass() {
    let (code, out) = replay(
        "same",
        &[prompt(1.0), tool(5.0, "a.md", json!(null), "a.md")],
    );
    assert_eq!(code, 0, "{out}");
    assert!(
        out.contains("       1 claude    PreToolUse\n") && out.contains("2 compared, 0 failed"),
        "{out}"
    );
    assert!(
        out.ends_with("0 differences, 0 unrecorded changes, 0 unreadable lines\n"),
        "{out}"
    );
}

#[test]
fn a_difference_names_the_fields_and_no_text() {
    let mut wrong = prompt(1.0);
    wrong["after"]["activity"] = json!(["s", "Review", "A private text.", null]);
    let (code, out) = replay("wrong", &[wrong]);
    assert_eq!(code, 1);
    assert!(
        out.contains("wrong.jsonl:1 t-1 UserPromptSubmit: state, detail\n"),
        "{out}"
    );
    assert!(!out.contains("private"), "{out}");
}

#[test]
fn a_change_between_two_events_is_unrecorded() {
    let mut next = tool(5.0, "a.md", json!(null), "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = json!(["s", "Offline", PROMPT.1, null]);
    }
    let (code, out) = replay("unrecorded", &[prompt(1.0), next]);
    assert_eq!(code, 1);
    assert!(
        out.contains(
            "unrecorded.jsonl:2 t-1 PreToolUse: unrecorded state\n0 differences, 1 unrecorded"
        ),
        "{out}"
    );
}

#[test]
fn events_at_the_same_time_explain_each_other() {
    // Both read the rows before either wrote; the first ended after the second had written.
    let together = [
        tool(5.0, "a.md", json!(null), "b.md"),
        tool(5.5, "b.md", json!(null), "b.md"),
    ];
    let (code, out) = replay("together", &together);
    assert_eq!(code, 0, "{out}");
    assert!(
        out.contains("2 ran at the same time as another, which explains 1 fields"),
        "{out}"
    );
    // One after the other, nothing explains it.
    let (code, out) = replay(
        "apart",
        &[
            tool(5.0, "a.md", json!(null), "b.md"),
            tool(9.0, "b.md", json!(["s", "Reading b.md"]), "b.md"),
        ],
    );
    assert_eq!(code, 1);
    assert!(
        out.contains("apart.jsonl:1 t-1 PreToolUse: tool\n"),
        "{out}"
    );
    // A value none of them wrote is still a difference.
    let (code, out) = replay(
        "neither",
        &[
            tool(5.0, "a.md", json!(null), "c.md"),
            tool(5.5, "b.md", json!(null), "b.md"),
        ],
    );
    assert_eq!(code, 1);
    assert!(
        out.contains("neither.jsonl:1 t-1 PreToolUse: tool\n"),
        "{out}"
    );
}

#[test]
fn a_cut_text_is_compared_up_to_the_cut() {
    let stop = |kept: &str| {
        let mut stop = line(
            1.0,
            json!({"hookEventName": "Stop", "terminationReason": "ERROR", "error": "  Too long…[cut]"}),
            shown(READY.0, READY.1),
            shown("Needs you", kept),
        );
        stop["provider"] = json!("agy");
        stop["after"]["reason"] = json!([kept, "error"]);
        stop
    };
    assert_eq!(replay("cut", &[stop("Too long, reall…[cut]")]).0, 0);
    let (code, out) = replay("other", &[stop("Too short…[cut]")]);
    assert_eq!(code, 1);
    assert!(out.contains("Stop: detail, reason\n"), "{out}");
}

#[test]
fn two_wrong_events_do_not_explain_each_other() {
    // Neither tool line comes from either event.
    let lines = [
        tool(5.0, "a.md", json!(null), "c.md"),
        tool(5.5, "b.md", json!(null), "c.md"),
    ];
    let (code, out) = replay("mutual", &lines);
    assert_eq!(code, 1);
    assert!(
        out.contains("mutual.jsonl:1 t-1 PreToolUse: tool\nmutual.jsonl:2 t-1 PreToolUse: tool\n"),
        "{out}"
    );
}

#[test]
fn an_event_explains_only_what_it_writes() {
    // The prompt should have set the state. The tool call at the same time still shows the old one, but never wrote it.
    let mut prompt = prompt(5.0);
    prompt["after"] = prompt["before"].clone();
    let mut call = tool(5.5, "a.md", json!(null), "a.md");
    for side in ["before", "after"] {
        call[side]["activity"] = prompt["before"]["activity"].clone();
    }
    let (code, out) = replay("unwritten", &[prompt, call]);
    assert_eq!(code, 1);
    assert!(
        out.contains("unwritten.jsonl:1 t-1 UserPromptSubmit: state, detail\n"),
        "{out}"
    );
}

#[test]
fn events_that_only_share_a_neighbour_do_not_explain_each_other() {
    // The second overlaps the first and the third, which ran one after the other.
    let mut long = tool(5.5, "b.md", json!(null), "c.md");
    long["seconds"] = json!(3.0);
    let lines = [
        tool(5.0, "a.md", json!(null), "c.md"),
        long,
        tool(8.0, "c.md", json!(["s", "Reading b.md"]), "c.md"),
    ];
    let (code, out) = replay("neighbour", &lines);
    assert_eq!(code, 1);
    assert!(
        out.contains("neighbour.jsonl:1 t-1 PreToolUse: tool\n"),
        "{out}"
    );
    assert!(!out.contains("neighbour.jsonl:2"), "{out}");
}

#[test]
fn a_failed_event_explains_what_it_left() {
    // Python failed after it had written a state that the reducer does not know of.
    let odd = shown("Needs you", "Half done.");
    let mut failed = prompt(5.0);
    (failed["failed"], failed["after"]) = (
        json!("OperationalError"),
        json!({"activity": odd[0], "reason": null, "tool": null}),
    );
    let late = |time| {
        let mut late = prompt(time);
        late["after"] = failed["after"].clone();
        late
    };
    let (code, out) = replay("failed-together", &[failed.clone(), late(5.5)]);
    assert_eq!(code, 0, "{out}");
    let mut found = prompt(5.5);
    found["before"] = failed["after"].clone();
    let first = line(
        1.0,
        json!({"hook_event_name": "SessionStart"}),
        shown("Offline", "Gone."),
        shown(READY.0, READY.1),
    );
    let (code, out) = replay("failed-before", &[first, failed.clone(), found]);
    assert_eq!(code, 0, "{out}");
    // One that had ended explains nothing.
    let (code, out) = replay("failed-earlier", &[failed.clone(), late(9.0)]);
    assert_eq!(code, 1);
    assert!(
        out.contains("failed-earlier.jsonl:2 t-1 UserPromptSubmit: state, detail\n"),
        "{out}"
    );
}

#[test]
fn every_provider_is_compared() {
    for (provider, event) in [
        ("agy", json!({"hookEventName": "SessionStart"})),
        ("opencode", json!({"state": "Ready", "detail": "Idle."})),
    ] {
        let mut line = line(
            1.0,
            event,
            shown("Offline", "Gone."),
            shown("Offline", "Gone."),
        );
        line["provider"] = json!(provider);
        let (code, out) = replay(provider, &[line]);
        assert_eq!(code, 1);
        assert!(
            out.contains(": state, detail\n")
                && out.contains("1 compared, 0 failed in Python, 0 refused by a gate\n"),
            "{out}"
        );
    }
}

#[test]
fn what_cannot_be_compared_is_counted() {
    let mut failed = prompt(1.0);
    failed["failed"] = json!("OperationalError");
    failed["after"] = failed["before"].clone();
    let without = |mut line: Value, names: &[&str]| {
        line.as_object_mut()
            .unwrap()
            .retain(|name, _| !names.contains(&name.as_str()));
        line
    };
    let mut refused = without(prompt(3.0), &["before", "after"]);
    refused["decision"]["output"] = json!({"hookSpecificOutput": {"permissionDecision": "deny"}});
    let (code, out) = replay("counted", &[failed, refused]);
    assert_eq!(code, 0, "{out}");
    assert!(
        out.contains("0 compared, 1 failed in Python, 1 refused by a gate\n"),
        "{out}"
    );
    // Rows that are missing without a refusal are a fault of the log.
    for names in [&["before", "after"][..], &["after"]] {
        let (code, out) = replay("incomplete", &[without(prompt(1.0), names)]);
        assert_eq!(code, 1);
        assert!(
            out.contains("incomplete.jsonl:1 has no rows to compare\n"),
            "{out}"
        );
    }
}

#[test]
fn an_unreadable_line_fails_without_its_text() {
    let (code, out) = raw("unreadable", &format!("{}\n{{\"private\":\n", prompt(1.0)));
    assert_eq!(code, 1);
    assert!(
        out.contains("unreadable.jsonl:2 cannot be read\n") && !out.contains("private"),
        "{out}"
    );
}

/// A change that Meridian made itself. It has no name in the event, only its writer.
fn change(time: f64, before: Value, after: Value) -> Value {
    let mut line = line(time, json!({}), before, after);
    (line["provider"], line["source"]) = (json!("meridian"), json!("open-terminal"));
    let line = line.as_object_mut().unwrap();
    line.retain(|name, _| name != "decision" && name != "session");
    json!(line)
}

#[test]
fn a_recorded_change_is_not_judged_and_explains_what_follows() {
    let gone = || json!([["s", "Offline", "Ended.", null], null, null]);
    let mut next = tool(9.0, "a.md", json!(null), "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = gone()[0].clone();
    }
    let lines = [
        prompt(1.0),
        change(5.0, shown(PROMPT.0, PROMPT.1), gone()),
        next.clone(),
    ];
    let (code, out) = replay("recorded", &lines);
    assert_eq!(code, 0, "{out}");
    assert!(
        out.contains("       1 meridian  open-terminal\n")
            && out.contains("2 compared, 0 failed")
            && out.contains("1 recorded changes, not judged\n"),
        "{out}"
    );
    // What it found is compared: something before it left no line.
    let lines = [prompt(1.0), change(5.0, shown("Ready", PROMPT.1), gone())];
    let (code, out) = replay("found", &lines);
    assert_eq!(code, 1);
    assert!(
        out.contains("found.jsonl:2 t-1 open-terminal: unrecorded state\n"),
        "{out}"
    );
}

#[test]
fn a_recorded_change_explains_an_event_at_the_same_time() {
    let both = json!([
        ["s", "Offline", "Ended.", null],
        null,
        ["s", "Reading a.md"]
    ]);
    let mut call = tool(5.0, "a.md", json!(null), "a.md");
    call["after"] = json!({"activity": both[0].clone(), "reason": null, "tool": both[2].clone()});
    let lines = [
        change(
            5.5,
            shown(PROMPT.0, PROMPT.1),
            json!([both[0].clone(), null, null]),
        ),
        call,
    ];
    let (code, out) = replay("beside", &lines);
    assert_eq!(code, 0, "{out}");
}

#[test]
fn a_name_that_may_be_a_text_is_not_printed() {
    let mut odd = prompt(1.0);
    odd["event"] = json!({"hook_event_name": "A private text."});
    odd["terminal"] = json!("a private id");
    odd["after"]["activity"] = json!(["s", "Review", "Other.", null]);
    let (code, out) = replay("odd", &[odd]);
    assert_eq!(code, 1);
    assert!(
        out.contains("odd.jsonl:1 ? ?: state, detail\n") && !out.contains("private"),
        "{out}"
    );
}

#[test]
fn a_change_beside_a_hook_is_exact_and_the_hook_is_not() {
    let rows = |state: &str, tool: Value| json!([["s", state, PROMPT.1, null], null, tool]);
    let phrase = |file: &str| json!(["s", format!("Reading {file}")]);
    let mut hook = tool(5.0, "a.md", json!(null), "a.md");
    // The change was written first, the hook wrote and ended before the change did, and nothing came after that for long.
    let mut first = change(
        5.0,
        rows("Working", json!(null)),
        rows("Offline", json!(null)),
    );
    first["seconds"] = json!(5.0);
    let mut next = tool(3000.0, "b.md", phrase("a.md"), "b.md");
    let gone = rows("Offline", json!(null))[0].clone();
    hook["after"]["activity"] = gone.clone();
    next["before"]["activity"] = gone.clone();
    next["after"]["activity"] = gone;
    for lines in [[&hook, &first], [&first, &hook]] {
        let lines = [&prompt(1.0), lines[0], lines[1], &next].map(Value::clone);
        let (code, out) = replay("beside-late", &lines);
        assert_eq!(code, 0, "{out}");
    }
    // The hook left a wrong state, and the change of the tool's line found it: one difference, and it is the hook's.
    let mut wrong = tool(5.0, "a.md", json!(null), "a.md");
    wrong["after"]["activity"] = rows("Ready", json!(null))[0].clone();
    let found = change(
        5.5,
        rows("Ready", phrase("a.md")),
        rows("Ready", json!(null)),
    );
    let (code, out) = replay("beside-wrong", &[prompt(1.0), found, wrong]);
    assert_eq!(code, 1);
    assert!(
        out.contains("beside-wrong.jsonl:3 t-1 PreToolUse: state\n1 differences, 0 unrecorded"),
        "{out}"
    );
}

#[test]
fn the_time_of_changes_gives_their_order() {
    let changed = |time, seconds: f64, before: &str, after: &str| {
        let mut line = change(time, shown(before, "Changed."), shown(after, "Changed."));
        line["seconds"] = json!(seconds);
        line
    };
    let one = changed(5.0, 0.5, "Working", "Review");
    let two = changed(5.1, 0.1, "Review", "Offline");
    let next = |state| changed(9.0, 0.1, state, "Ready");
    for lines in [[&one, &two], [&two, &one]] {
        let (code, out) = replay(
            "swapped",
            &[lines[0].clone(), lines[1].clone(), next("Offline")],
        );
        assert_eq!(code, 0, "{out}");
        // What the first one left was gone.
        let lines = [lines[0].clone(), lines[1].clone(), next("Working")];
        let (code, out) = replay("swapped-lost", &lines);
        assert_eq!(code, 1);
        assert!(
            out.contains("swapped-lost.jsonl:3 t-1 open-terminal: unrecorded state\n"),
            "{out}"
        );
    }
}
