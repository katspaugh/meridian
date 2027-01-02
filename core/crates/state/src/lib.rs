//! What an agent's event makes of its terminal's rows. No I/O, and no judgement of its own: what a gate, the Manager, a
//! rule or a review decided comes with the event.
//!
//! It follows the Python bridge exactly, oddities included, and `tests/python.rs` compares the two on every kind of
//! event. A text the event log cut stays cut.

mod agy;
mod claude;
pub mod compare;
mod opencode;

pub use claude::{
    WORKING, answered, asks, compacted, ended, goes_on, in_turn, interrupted, stopped,
};

use meridian_proto::{Line, Provider, Reason, Rows, Skipped, State};
use serde_json::Value;

/// Another number for every other reducer: what the shadow found out about one says nothing about the next.
pub const VERSION: u64 = {
    let sources: [&[u8]; 5] = [
        include_bytes!("lib.rs"),
        include_bytes!("agy.rs"),
        include_bytes!("claude.rs"),
        include_bytes!("compare.rs"),
        include_bytes!("opencode.rs"),
    ];
    // FNV-1a.
    let (mut hash, mut file) = (0xcbf2_9ce4_8422_2325u64, 0);
    while file < sources.len() {
        let mut at = 0;
        while at < sources[file].len() {
            hash = (hash ^ sources[file][at] as u64).wrapping_mul(0x0100_0000_01b3);
            at += 1;
        }
        file += 1;
    }
    hash
};

/// The rows after the event. A recorded change is not judged: it gives the columns it wrote.
pub fn reduce(before: &Rows, line: &Line) -> Rows {
    let mut rows = before.clone();
    if line.skipped != Some(Skipped::Event) {
        match line.provider {
            Provider::Claude => claude::follow(&mut rows, line),
            Provider::Agy => agy::follow(&mut rows, line),
            Provider::OpenCode => opencode::follow(&mut rows, line),
            Provider::Codex | Provider::Shell => {} // They send no events yet.
            Provider::Meridian => compare::write(&mut rows, line),
        }
    }
    rows
}

/// Write the terminal's state and detail, if it has a row. A change of either drops the reason, as the database's
/// trigger `activity_reasons_follow` does.
fn show(rows: &mut Rows, state: State, detail: &str) {
    if let Some(activity) = &mut rows.activity
        && (activity.state != state || activity.detail.as_deref() != Some(detail))
    {
        activity.state = state;
        activity.detail = Some(detail.to_owned());
        rows.reason = None;
    }
}

fn failed(rows: &mut Rows, detail: &str) {
    rows.reason = Some((detail.to_owned(), Reason::Error));
}

/// A text field of the event, also when it is empty.
fn text<'a>(event: &'a Value, name: &str) -> Option<&'a str> {
    event.get(name)?.as_str()
}

/// A text field that says something.
fn filled<'a>(event: &'a Value, name: &str) -> Option<&'a str> {
    text(event, name).filter(|text| !text.is_empty())
}

/// What Python counts as white space.
fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn first(text: &str, characters: usize) -> &str {
    match text.char_indices().nth(characters) {
        Some((end, _)) => &text[..end],
        None => text,
    }
}

/// The running tool's line: one row of at most 100 characters.
fn phrase(text: &str) -> String {
    let words: Vec<&str> = text.split(space).filter(|word| !word.is_empty()).collect();
    first(&words.join(" "), 100).to_owned()
}
