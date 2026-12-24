//! One test for each rule of the reducer, in words. `python.rs` compares every combination.

use meridian_proto::{Line, Rows, State};
use meridian_state::reduce;
use serde_json::{Value, json};

/// The rows of a terminal in conversation "s" that runs a tool.
fn rows(state: &str, detail: &str, reason: Value) -> Rows {
    let activity = json!(["s", state, detail, null]);
    serde_json::from_value(
        json!({"activity": activity, "reason": reason, "tool": ["s", "Reading a.md"]}),
    )
    .unwrap()
}

fn line(provider: &str, event: Value, more: Value) -> Line {
    let mut line = json!({"version": 2, "time": 0, "provider": provider, "terminal": "t", "session": "s", "event": event});
    line.as_object_mut()
        .unwrap()
        .extend(more.as_object().unwrap().clone());
    serde_json::from_value(line).unwrap()
}

fn claude(before: &Rows, event: Value) -> Rows {
    reduce(before, &line("claude", event, json!({})))
}

/// The rows as the event log writes them.
fn written(rows: &Rows) -> Value {
    serde_json::to_value(rows).unwrap()
}

#[test]
fn a_permission_request_needs_the_owner() {
    let after = claude(
        &rows("Working", "Busy.", json!(null)),
        json!({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}),
    );
    let detail = "Permission requested for Bash.";
    assert_eq!(
        written(&after),
        json!({"activity": ["s", "Needs you", detail, null], "reason": [detail, "permission"], "tool": ["s", "Reading a.md"]})
    );
}

#[test]
fn a_tool_call_changes_only_the_tool_line() {
    let before = rows("Working", "Busy.", json!(null));
    let after = claude(
        &before,
        json!({"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "/x/b.md"}}),
    );
    assert_eq!(
        after,
        Rows {
            tool: Some(("s".into(), "Editing b.md".into())),
            ..before
        }
    );
}

/// The event log keeps only a file's name, so `python.rs` sees no whole path; a hook sends one.
#[test]
fn a_tool_line_names_the_file_as_pathlib_does() {
    let before = rows("Working", "Busy.", json!(null));
    for (path, name) in [
        ("/x/b.md", "b.md"),
        ("/x/dir/", "dir"),
        ("/x/ Ünï  c.md/.", "Ünï c.md"),
        ("..", ".."),
        ("/", "files"),
    ] {
        let event = json!({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": path}});
        assert_eq!(
            claude(&before, event).tool.unwrap().1,
            format!("Reading {name}"),
            "{path}"
        );
    }
}

#[test]
fn a_question_tool_needs_the_owner() {
    let after = claude(
        &rows("Working", "Busy.", json!(null)),
        json!({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}),
    );
    let detail = "Claude is waiting for AskUserQuestion.";
    assert_eq!(
        written(&after)["activity"],
        json!(["s", "Needs you", detail, null])
    );
    assert_eq!(written(&after)["reason"], json!([detail, "question"]));
}

#[test]
fn a_notification_waits_while_meridian_reviews() {
    let event = json!({"hook_event_name": "Notification", "notification_type": "permission_prompt", "message": "Allow?"});
    let held = "Meridian is reviewing a permission request for Bash.";
    for before in [
        rows("Working", held, json!([held, "reviewing"])),
        rows("Working", held, json!(null)),
    ] {
        assert_eq!(claude(&before, event.clone()), before);
    }
    // The same words from the agent hold nothing back.
    let after = claude(&rows("Needs you", held, json!([held, "question"])), event);
    assert_eq!(written(&after)["reason"], json!(["Allow?", "permission"]));
}

#[test]
fn a_finished_subagent_stays_finished() {
    let event =
        |name: &str| json!({"hook_event_name": name, "agent_id": "a", "agent_type": "Explore"});
    let start = rows("Working", "Busy.", json!(null));
    let state = |rows: &Rows| rows.agent.as_ref().map(|agent| agent.state);
    let finished = claude(
        &claude(&start, event("SubagentStart")),
        event("SubagentStop"),
    );
    assert_eq!(state(&finished), Some(State::Finished));
    assert_eq!(
        state(&claude(&finished, event("PostToolUse"))),
        Some(State::Finished)
    );
    assert_eq!(
        state(&claude(&finished, event("SubagentStart"))),
        Some(State::Working)
    );
    assert_eq!(finished.activity, start.activity);
}

#[test]
fn an_old_session_changes_nothing() {
    let mut before = rows("Working", "Busy.", json!(null));
    before.activity.as_mut().unwrap().session = Some("new".into());
    for name in [
        "SessionStart",
        "PreToolUse",
        "PermissionRequest",
        "Stop",
        "StopFailure",
    ] {
        assert_eq!(
            claude(
                &before,
                json!({"hook_event_name": name, "tool_name": "AskUserQuestion"})
            ),
            before,
            "{name}"
        );
    }
    let event = json!({"state": "Ready", "detail": "Ready."});
    assert_eq!(reduce(&before, &line("opencode", event, json!({}))), before);
    // But its subagents' own rows are followed, as Python does.
    let after = claude(
        &before,
        json!({"hook_event_name": "SubagentStop", "agent_id": "a"}),
    );
    assert_eq!(after.agent.unwrap().state, State::Finished);
}

#[test]
fn a_new_state_drops_the_old_reason() {
    let before = rows("Needs you", "Which?", json!(["Which?", "question"]));
    for after in [
        claude(&before, json!({"hook_event_name": "UserPromptSubmit"})),
        reduce(
            &before,
            &line("agy", json!({"hookEventName": "PostToolUse"}), json!({})),
        ),
        reduce(
            &before,
            &line(
                "opencode",
                json!({"state": "Working", "detail": "Busy."}),
                json!({}),
            ),
        ),
    ] {
        assert_eq!(
            (after.activity.unwrap().state, after.reason),
            (State::Working, None)
        );
    }
}

#[test]
fn a_stop_failure_is_an_error() {
    let before = rows("Working", "Busy.", json!(null));
    let after = claude(
        &before,
        json!({"hook_event_name": "StopFailure", "error_details": "Overloaded."}),
    );
    let expected = json!({"activity": ["s", "Needs you", "Overloaded.", null], "reason": ["Overloaded.", "error"], "tool": null});
    assert_eq!(written(&after), expected);
}

#[test]
fn an_unknown_event_name_changes_nothing() {
    let before = rows("Needs you", "Which?", json!(["Which?", "question"]));
    assert_eq!(
        claude(&before, json!({"hook_event_name": "PreCompact"})),
        before
    );
    assert_eq!(claude(&before, json!({})), before);
    assert_eq!(
        reduce(
            &before,
            &line("agy", json!({"hookEventName": "Later"}), json!({}))
        ),
        before
    );
    assert_eq!(
        reduce(
            &before,
            &line(
                "opencode",
                json!({"state": "Later", "detail": ""}),
                json!({})
            )
        ),
        before
    );
}

#[test]
fn the_trust_question_hides_agy_states() {
    let event = json!({"hookEventName": "PreInvocation", "invocationNum": 0});
    let before = rows("Ready", "Antigravity is ready for a prompt.", json!(null));
    let hidden = reduce(
        &before,
        &line("agy", event.clone(), json!({"untrusted": true})),
    );
    let trust = "Antigravity asks whether to trust this folder. Answer in its terminal.";
    assert_eq!(
        written(&hidden),
        json!({"activity": ["s", "Needs you", trust, null], "reason": null, "tool": null})
    );
    let shown = reduce(&hidden, &line("agy", event, json!({})));
    assert_eq!(shown.activity.unwrap().state, State::Working);
}

#[test]
fn a_decision_is_not_judged_again() {
    let before = rows("Working", "Busy.", json!(null));
    let stop = json!({"hook_event_name": "Stop", "last_assistant_message": "Done."});
    let decided = |more| written(&reduce(&before, &line("claude", stop.clone(), more)));
    let ask = json!({"state": "Needs you", "detail": "Which?", "output": null});
    let after = decided(json!({"decision": ask}));
    assert_eq!(
        (&after["activity"], &after["reason"]),
        (&json!(["s", "Needs you", "Which?", null]), &json!(null))
    );
    let handoff = json!({"state": "Review", "detail": "Ready for review.", "output": null});
    assert_eq!(
        decided(json!({"handoff": handoff}))["activity"],
        json!(["s", "Review", "Ready for review.", null])
    );
}

#[test]
fn an_event_python_skipped_leaves_the_state() {
    let before = rows("Working", "Busy.", json!(null));
    let stop = json!({"hookEventName": "Stop", "transcriptPath": "now.jsonl"});
    let skipped = |why: &str| {
        written(&reduce(
            &before,
            &line("agy", stop.clone(), json!({"skipped": why})),
        ))
    };
    assert_eq!(skipped("event"), written(&before));
    // The process is the terminal's, so its conversation is; only the turn is over.
    assert_eq!(
        skipped("turn")["activity"],
        json!(["s", "Working", "Busy.", "now.jsonl"])
    );
}

/// Python notes a handoff for every finished turn, so `python.rs` never sees one without.
#[test]
fn a_claude_stop_without_a_handoff_shows_the_reply() {
    let before = rows("Working", "Busy.", json!(null));
    let stop = |reply| json!({"hook_event_name": "Stop", "last_assistant_message": reply});
    for (reply, detail) in [
        ("All done.", "All done."),
        ("", "Claude finished its turn."),
    ] {
        assert_eq!(
            written(&claude(&before, stop(reply))),
            json!({"activity": ["s", "Review", detail, null], "reason": null, "tool": null})
        );
    }
}

/// As for Claude.
#[test]
fn an_agy_stop_without_a_handoff_says_it_finished() {
    let before = rows("Working", "Busy.", json!(null));
    let stop = line("agy", json!({"hookEventName": "Stop"}), json!({}));
    let detail = "Antigravity finished its turn.";
    assert_eq!(
        written(&reduce(&before, &stop)),
        json!({"activity": ["s", "Review", detail, null], "reason": null, "tool": null})
    );
}
