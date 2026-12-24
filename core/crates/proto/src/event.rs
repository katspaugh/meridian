//! One agent event with the terminal's rows around it: a line of `Sources/event_log.py`, and what `meridian hook`
//! sends to the core.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::{Reason, State};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Claude,
    Agy,
    OpenCode,
    Codex,
    Shell,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Line {
    pub version: u32,
    /// Seconds since 1970.
    pub time: f64,
    pub provider: Provider,
    pub terminal: String,
    pub session: Option<String>,
    pub event: Value,
    /// What a gate, the Manager or a rule decided outside the reducer. Absent: nobody has judged the event yet.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub decision: Option<Decision>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub handoff: Option<Decision>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub before: Option<Rows>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub after: Option<Rows>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub failed: Option<String>,
}

/// With every field empty: whoever decided left the call to the owner, and nobody else may approve it.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Decision {
    pub state: Option<State>,
    pub detail: Option<String>,
    pub output: Option<Value>,
}

/// The rows an event may change. None: the row does not exist.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Rows {
    pub activity: Option<Activity>,
    pub reason: Option<(String, Reason)>,
    /// Session and phrase of the running tool.
    pub tool: Option<(String, String)>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent: Option<Agent>,
}

/// Session, state, detail and transcript.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Activity(
    pub Option<String>,
    pub State,
    pub Option<String>,
    pub Option<String>,
);

/// Role, state, path and result of a subagent.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Agent(
    pub Option<String>,
    pub State,
    pub Option<String>,
    pub Option<String>,
);
