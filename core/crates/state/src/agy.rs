//! Antigravity's hooks: `streams.agy_event`, `agy_session.show`, `outcome` and `tool_phrase`.

use crate::{failed, filled, phrase, show, space, text};
use meridian_proto::{Line, Rows, Skipped, State};
use serde_json::Value;

/// Shown until the owner has answered, whatever the hooks report meanwhile.
const TRUST: &str = "Antigravity asks whether to trust this folder. Answer in its terminal.";
const CONTINUING: &str = "Antigravity is continuing.";
/// How the gate's answer begins when the command uses Meridian's Linear key; its other answer is that it failed.
const KEY_HELD: &str = "This command uses Meridian's own Linear key";

pub fn follow(rows: &mut Rows, line: &Line) {
    let event = &line.event;
    let Some(session) = line.session.as_deref() else {
        return;
    };
    // A subagent has its own conversation. The terminal follows the one the owner talks to.
    if filled(event, "rootConversationId").is_some_and(|root| root != session) {
        return;
    }
    if let Some(row) = &mut rows.activity {
        row.session = Some(session.to_owned());
        if let Some(path) = text(event, "transcriptPath") {
            row.transcript = Some(path.to_owned());
        }
    }
    let see = |rows: &mut Rows, state, detail: &str| match line.untrusted {
        true => show(rows, State::NeedsYou, TRUST),
        false => show(rows, state, detail),
    };
    let decision = line.decision.clone().unwrap_or_default();
    match text(event, "hookEventName").unwrap_or_default() {
        "SessionStart" => see(rows, State::Ready, "Antigravity is ready for a prompt."),
        "PreToolUse" => {
            let tool = tool_phrase(event);
            rows.tool = Some((session.to_owned(), tool.clone()));
            match &decision.output {
                Some(held) if text(held, "reason").is_some_and(|why| why.starts_with(KEY_HELD)) => {
                    let detail =
                        "Approve or reject the agent's command that uses Meridian's Linear key.";
                    see(rows, State::NeedsYou, detail);
                }
                Some(_) => {
                    let detail =
                        "Approve or reject the agent's command; Meridian could not check it.";
                    see(rows, State::NeedsYou, detail);
                }
                None => see(rows, State::Working, &format!("Antigravity: {tool}")),
            }
        }
        "PostToolUse" => see(rows, State::Working, CONTINUING),
        "PreInvocation" if event.get("invocationNum").and_then(Value::as_i64) == Some(0) => {
            rows.tool = None;
            see(
                rows,
                State::Working,
                "Antigravity is working on your request.",
            );
        }
        "PreInvocation" => {
            // The model runs again, so a held command was answered.
            let held = rows.activity.as_ref().is_some_and(|row| {
                row.state == State::NeedsYou
                    && row.detail.as_deref().is_some_and(|detail| detail != TRUST)
            });
            if held {
                see(rows, State::Working, CONTINUING);
            }
        }
        "Stop" if line.skipped != Some(Skipped::Turn) => {
            let (state, detail) = match (&line.handoff, decision.state) {
                (Some(handoff), _) => {
                    let detail = handoff.detail.clone().unwrap_or_default();
                    (handoff.state.unwrap_or(State::Review), detail)
                }
                // Sent back to work by a rule: the turn goes on.
                (None, Some(state)) => {
                    return see(rows, state, decision.detail.as_deref().unwrap_or_default());
                }
                (None, None) => match outcome(event) {
                    // Python captures every finished turn first. When that failed, it wrote nothing.
                    (State::Review, _) if line.failed.is_some() => return,
                    end => end,
                },
            };
            rows.tool = None;
            see(rows, state, &detail);
            if state == State::NeedsYou {
                failed(rows, &detail);
            }
        }
        _ => {}
    }
}

/// How a turn ended when it left nothing to hand off.
fn outcome(event: &Value) -> (State, String) {
    match text(event, "terminationReason").unwrap_or_default() {
        "USER_CANCELED" => (State::Ready, "Turn interrupted.".to_owned()),
        reason @ ("ERROR"
        | "MAX_INVOCATIONS"
        | "MAX_FORCED_INVOCATIONS"
        | "MAX_TOKEN_BUDGET_EXCEEDED") => {
            let error = text(event, "error").unwrap_or_default().trim_matches(space);
            let stopped = || {
                format!(
                    "Antigravity stopped: {}.",
                    reason.replace('_', " ").to_lowercase()
                )
            };
            let detail = if error.is_empty() {
                stopped()
            } else {
                error.to_owned()
            };
            (State::NeedsYou, detail)
        }
        _ => (State::Review, "Antigravity finished its turn.".to_owned()),
    }
}

fn tool_phrase(event: &Value) -> String {
    let call = event.get("toolCall").unwrap_or(&Value::Null);
    let summary = call
        .get("args")
        .and_then(|args| filled(args, "toolSummary"));
    phrase(&match (summary, filled(call, "name").unwrap_or("a tool")) {
        (Some(summary), _) => summary.to_owned(),
        (None, "run_command") => "Running a command".to_owned(),
        (None, "view_file") => "Reading files".to_owned(),
        (None, "grep_search") => "Searching code".to_owned(),
        (None, name) => format!("Using {name}"),
    })
}
