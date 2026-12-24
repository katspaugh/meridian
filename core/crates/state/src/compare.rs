//! What `replay` and the core's shadow compare: a terminal's rows field by field, and which events explain a value
//! together.

use crate::{filled, reduce, text};
use meridian_proto::event::CUT;
use meridian_proto::{Line, Provider, Rows, State};

pub const FIELDS: [&str; 10] = [
    "session",
    "state",
    "detail",
    "transcript",
    "reason",
    "tool",
    "subagent role",
    "subagent state",
    "subagent path",
    "subagent result",
];
/// The first field of the subagent's row, which only a subagent's lines hold.
pub const SUBAGENT: usize = 6;

pub type Texts = [Option<String>; FIELDS.len()];
/// The conversation and id of the subagent an event is about.
pub type Subagent = Option<(Option<String>, String)>;

/// The rows as one text per field. The word before each text tells an empty column from a missing row.
pub fn texts(rows: &Rows) -> Texts {
    let (activity, agent) = (rows.activity.as_ref(), rows.agent.as_ref());
    let column = |text: &Option<String>| match text {
        Some(text) => format!("text {text}"),
        None => "null".to_owned(),
    };
    [
        activity.map(|row| column(&row.session)),
        activity.map(|row| row.state.word().to_owned()),
        activity.map(|row| column(&row.detail)),
        activity.map(|row| column(&row.transcript)),
        rows.reason
            .as_ref()
            .map(|(detail, reason)| format!("{} {detail}", reason.word())),
        rows.tool
            .as_ref()
            .map(|(session, phrase)| format!("{session} {phrase}")),
        agent.map(|row| column(&row.role)),
        agent.map(|row| row.state.word().to_owned()),
        agent.map(|row| column(&row.path)),
        agent.map(|row| column(&row.result)),
    ]
}

/// Whether two texts are the same as far as the event log kept them.
pub fn same(one: &Option<String>, other: &Option<String>) -> bool {
    if one == other {
        return true;
    }
    let (Some(one), Some(other)) = (one, other) else {
        return false;
    };
    match (one.strip_suffix(CUT), other.strip_suffix(CUT)) {
        (Some(one), Some(other)) => one.starts_with(other) || other.starts_with(one),
        (Some(cut), None) => other.starts_with(cut),
        (None, Some(cut)) => one.starts_with(cut),
        (None, None) => false,
    }
}

/// Give one of FIELDS the value it has in `from`. A row that only one of the two has comes or goes whole.
pub fn take(rows: &mut Rows, from: &Rows, field: usize) {
    match (field, &mut rows.activity, &from.activity) {
        (0, Some(row), Some(from)) => row.session = from.session.clone(),
        (1, Some(row), Some(from)) => row.state = from.state,
        (2, Some(row), Some(from)) => row.detail = from.detail.clone(),
        (3, Some(row), Some(from)) => row.transcript = from.transcript.clone(),
        (0..=3, row, from) => *row = from.clone(),
        _ => {}
    }
    match (field, &mut rows.agent, &from.agent) {
        (6, Some(row), Some(from)) => row.role = from.role.clone(),
        (7, Some(row), Some(from)) => row.state = from.state,
        (8, Some(row), Some(from)) => row.path = from.path.clone(),
        (9, Some(row), Some(from)) => row.result = from.result.clone(),
        (6..=9, row, from) => *row = from.clone(),
        _ => {}
    }
    match field {
        4 => rows.reason = from.reason.clone(),
        5 => rows.tool = from.tool.clone(),
        _ => {}
    }
}

/// What a recorded change wrote: the fields that differ between its two sides.
pub(crate) fn write(rows: &mut Rows, line: &Line) {
    if let (Some(before), Some(after)) = (&line.before, &line.after) {
        let (old, new) = (texts(before), texts(after));
        for field in (0..FIELDS.len()).filter(|&field| old[field] != new[field]) {
            take(rows, after, field);
        }
    }
}

pub fn subagent(line: &Line) -> Subagent {
    filled(&line.event, "agent_id").map(|agent| (line.session.clone(), agent.to_owned()))
}

/// The rows of `event` after `other`, an event of the same terminal that may be about another subagent.
fn after(rows: &Rows, event: &Line, other: &Line) -> Rows {
    let mut made = reduce(rows, other);
    if subagent(event) != subagent(other) {
        made.agent = rows.agent.clone();
    }
    made
}

/// Whether `line` is a recorded change that was written after `than`, another one. The time of a change is taken with the
/// database's write lock, so it gives their true order. Their lines and ends may have another.
pub fn later(line: &Line, than: &Line) -> bool {
    let changes = [line, than].map(|line| line.provider == Provider::Meridian);
    changes == [true, true] && line.time > than.time
}

/// The most events at the same time of which two are tried together. More are tried one by one.
const PAIRS: usize = 32;

/// Which of these fields have the value they have in `seen` when `event` ran at the same time as `others`: the reducer
/// gives it for one or two of them together, in any order, or one of them failed in Python and left it. With `ended`, `event` itself has a place in that order too;
/// otherwise `seen` is what it found.
pub fn explained(
    rows: &Rows,
    event: &Line,
    ended: bool,
    others: &[Line],
    seen: &Rows,
    fields: &[usize],
) -> Vec<usize> {
    let (seen, mut left) = (texts(seen), fields.to_vec());
    // An event that failed may have written a part before that. And what a recorded change found, a hook beside it may
    // have written wrong: then that is the hook's difference, and no change without a line.
    let found = !ended && event.provider == Provider::Meridian;
    let others: Vec<&Line> = (others.iter())
        .filter(|other| !(found && later(other, event)))
        .collect();
    for other in &others {
        if let (Some(old), Some(new)) = (&other.before, &other.after) {
            let (old, new, own) = (texts(old), texts(new), subagent(event) == subagent(other));
            left.retain(|&field| {
                let wrote = other.failed.is_some() || found && old[field] != new[field];
                !wrote || field >= SUBAGENT && !own || !same(&seen[field], &new[field])
            });
        }
    }
    let mut try_order = |order: &[&Line]| {
        for place in 0..=order.len() {
            let mut order = order.to_vec();
            if ended {
                order.insert(place, event);
            } else if place > 0 {
                break;
            }
            let made = (order.iter()).fold(rows.clone(), |rows, line| after(&rows, event, line));
            let made = texts(&made);
            left.retain(|&field| !same(&seen[field], &made[field]));
        }
        left.is_empty()
    };
    let one = others.iter().any(|&other| try_order(&[other]));
    if !one && others.len() <= PAIRS {
        let mut pairs = others
            .iter()
            .flat_map(|&first| others.iter().map(move |&second| [first, second]));
        pairs.any(|[first, second]| !std::ptr::eq(first, second) && try_order(&[first, second]));
    }
    (fields.iter().copied())
        .filter(|field| !left.contains(field))
        .collect()
}

/// The event's name for a report. Agents and writers use a few fixed words; anything else may be a text.
pub fn name(line: &Line) -> &str {
    let name = match line.provider {
        Provider::Meridian => line.source.as_deref(),
        _ => text(&line.event, "hook_event_name").or(text(&line.event, "hookEventName")),
    };
    let word = |name: &&str| {
        (1..=40).contains(&name.len())
            && (name.chars()).all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    };
    let state = || {
        let state = line.event.get("state")?;
        let state: State = serde_json::from_value(state.clone()).ok()?;
        Some(state.word())
    };
    name.filter(word).or_else(state).unwrap_or("?")
}

/// The terminal's id for a report, on the same terms.
pub fn terminal(id: &str) -> &str {
    let plain = |c: char| c.is_ascii_alphanumeric() || "-_.".contains(c);
    if (1..=64).contains(&id.len()) && id.chars().all(plain) {
        id
    } else {
        "?"
    }
}
