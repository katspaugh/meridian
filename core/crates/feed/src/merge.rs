//! The rules: the bridge's rows with the tables' part made anew, as `streams.streams` and `substreams.annotate` make it.

use std::collections::{BTreeMap, HashMap};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::path::{Path, PathBuf};

use meridian_proto::{Reason, ReviewStatus, State};
use serde::Deserialize;
use serde_json::value::RawValue;
use serde_json::{Value, json};

use crate::agents::{self, Files};
use crate::tables::{Facts, Tables};

/// `streams.ERROR_DETAILS`: how an error began in rows written without a reason.
const ERRORS: [&str; 2] = [
    "Claude stopped with an error.",
    "Codex encountered an error.",
];
/// `workstream_review.CAPTURE_ERROR`.
const CAPTURE_ERROR: &str = "Reviewer could not capture this change: ";

/// A JSON object whose values stay as they were written.
type Fields = BTreeMap<String, Box<RawValue>>;

/// What the rules need of a row that the bridge built.
#[derive(Deserialize)]
struct Row {
    id: String,
    state: String,
    terminals: Vec<Terminal>,
    #[serde(rename = "reviewHistory", default)]
    reviews: Vec<Review>,
    #[serde(rename = "reviewerPaused", default)]
    paused: bool,
    #[serde(rename = "queuedUpdates", default)]
    updates: i64,
    #[serde(rename = "parentStream", default)]
    parent: Option<String>,
}

#[derive(Deserialize)]
struct Terminal {
    id: String,
    provider: String,
    live: bool,
}

#[derive(Deserialize)]
struct Review {
    status: String,
    delivered: bool,
    /// The terminal and the conversation whose finished turn the findings wait for, when they wait.
    #[serde(default)]
    awaits: Option<(String, Option<String>)>,
}

/// The tables' part of a row.
#[derive(Clone, PartialEq)]
struct Part {
    state: String,
    detail: Option<String>,
    /// The fields of each terminal, in the row's order.
    terminals: Vec<Shown>,
    /// Of each review, whether its findings now wait for the agent.
    awaiting: Vec<bool>,
}

#[derive(Clone, PartialEq)]
struct Shown {
    state: String,
    detail: Option<String>,
    reason: Option<String>,
    failed: bool,
    session: Option<String>,
    native: bool,
    now: Option<(Option<String>, Value)>,
    agents: Vec<Value>,
}

struct Kept {
    text: Box<RawValue>,
    /// `None` when the row is not as this version knows it: then it stays as it is.
    row: Option<Row>,
    /// Before the sub-workstreams are looked at. `None` until it is made from the tables.
    own: Option<Part>,
    /// Of the text that the app has.
    sent: Option<u64>,
    /// What that text was made of. Unset when the bridge sent the row again.
    made: Option<Option<Part>>,
}

/// The bridge's rows and the tables, as each of them was last heard of.
pub struct Merger {
    views: PathBuf,
    order: Vec<String>,
    rows: HashMap<String, Kept>,
    tables: Option<Tables>,
    files: Files,
}

impl Merger {
    pub fn new(home: &Path) -> Merger {
        Merger {
            views: home.join("views"),
            order: Vec::new(),
            rows: HashMap::new(),
            tables: None,
            files: Files::default(),
        }
    }

    /// The bridge's rows: the ids of all, and those that changed.
    pub fn rows(
        &mut self,
        order: Vec<String>,
        changed: Vec<Box<RawValue>>,
    ) -> serde_json::Result<()> {
        #[derive(Deserialize)]
        struct Named {
            id: String,
        }
        for text in changed {
            let Named { id } = serde_json::from_str(text.get())?;
            let sent = self.rows.get(&id).and_then(|kept| kept.sent);
            let row = serde_json::from_str(text.get()).ok();
            let kept = Kept {
                text,
                row,
                own: None,
                sent,
                made: None,
            };
            self.rows.insert(id, kept);
        }
        if self.rows.len() > order.len() {
            let listed: std::collections::HashSet<&String> = order.iter().collect();
            self.rows.retain(|id, _| listed.contains(id));
        }
        self.order = order;
        Ok(())
    }

    /// The tables as they are now. `None`: every row is as the bridge built it.
    pub fn tables(&mut self, tables: Option<Tables>) {
        let none = Facts::default();
        for kept in self.rows.values_mut() {
            let (Some(row), Some(old), Some(new)) = (&kept.row, &self.tables, &tables) else {
                kept.own = None;
                continue;
            };
            let same = |key: &str| old.get(key).unwrap_or(&none) == new.get(key).unwrap_or(&none);
            let reviewed = row
                .reviews
                .iter()
                .filter_map(|review| review.awaits.as_ref());
            if !(row.terminals.iter()).all(|terminal| same(&terminal.id))
                || !reviewed.into_iter().all(|(owner, _)| same(owner))
            {
                kept.own = None;
            }
        }
        self.tables = tables;
    }

    /// The ids of all rows.
    pub fn order(&self) -> &[String] {
        &self.order
    }

    /// The rows that are not as they were at the last call, in their order.
    pub fn changed(&mut self) -> Vec<Box<RawValue>> {
        let mut parts = self.parts();
        let mut changed = Vec::new();
        for id in &self.order {
            let Some(kept) = self.rows.get_mut(id) else {
                continue;
            };
            let part = parts.remove(id);
            if kept.made.as_ref() == Some(&part) {
                continue;
            }
            // A row that cannot be put together again stays as it is.
            let text = (part.as_ref())
                .and_then(|part| with(&kept.text, part).ok())
                .unwrap_or_else(|| kept.text.clone());
            kept.made = Some(part);
            let mut hash = DefaultHasher::new();
            text.get().hash(&mut hash);
            let hash = Some(hash.finish());
            if kept.sent != hash {
                kept.sent = hash;
                changed.push(text);
            }
        }
        changed
    }

    /// The part of each row, with what its sub-workstreams make of it.
    fn parts(&mut self) -> HashMap<String, Part> {
        let Some(tables) = &self.tables else {
            return HashMap::new();
        };
        let mut parts = HashMap::new();
        let mut children = HashMap::<&str, Vec<&str>>::new();
        for id in &self.order {
            let Some(kept) = self.rows.get_mut(id) else {
                continue;
            };
            let Some(row) = &kept.row else { continue };
            let own = kept
                .own
                .get_or_insert_with(|| part(row, tables, &self.views, &mut self.files));
            parts.insert(id.clone(), own.clone());
        }
        let rows: Vec<&Row> = (self.order.iter())
            .filter_map(|id| self.rows.get(id)?.row.as_ref())
            .collect();
        for row in &rows {
            if let Some(parent) = row.parent.as_deref().filter(|parent| !parent.is_empty()) {
                children.entry(parent).or_default().push(&row.id);
            }
        }
        // In this order, and each with what became of those before it, as `annotate` does it.
        for row in rows {
            let state = &parts[&row.id].state;
            if state != State::Review.word() && state != State::Ready.word() {
                continue;
            }
            let ours = children.get(row.id.as_str()).into_iter().flatten();
            let working = ours
                .filter(|id| parts[**id].state == State::Working.word())
                .count();
            let part = parts.get_mut(&row.id).expect("it was put there");
            if working > 0 {
                part.state = State::Working.word().into();
                part.detail = Some(format!(
                    "Waiting on {working} sub-workstream{}",
                    s(working as i64)
                ));
            }
            if row.updates != 0 {
                part.detail = Some(format!(
                    "{} update{} for the parent",
                    row.updates,
                    s(row.updates)
                ));
            }
        }
        parts
    }
}

fn s(count: i64) -> &'static str {
    if count == 1 { "" } else { "s" }
}

fn part(row: &Row, tables: &Tables, views: &Path, files: &mut Files) -> Part {
    let none = Facts::default();
    let facts = |key: &str| tables.get(key).unwrap_or(&none);
    let terminals: Vec<Shown> = (row.terminals.iter())
        .map(|terminal| shown(terminal, facts(&terminal.id), views, files))
        .collect();
    let awaiting: Vec<bool> = (row.reviews.iter())
        .map(|review| {
            review.awaits.as_ref().is_some_and(|(owner, session)| {
                let facts = facts(owner);
                !facts.closed
                    && facts.activity.as_ref().is_some_and(|row| {
                        row.state == State::Review.word()
                            && session.is_some()
                            && row.session == *session
                    })
            })
        })
        .collect();
    // An idle shell does not mask finished agent work. A working agent does.
    let first = terminals
        .iter()
        .min_by_key(|terminal| rank(&terminal.state));
    let (mut state, mut detail) = match first {
        Some(terminal) => (terminal.state.clone(), terminal.detail.clone()),
        None => (
            State::Ready.word().into(),
            Some("Add a terminal to continue this workstream.".into()),
        ),
    };
    if let Some(review) = row.reviews.first()
        && !review.delivered
        && state != State::NeedsYou.word()
        && state != State::Working.word()
    {
        let mut say = |word: State, text: String| {
            state = word.word().into();
            detail = Some(text);
        };
        match ReviewStatus::from_word(&review.status) {
            Some(ReviewStatus::Queued) if row.paused => {
                say(
                    State::Working,
                    "Reviewer · queued while Reviewer is paused".into(),
                );
            }
            Some(ReviewStatus::Queued | ReviewStatus::Reviewing) => {
                say(State::Working, format!("Reviewer · {}", review.status));
            }
            Some(ReviewStatus::ChangesRequested) => {
                let goes_on = awaiting[0] && row.terminals.iter().any(|it| it.live) && !row.paused;
                say(
                    if goes_on {
                        State::Working
                    } else {
                        State::NeedsYou
                    },
                    "Reviewer requested changes. See the findings in the inspector.".into(),
                );
            }
            Some(ReviewStatus::Incomplete) => say(
                State::NeedsYou,
                "Reviewer could not finish. See the review in the inspector.".into(),
            ),
            _ => {}
        }
    }
    // Only a completed workstream has this state, whatever its terminals do.
    if row.state == State::Done.word() {
        state = State::Done.word().into();
    }
    Part {
        state,
        detail,
        terminals,
        awaiting,
    }
}

fn rank(state: &str) -> usize {
    use State::*;
    let order = [NeedsYou, Working, Review, Ready, Queued, Offline];
    let known = order.iter().position(|known| known.word() == state);
    known.unwrap_or(order.len())
}

fn shown(terminal: &Terminal, facts: &Facts, views: &Path, files: &mut Files) -> Shown {
    let shell = terminal.provider == "shell";
    let reason = |detail: &Option<String>| {
        let about = facts.reason.as_ref().filter(|(about, _)| about == detail);
        about
            .map(|(_, why)| why.clone())
            .filter(|why| !why.is_empty())
    };
    let (mut state, mut detail) = match &facts.activity {
        Some(row) => (prompt_state(row, reason(&row.detail)), row.detail.clone()),
        None => (
            State::Queued.word().into(),
            Some("Open the terminal to start.".into()),
        ),
    };
    if facts.activity.is_some() && !terminal.live && (state != State::Review.word() || shell) {
        state = State::Offline.word().into();
        detail = Some("Start this terminal to continue.".into());
    }
    let session = (facts.activity.as_ref()).and_then(|row| row.session.clone());
    let why = reason(&detail);
    let failed = state == State::NeedsYou.word()
        && match &why {
            Some(why) => why == Reason::Error.word(),
            None => {
                facts.error == detail
                    || detail.as_deref().is_some_and(|text| ERRORS.contains(&text))
            }
        };
    let now = (facts.tool.as_ref())
        .filter(|tool| state == State::Working.word() && tool.session == session)
        .map(|tool| (tool.phrase.clone(), tool.started.clone()));
    let agents = match terminal.provider.as_str() {
        "shell" | "agy" | "opencode" => Vec::new(),
        "codex" if facts.activity.is_some() => agents::codex(facts, &terminal.id, terminal.live),
        "codex" => Vec::new(),
        _ => agents::claude(facts, &terminal.id, terminal.live, files),
    };
    let native = (session.as_deref())
        .is_some_and(|session| !session.is_empty() && views.join(session).is_dir());
    Shown {
        state,
        detail,
        reason: why,
        failed,
        session,
        native,
        now,
        agents,
    }
}

/// A "Needs you" that Meridian's reviewer holds is finished work: `workstream_review.prompt_state`.
fn prompt_state(row: &crate::tables::Activity, reason: Option<String>) -> String {
    let held = match reason {
        Some(why) => why == Reason::Reviewing.word(),
        None => (row.detail.as_deref()).is_some_and(|detail| detail.starts_with(CAPTURE_ERROR)),
    };
    if row.state == State::NeedsYou.word() && held {
        State::Review.word().into()
    } else {
        row.state.clone()
    }
}

/// The row's text with this part in it.
fn with(text: &RawValue, part: &Part) -> serde_json::Result<Box<RawValue>> {
    fn raw(value: &impl serde::Serialize) -> serde_json::Result<Box<RawValue>> {
        serde_json::value::to_raw_value(value)
    }
    let mut row: Fields = serde_json::from_str(text.get())?;
    let of = |row: &Fields, name: &str| -> serde_json::Result<Vec<Fields>> {
        row.get(name)
            .map_or(Ok(Vec::new()), |list| serde_json::from_str(list.get()))
    };
    let mut terminals = of(&row, "terminals")?;
    for (fields, shown) in terminals.iter_mut().zip(&part.terminals) {
        let (phrase, started) = (shown.now.clone()).unwrap_or((Some(String::new()), Value::Null));
        let new = [
            ("state", json!(shown.state)),
            ("detail", json!(shown.detail)),
            ("failed", json!(shown.failed)),
            ("session", json!(shown.session)),
            ("nativeView", json!(shown.native)),
            ("nowText", json!(phrase)),
            ("nowStarted", started),
            ("agents", json!(shown.agents)),
        ];
        for (name, value) in new {
            fields.insert(name.into(), raw(&value)?);
        }
        match &shown.reason {
            Some(why) => fields.insert("reason".into(), raw(why)?),
            None => fields.remove("reason"),
        };
    }
    let mut reviews = of(&row, "reviewHistory")?;
    for (fields, awaiting) in reviews.iter_mut().zip(&part.awaiting) {
        fields.insert("awaitingDelivery".into(), raw(awaiting)?);
    }
    // The workstream's first terminal has its id.
    let id: String = row
        .get("id")
        .map_or(Ok(String::new()), |id| serde_json::from_str(id.get()))?;
    for (fields, shown) in terminals.iter().zip(&part.terminals) {
        let own = fields
            .get("id")
            .map(|id| serde_json::from_str::<String>(id.get()));
        if own.transpose()? == Some(id.clone()) {
            row.insert("session".into(), raw(&shown.session)?);
            row.insert("nativeView".into(), raw(&shown.native)?);
        }
    }
    let agents: Vec<&Value> = part
        .terminals
        .iter()
        .flat_map(|shown| &shown.agents)
        .collect();
    row.insert("agents".into(), raw(&agents)?);
    row.insert("state".into(), raw(&part.state)?);
    row.insert("detail".into(), raw(&part.detail)?);
    row.insert("terminals".into(), raw(&terminals)?);
    if row.contains_key("reviewHistory") {
        row.insert("reviewHistory".into(), raw(&reviews)?);
    }
    raw(&row)
}
