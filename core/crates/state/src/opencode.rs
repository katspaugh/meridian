//! The OpenCode plugin's reports: `opencode_session.event`.

use crate::{failed, show, text};
use meridian_proto::{Line, Rows, Skipped, State};
use serde_json::Value;

pub fn follow(rows: &mut Rows, line: &Line) {
    let current = rows
        .activity
        .as_ref()
        .is_some_and(|row| row.session.is_some() && row.session == line.session);
    if !current || line.skipped == Some(Skipped::Turn) {
        return;
    }
    let state = text(&line.event, "state").and_then(State::from_word);
    let (Some(state), Some(detail)) = (state, text(&line.event, "detail")) else {
        return;
    };
    if !matches!(
        state,
        State::Working | State::NeedsYou | State::Ready | State::Review
    ) {
        return; // The plugin never reports the others, and Python refuses them.
    }
    let (state, detail) = match &line.handoff {
        Some(handoff) => (
            handoff.state.unwrap_or(state),
            handoff.detail.as_deref().unwrap_or_default(),
        ),
        // Python captures every finished turn first. When that failed, it wrote nothing.
        None if state == State::Review && line.failed.is_some() => return,
        None => (state, detail),
    };
    show(rows, state, detail);
    rows.reason = None;
    if line.event.get("failed").is_some_and(truthy) {
        failed(rows, detail);
    }
}

/// What Python counts as true.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}
