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

/// An Antigravity line from before the log said why an event was skipped.
fn early(event: Value, before: Value, after: Value) -> Value {
    let mut line = line(1.0, event, before, after);
    (line["version"], line["provider"]) = (json!(1), json!("agy"));
    line
}

#[test]
fn an_early_line_is_compared_as_far_as_it_can_be() {
    let start = json!({"hookEventName": "SessionStart"});
    let trust = "Antigravity asks whether to trust this folder. Answer in its terminal.";
    let ready = shown("Ready", "Antigravity is ready for a prompt.");
    let (code, out) = replay(
        "early",
        &[early(start.clone(), shown("Offline", "Gone."), ready)],
    );
    assert_eq!(code, 0, "{out}");
    assert!(
        out.contains("1 compared, ") && out.contains(", 0 early ones that fit only"),
        "{out}"
    );
    // Skipped, or hidden by the trust question: the line does not say, and either fits.
    for after in [shown("Offline", "Gone."), shown("Needs you", trust)] {
        let (code, out) = replay(
            "fits",
            &[early(start.clone(), shown("Offline", "Gone."), after)],
        );
        assert_eq!(code, 0, "{out}");
        assert!(out.contains(", 1 early ones that fit only"), "{out}");
    }
    let (code, out) = replay(
        "early-wrong",
        &[early(
            start,
            shown("Offline", "Gone."),
            shown("Working", "Busy."),
        )],
    );
    assert_eq!(code, 1);
    assert!(
        out.contains("early-wrong.jsonl:1 t-1 SessionStart: state, detail\n"),
        "{out}"
    );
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
        out.contains("0 compared, 1 failed in Python, 1 refused by a gate, "),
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
