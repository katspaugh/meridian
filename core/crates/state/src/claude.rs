//! Claude Code's hooks: `streams._hook`, `subagents.record` and `manager_store.tool_phrase`.

use crate::{failed, filled, first, phrase, show, text};
use meridian_proto::{Agent, Line, Reason, Rows, Skipped, State};
use serde_json::Value;

/// How Meridian's own lines began while it reviewed a request, in rows written without a reason.
const REVIEWING: [&str; 2] = ["Meridian is ", "The manager is "];

pub const WORKING: &str = "Claude is working on your request.";
const INTERRUPTED: &str = "Turn interrupted.";

/// Whether the owner ended Claude's turn: `activity_writes.interrupted`. When Claude may go on, the line of an Esc says
/// that it was skipped, and that of a refusal has the decision that Claude is at work.
pub fn interrupted(event: &Value) -> bool {
    stopped(event)
        || text(event, "hook_event_name") == Some("Interrupt")
            && text(event, "reason") == Some("permission_denied")
}

/// Whether it was with Esc or Ctrl+C while the turn ran, and not in a permission prompt.
pub fn stopped(event: &Value) -> bool {
    text(event, "hook_event_name") == Some("Interrupt") && text(event, "reason") == Some("stop")
}

/// Whether Claude's turn goes on, by the terminal's rows: `activity_writes.in_turn`. The end of a turn takes the running
/// tool away.
pub fn in_turn(rows: &Rows) -> bool {
    rows.activity.as_ref().is_some_and(|row| {
        row.state == State::Working || row.state == State::NeedsYou && rows.tool.is_some()
    })
}

/// Whether the rows say that an Interrupt has ended Claude's turn.
pub fn ended(rows: &Rows) -> bool {
    (rows.activity.as_ref())
        .is_some_and(|row| row.state == State::Ready && row.detail.as_deref() == Some(INTERRUPTED))
}

/// Whether a tool that begins shows that Claude goes on after an Interrupt, with a prompt whose own hook the Interrupt
/// overtook, so that it was late: `activity_writes.claude_tool`. A subagent in the background goes on by itself. The line of
/// a tool of the prompt that the Interrupt ended says that it was skipped.
pub fn goes_on(rows: &Rows, event: &Value) -> bool {
    text(event, "hook_event_name") == Some("PreToolUse")
        && filled(event, "agent_id").is_none()
        && filled(event, "prompt_id").is_some()
        && ended(rows)
}

/// Whether the rows show a permission prompt or a question of Claude's own.
pub fn asks(rows: &Rows) -> bool {
    let shown = rows
        .activity
        .as_ref()
        .filter(|row| row.state == State::NeedsYou);
    let shown = shown.map(|row| row.detail.as_deref().unwrap_or_default());
    matches!(&rows.reason, Some((detail, Reason::Permission | Reason::Question)) if shown == Some(detail.as_str()))
}

/// Whether the turn has ended before the refusal's hook got here: `activity_writes.answered`.
pub fn answered(rows: &Rows) -> bool {
    let asks = rows.activity.as_ref().is_some_and(|row| {
        let shown = row.detail.as_deref().unwrap_or_default();
        row.state == State::NeedsYou
            && matches!(&rows.reason, Some((detail, Reason::Permission)) if detail == shown)
    });
    !asks && !in_turn(rows)
}

/// Whether Claude has only compacted its context, by itself, in a turn that goes on. After /compact none does.
pub fn compacted(rows: &Rows, event: &Value) -> bool {
    text(event, "hook_event_name") == Some("SessionStart")
        && text(event, "source") == Some("compact")
        && in_turn(rows)
}

pub fn follow(rows: &mut Rows, line: &Line) {
    let event = &line.event;
    let name = text(event, "hook_event_name").unwrap_or_default();
    let tool = text(event, "tool_name").unwrap_or_default();
    let subagent = filled(event, "agent_id").is_some();
    let decision = line.decision.clone().unwrap_or_default();
    // A terminal that was started again has another conversation; the old one's last events may still come. (Claude's
    // events after /clear carry another id than their hook, and Python drops them before they are recorded.)
    let current = rows
        .activity
        .as_ref()
        .is_some_and(|row| row.session.is_some() && row.session == line.session)
        && line.skipped != Some(Skipped::Turn)
        && !compacted(rows, event);
    if current {
        match name {
            "PreToolUse" => {
                rows.tool = line
                    .session
                    .clone()
                    .map(|session| (session, tool_phrase(event)));
                if goes_on(rows, event) {
                    show(rows, State::Working, WORKING);
                }
            }
            "Stop" | "StopFailure" | "SessionStart" | "UserPromptSubmit" if !subagent => {
                rows.tool = None
            }
            "Interrupt" if interrupted(event) && !subagent => rows.tool = None,
            _ => {}
        }
    }
    // PreToolUse comes for every tool; only questions and plans wait for the owner.
    let waits = match name {
        "PreToolUse" => matches!(tool, "AskUserQuestion" | "ExitPlanMode"),
        "Interrupt" => interrupted(event),
        _ => true,
    };
    if subagent {
        // Its row is kept by the event's session, whatever conversation the terminal is in now.
        if waits && decision.output.is_none() {
            record(rows, event, name);
        }
        return;
    }
    if !current || decision.state.is_none() && !waits || name == "Notification" && reviewing(rows) {
        return;
    }
    let decided = decision
        .state
        .map(|state| (state, decision.detail.unwrap_or_default()));
    let own = decided.is_none();
    let Some((mut state, mut detail)) = decided.or_else(|| says(event, name, tool)) else {
        return; // Not an event of ours.
    };
    if name == "Stop" && state == State::Review {
        if let Some(handoff) = &line.handoff {
            state = handoff.state.unwrap_or(state);
            detail = handoff.detail.clone().unwrap_or_default();
        } else if line.failed.is_some() {
            return; // Python captures every finished turn first. When that failed, it wrote nothing.
        }
    }
    if name != "Stop" {
        detail = first(&detail, 2000).to_owned(); // A finished turn's reply is kept whole.
    }
    show(rows, state, &detail);
    if let (Some(row), Some(path)) = (&mut rows.activity, text(event, "transcript_path")) {
        row.transcript = Some(path.to_owned());
    }
    // A decision has no reason: its own text tells the owner.
    let why = if own && state == State::NeedsYou {
        reason(event, name)
    } else {
        None
    };
    rows.reason = why.map(|why| (detail.clone(), why));
    if name == "StopFailure" {
        failed(rows, &detail);
    }
}

/// The state and detail an event gives by itself.
fn says(event: &Value, name: &str, tool: &str) -> Option<(State, String)> {
    let (state, detail) = match name {
        "SessionStart" => (State::Ready, "Claude is ready for a prompt."),
        "UserPromptSubmit" => (State::Working, WORKING),
        "PermissionRequest" => {
            return Some((State::NeedsYou, format!("Permission requested for {tool}.")));
        }
        "PermissionDenied" => (
            State::Working,
            "Claude is continuing after auto mode blocked an action.",
        ),
        "PreToolUse" => return Some((State::NeedsYou, format!("Claude is waiting for {tool}."))),
        "Notification" => (
            State::NeedsYou,
            text(event, "message").unwrap_or("Permission requested."),
        ),
        "PostToolUse" => (State::Working, "Claude is continuing."),
        "PostToolUseFailure" => (State::Working, "Claude is continuing after a tool error."),
        "Stop" => (
            State::Review,
            filled(event, "last_assistant_message").unwrap_or("Claude finished its turn."),
        ),
        "StopFailure" => (
            State::NeedsYou,
            filled(event, "error_details").unwrap_or("Claude stopped with an error."),
        ),
        "Interrupt" => (State::Ready, INTERRUPTED),
        _ => return None,
    };
    Some((state, detail.to_owned()))
}

fn reason(event: &Value, name: &str) -> Option<Reason> {
    match name {
        "PermissionRequest" => Some(Reason::Permission),
        "PreToolUse" => Some(Reason::Question),
        "Notification" => match text(event, "notification_type")? {
            "permission_prompt" => Some(Reason::Permission),
            "elicitation_dialog" => Some(Reason::Question),
            _ => None,
        },
        _ => None,
    }
}

/// Whether Meridian is handling the terminal's request, so that the prompt's notification must wait.
fn reviewing(rows: &Rows) -> bool {
    let shown = rows
        .activity
        .as_ref()
        .and_then(|row| row.detail.as_deref())
        .unwrap_or_default();
    match &rows.reason {
        Some((detail, why)) if detail == shown => *why == Reason::Reviewing,
        _ => REVIEWING.iter().any(|start| shown.starts_with(start)),
    }
}

/// Follow a subagent. One that finished stays finished until it starts again: its last tool results may come late.
fn record(rows: &mut Rows, event: &Value, name: &str) {
    let state = match name {
        "SubagentStart" | "PostToolUse" | "PostToolUseFailure" => State::Working,
        "SubagentStop" => State::Finished,
        "PermissionRequest" | "PreToolUse" => State::NeedsYou,
        _ => return,
    };
    let old = rows.agent.take();
    let finished = old
        .as_ref()
        .is_some_and(|agent| agent.state == State::Finished);
    let (role, path, result) =
        old.map_or((None, None, None), |old| (old.role, old.path, old.result));
    let new = |name: &str, old: Option<String>| text(event, name).map(str::to_owned).or(old);
    rows.agent = Some(Agent {
        role: new("agent_type", role),
        state: if finished && name != "SubagentStart" {
            State::Finished
        } else {
            state
        },
        path: new("agent_transcript_path", path),
        result: new("last_assistant_message", result),
    });
}

fn tool_phrase(event: &Value) -> String {
    let input = event.get("tool_input").unwrap_or(&Value::Null);
    let path = filled(input, "file_path")
        .or(filled(input, "path"))
        .unwrap_or_default();
    // The last part, as pathlib's `name` gives it.
    let file = path
        .split('/')
        .rfind(|part| !matches!(*part, "" | "."))
        .unwrap_or("files");
    let description = filled(input, "description");
    let said = match text(event, "tool_name").unwrap_or_default() {
        "Read" => format!("Reading {file}"),
        "Edit" => format!("Editing {file}"),
        "Write" => format!("Writing {file}"),
        "Grep" => "Searching code".to_owned(),
        "Glob" => "Finding files".to_owned(),
        "WebSearch" => "Searching the web".to_owned(),
        "WebFetch" => "Reading a web page".to_owned(),
        "Agent" => format!("Delegating: {}", description.unwrap_or("a task")),
        "Bash" => description.unwrap_or("Running a command").to_owned(),
        tool => format!("Using {tool}"),
    };
    let who = if filled(event, "agent_id").is_some() {
        "subagent: "
    } else {
        ""
    };
    phrase(&format!("{who}{said}"))
}
