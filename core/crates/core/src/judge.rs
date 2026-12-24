//! What one event makes of the shadow's own rows, and which of Python's values that does not explain. No I/O.
//!
//! The rule is `replay`'s, from the shadow's own rows instead of the line's: a value is explained when the reducer gives
//! it for the event alone, or for the event together with others that ran at the same time.

use meridian_proto::{Line, Provider, Rows};
use meridian_state::compare::{self, FIELDS, SUBAGENT, explained, same, take, texts};
use meridian_state::reduce;

/// Numbers of FIELDS, one bit each.
pub type Fields = u32;

pub fn names(fields: Fields) -> String {
    let named = (0..FIELDS.len()).filter(|field| fields & 1 << field != 0);
    named
        .map(|field| FIELDS[field])
        .collect::<Vec<_>>()
        .join(", ")
}

/// The rows after the last event that ended before this one began.
pub struct Known {
    pub own: Rows,
    pub python: Rows,
    /// If that was a recorded change: the hooks beside it that ended first. A change holds the rows as it wrote them, not
    /// as it ended, so one of these may have written after it.
    pub beside: Vec<Line>,
}

#[derive(Debug, PartialEq)]
pub struct Judged {
    /// The shadow's rows after the event.
    pub own: Rows,
    /// The fields to which Python gave another value.
    pub differs: Fields,
    /// The fields that were written before the event by something that left no line.
    pub unrecorded: Fields,
}

/// When an event ended, in Unix seconds.
pub fn end(line: &Line) -> f64 {
    line.time + line.seconds.unwrap_or(0.0)
}

/// `terminal` and `subagent` are None when nothing is known yet: then the event's own `before` is the start.
/// None if the line lacks its rows.
pub fn judge(
    line: &Line,
    terminal: Option<&Known>,
    subagent: Option<&Known>,
    others: &[Line],
) -> Option<Judged> {
    let (before, after) = (line.before.as_ref()?, line.after.as_ref()?);
    let (mut found, mut unrecorded) = (before.clone(), 0);
    let shown = texts(before);
    for (fields, known) in [(0..SUBAGENT, terminal), (SUBAGENT..FIELDS.len(), subagent)] {
        let Some(known) = known else { continue };
        let (own, python) = (texts(&known.own), texts(&known.python));
        let changed: Vec<usize> = fields
            .filter(|&field| !same(&shown[field], &own[field]))
            .collect();
        // Written by an event that had not ended yet.
        let meanwhile = explained(
            &known.own,
            line,
            false,
            &[others, &known.beside].concat(),
            before,
            &changed,
        );
        for field in changed {
            if meanwhile.contains(&field) {
                continue;
            } else if shown[field] == python[field] {
                // Nobody wrote it since: an earlier mistake of the reducer, which goes on.
                take(&mut found, &known.own, field);
            } else {
                unrecorded |= 1 << field;
            }
        }
    }
    let (mut own, mut differs) = (reduce(&found, line), 0);
    let (made, shown) = (texts(&own), texts(after));
    let wrong: Vec<usize> = (0..FIELDS.len())
        .filter(|&field| !same(&made[field], &shown[field]))
        .collect();
    let together = explained(&found, line, true, others, after, &wrong);
    for field in wrong {
        if together.contains(&field) {
            take(&mut own, after, field);
        } else {
            differs |= 1 << field;
        }
    }
    if line.failed.is_some() {
        differs = 0; // Part of it may have been written: there is nothing to compare.
    }
    if line.failed.is_some() || line.provider == Provider::Meridian {
        own = after.clone();
        // Other changes were written after this one, but ended first.
        let mut later: Vec<&Line> = (others.iter())
            .filter(|other| compare::later(other, line) && end(other) <= end(line))
            .collect();
        later.sort_by(|a, b| a.time.total_cmp(&b.time));
        own = (later.iter()).fold(own, |own, other| reduce(&own, other));
    }
    Some(Judged {
        own,
        differs,
        unrecorded,
    })
}
