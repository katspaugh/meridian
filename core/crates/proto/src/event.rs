//! One agent event with the rows around it: a line of the event log that `Sources/event_log.py` writes, and what the
//! hook client sends the core. Rows are arrays there, in the order of the fields here.

use crate::{Reason, State};
use serde::{Deserialize, Serialize, Serializer};
use serde_json::Value;

/// What the event log ends a text with that it cut.
pub const CUT: &str = "…[cut]";

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Line {
    pub version: u32,
    /// When the event arrived, in Unix seconds.
    pub time: f64,
    /// How long Python took to handle it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub seconds: Option<f64>,
    pub provider: Provider,
    pub terminal: String,
    /// What wrote a recorded change, such as "open-terminal". Only lines of `Provider::Meridian` have it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
    pub session: Option<String>,
    pub event: Value,
    /// What a gate, a rule, a sub-workstream or the Manager decided. Without a state, the event decides.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub decision: Option<Decision>,
    /// What the capture of a finished turn made of it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub handoff: Option<Decision>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub skipped: Option<Skipped>,
    /// Antigravity's trust question is open and hides every state.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub untrusted: bool,
    /// Missing when a gate refused the call before any row was read.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub before: Option<Rows>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub after: Option<Rows>,
    /// The error that ended Python's handling of the event. Part of it may have been written.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub failed: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Provider {
    Claude,
    Agy,
    OpenCode,
    Codex,
    Shell,
    /// A write of Meridian's own that no agent's event led to. Its event is empty, and `after` is right by definition.
    Meridian,
}

/// Why an event left the terminal's state alone.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Skipped {
    /// It came from another process than the terminal's agent.
    Event,
    /// The terminal went on to another turn or process before the state was written.
    Turn,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Decision {
    pub state: Option<State>,
    pub detail: Option<String>,
    /// What the agent is answered.
    pub output: Option<Value>,
}

/// The rows an event may change. `None`: there is no such row.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Rows {
    pub activity: Option<Activity>,
    /// The detail the reason was written for, and the reason.
    pub reason: Option<(String, Reason)>,
    /// The running tool's session, and its line.
    pub tool: Option<(String, String)>,
    /// The row of the subagent the event is about.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub agent: Option<Agent>,
}

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct Activity {
    pub session: Option<String>,
    pub state: State,
    pub detail: Option<String>,
    pub transcript: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Deserialize)]
pub struct Agent {
    pub role: Option<String>,
    pub state: State,
    pub path: Option<String>,
    pub result: Option<String>,
}

impl Serialize for Activity {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        (&self.session, self.state, &self.detail, &self.transcript).serialize(serializer)
    }
}

impl Serialize for Agent {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        (&self.role, self.state, &self.path, &self.result).serialize(serializer)
    }
}

impl Line {
    /// A line of the event log. An agent that cuts its own texts can leave half of a surrogate pair, which Python
    /// writes as it is and which is not a character; it is read as U+FFFD.
    pub fn parse(text: &str) -> serde_json::Result<Line> {
        serde_json::from_str(text)
            .or_else(|error| serde_json::from_str(&whole_characters(text)).map_err(|_| error))
    }
}

/// The JSON text with every `\uD800`–`\uDFFF` that is not part of a pair replaced by `\uFFFD`.
pub fn whole_characters(text: &str) -> String {
    let unit = |at: usize| {
        let digits = text.get(at..at + 6)?.strip_prefix("\\u")?;
        u16::from_str_radix(digits, 16).ok()
    };
    let (mut out, mut at) = (String::with_capacity(text.len()), 0);
    while let Some(found) = text[at..].find('\\') {
        out.push_str(&text[at..at + found]);
        at += found;
        let length = match (unit(at), unit(at + 6)) {
            (Some(0xD800..=0xDBFF), Some(0xDC00..=0xDFFF)) => 12,
            (Some(0xD800..=0xDFFF), _) => {
                out.push_str("\\ufffd");
                at += 6;
                continue;
            }
            (Some(_), _) => 6,
            // Another escape: the backslash and the character after it.
            (None, _) => 1 + text[at + 1..].chars().next().map_or(0, char::len_utf8),
        };
        out.push_str(&text[at..at + length]);
        at += length;
    }
    out.push_str(&text[at..]);
    out
}
