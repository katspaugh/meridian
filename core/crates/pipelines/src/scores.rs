//! When a workstream's pull requests merged, and the scores of the Workflow screen, computed from local review, stream
//! and merge history.
//!
//! Definitions follow docs/superpowers/specs/2026-12-08-workflow-view-design.md, section 2:
//! - A round's result is "changes" if any reviewer requested changes, "passed" if every reviewer passed, and otherwise
//!   "incomplete". Stale rounds (delivered=2) keep their result. A round still being reviewed is pending: it counts in
//!   `rounds` only.
//! - An episode is the run of complete rounds for one (stream, owner terminal), ending at the first passed round.
//!   Episodes are cut over the whole history, then belong to the period of their first complete round, so a pass in the
//!   period after a rejection before it is never a first pass.
//! - `handoffs` is the number of episodes: each is one piece of work handed to review, however many rounds it took.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use meridian_common::Result;
use meridian_rules::paths;
use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde::Serialize;
use serde_json::{Value, json};

use crate::text::{cents, patterns, timestamp};

patterns! {
    /// `workstream_links.github_item`.
    GITHUB_ITEM = r"(?i)^https?://github\.com/([\w.-]+)/([\w.-]+)/(pull|issues)/([1-9]\d*)(?:[/?#].*)?$";
}

const VIEWER: &str = "github_login";
const VIEWER_TIME: &str = "github_login_time";
const DAY: f64 = 86400.0;
/// `manager_reviews.STREAMS`.
const REVIEW_BUDDY: &str = "SELECT stream FROM review_streams
     UNION SELECT stream FROM review_requests WHERE owned=1 AND stream<>''";

fn setting(db: &Connection, key: &str) -> Result<Option<String>> {
    let mut query = db.prepare("SELECT value FROM manager_settings WHERE key=?1")?;
    Ok(query
        .query_row([key], |row| row.get(0))
        .optional()?
        .flatten())
}

/// Whether the connected GitHub login is missing or a day old.
pub fn login_is_due(db: &Connection, now: f64) -> Result<bool> {
    let read: Option<f64> = setting(db, VIEWER_TIME)?.and_then(|time| time.parse().ok());
    let known = setting(db, VIEWER)?.is_some_and(|login| !login.is_empty());
    Ok(!known || now - read.unwrap_or(0.0) > DAY)
}

/// Keep the first observed merge time: GitHub's mergedAt never changes for a merged pull request.
pub fn record_merge(
    db: &Connection,
    stream: &str,
    url: &str,
    author: &str,
    merged_at: f64,
) -> Result<()> {
    db.execute(
        "INSERT OR IGNORE INTO pr_merges VALUES (?1,?2,?3,?4)",
        params![stream, url, author, merged_at],
    )?;
    Ok(())
}

/// Streams with a pull request by the viewer merged since `since` (None for all recorded history).
pub fn merged_streams(
    db: &Connection,
    since: Option<f64>,
    viewer: &str,
    exclude: &BTreeSet<String>,
) -> Result<BTreeSet<String>> {
    let viewer = viewer.to_lowercase();
    if viewer.is_empty() {
        return Ok(BTreeSet::new());
    }
    let mut query =
        db.prepare("SELECT stream,author FROM pr_merges WHERE ?1 IS NULL OR merged_at>=?1")?;
    let rows = query.query_map([since], |row| {
        Ok((row.get(0)?, row.get::<_, Option<String>>(1)?))
    })?;
    let mut found = BTreeSet::new();
    for row in rows {
        let (stream, author): (String, _) = row?;
        if author.unwrap_or_default().to_lowercase() == viewer && !exclude.contains(&stream) {
            found.insert(stream);
        }
    }
    Ok(found)
}

/// The canonical URL of a GitHub pull request or issue.
fn github_item(text: &str) -> Option<String> {
    let found = GITHUB_ITEM.captures(meridian_rules::unicode::strip(text))?;
    let (owner, repository) = (&found[1], &found[2]);
    let dots = |name: &str| name == "." || name == "..";
    (!dots(owner) && !dots(repository)).then(|| {
        format!(
            "https://github.com/{owner}/{repository}/{}/{}",
            found[3].to_lowercase(),
            &found[4]
        )
    })
}

/// Python's truth of a value.
fn given(value: &Value) -> bool {
    !matches!(value, Value::Null | Value::Bool(false))
        && value != ""
        && value != &json!({})
        && value != 0
}

/// The workstreams among the issues of Beads, by their ID.
fn workstreams(issues: &Value) -> BTreeMap<&str, &Value> {
    let issues = issues.as_array().into_iter().flatten();
    issues
        .filter(|issue| !given(&issue["parent"]) && given(&issue["metadata"]["folder"]))
        .filter_map(|issue| Some((issue["id"].as_str()?, issue)))
        .collect()
}

/// The workstreams of each pull request or issue that Beads refers to, by its canonical URL. A stream opened from a pull
/// request may have no `links` row yet: the sidebar refresh copies the reference into it later.
pub fn references(issues: &Value) -> BTreeMap<String, BTreeSet<&str>> {
    let mut found: BTreeMap<String, BTreeSet<&str>> = BTreeMap::new();
    for (stream, issue) in workstreams(issues) {
        if let Some(url) = issue["external_ref"].as_str().and_then(github_item) {
            found.entry(url.to_lowercase()).or_default().insert(stream);
        }
    }
    found
}

/// Record merged pull requests: `{merges: {url: {author, mergedAt}}, issues, login, now}`. `login` is the connected
/// GitHub login when it was read again.
pub fn record(db: &Connection, input: &Value, now: f64) -> Result<()> {
    let references = references(&input["issues"]);
    let db = Transaction::new_unchecked(db, TransactionBehavior::Immediate)?;
    let login = input["login"]
        .as_str()
        .map(|login| meridian_rules::unicode::strip(login).to_lowercase());
    if let Some(login) = login.filter(|login| !login.is_empty()) {
        let mut set = db.prepare("INSERT OR REPLACE INTO manager_settings VALUES (?1,?2)")?;
        set.execute([VIEWER, &login])?;
        set.execute([VIEWER_TIME, &now.to_string()])?;
    }
    for (url, merge) in input["merges"].as_object().into_iter().flatten() {
        let merged_at = timestamp(merge["mergedAt"].as_str().unwrap_or_default());
        if merged_at == 0.0 {
            continue;
        }
        let author = merge["author"].as_str().unwrap_or_default().to_lowercase();
        // A link saved by an added terminal belongs to its stream.
        let mut linked = db.prepare_cached(
            "SELECT DISTINCT COALESCE(t.stream, l.stream) FROM links l
             LEFT JOIN workstream_terminals t ON t.id=l.stream WHERE lower(l.url)=lower(?1)",
        )?;
        let linked = linked.query_map([url], |row| row.get(0))?;
        let mut streams: BTreeSet<String> = linked.collect::<rusqlite::Result<_>>()?;
        let canonical = github_item(url)
            .unwrap_or_else(|| url.clone())
            .to_lowercase();
        let referring = references.get(&canonical).into_iter().flatten();
        streams.extend(referring.map(|stream| (*stream).to_owned()));
        for stream in streams {
            record_merge(&db, &stream, url, &author, merged_at)?;
        }
    }
    Ok(db.commit()?)
}

const CHANGES_REQUESTED: &str = "Changes requested";
const PASSED: &str = "Passed";

#[derive(Clone, Copy, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Outcome {
    Changes,
    Passed,
    Incomplete,
}

/// The result of a review round from its reviewers' statuses.
pub fn outcome<S: AsRef<str>>(statuses: &[S]) -> Outcome {
    if statuses
        .iter()
        .any(|status| status.as_ref() == CHANGES_REQUESTED)
    {
        Outcome::Changes
    } else if !statuses.is_empty() && statuses.iter().all(|status| status.as_ref() == PASSED) {
        Outcome::Passed
    } else {
        Outcome::Incomplete
    }
}

/// `manager_store.project_key`: the real path of a workstream's repository.
fn project_key(metadata: &Value) -> String {
    let fields = ["repository", "sourceFolder", "folder"];
    let path = fields
        .iter()
        .find_map(|field| metadata[field].as_str().filter(|path| !path.is_empty()));
    path.map(paths::real).unwrap_or_default()
}

/// `streams.stream_origin`: how a workstream started.
fn origin(metadata: &Value, is_review_buddy: bool) -> &str {
    match metadata["origin"].as_str() {
        _ if metadata["kind"] == "question" => "question",
        _ if given(&metadata["fromQuestion"]) => "from_question",
        Some(origin) if !origin.is_empty() => origin,
        _ if is_review_buddy => "review_buddy",
        _ => "manual",
    }
}

/// Complete rounds up to the first that passed.
struct Episode {
    stream: String,
    start: f64,
    rounds: u32,
    provider: String,
    model: String,
    passed: bool,
}

#[derive(Default, Serialize)]
struct Share {
    episodes: u32,
    first_pass: u32,
}

#[derive(Default, Serialize)]
struct Review {
    rounds: u32,
    incomplete: u32,
    episodes: u32,
    first_pass: u32,
    first_pass_rate: Option<f64>,
    rounds_to_pass: f64,
    disagreements: u32,
    changes_requested: u32,
}

/// The scores of `{period, project, issues, now}`.
pub fn summary(db: &Connection, input: &Value, now: f64) -> Result<Value> {
    let (period, project) = (
        &input["period"],
        input["project"].as_str().unwrap_or_default(),
    );
    let since = match period.as_str() {
        Some("7d") => Some(now - 7.0 * DAY),
        Some("30d") => Some(now - 30.0 * DAY),
        Some("all") => None,
        _ => return Err(USAGE.into()),
    };
    if project.is_empty() {
        return Err(USAGE.into());
    }
    let in_period = |moment: f64| since.is_none_or(|since| moment >= since);
    let parents = workstreams(&input["issues"]);
    // Every read sees the same moment.
    let db = Transaction::new_unchecked(db, TransactionBehavior::Deferred)?;
    let review_buddy: BTreeSet<String> = column(&db, REVIEW_BUDDY)?;
    let viewer = setting(&db, VIEWER)?.unwrap_or_default();
    let merged = merged_streams(&db, since, &viewer, &review_buddy)?;
    let projects: HashMap<&str, String> = parents
        .iter()
        .map(|(stream, issue)| (*stream, project_key(&issue["metadata"])))
        .collect();
    // Streams deleted from Beads keep the project key that the sidebar refresh last saved for them.
    let saved: HashMap<String, Option<String>> = db
        .prepare("SELECT substr(key,9),value FROM manager_settings WHERE key LIKE 'project:%'")?
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let wanted = |stream: &str| {
        let own = projects.get(stream).filter(|key| !key.is_empty());
        let key = own
            .map(String::as_str)
            .or_else(|| saved.get(stream)?.as_deref());
        project == "all" || key == Some(project)
    };

    let mut intake =
        BTreeMap::from(["manual", "scout", "review_buddy", "question"].map(|origin| (origin, 0)));
    let (mut asked, mut answered, mut built) = (0, 0, 0);
    for (stream, issue) in &parents {
        let created = timestamp(issue["created_at"].as_str().unwrap_or_default());
        // A sub-workstream splits up its parent's work; it is not new intake.
        if !wanted(stream) || !in_period(created) || given(&issue["metadata"]["parentStream"]) {
            continue;
        }
        let origin = origin(&issue["metadata"], review_buddy.contains(*stream));
        if origin == "from_question" {
            built += 1;
            continue;
        }
        let origin = if intake.contains_key(origin) {
            origin
        } else {
            "manual"
        };
        *intake.entry(origin).or_default() += 1;
        if origin == "question" {
            asked += 1;
            answered += u32::from(issue["status"] == "closed");
        }
    }

    // Scout's follow-ups: "tell" delivers feedback to an agent; "reopen" and "restart" resume a stream.
    let (mut resumed, mut delivered) = (BTreeSet::new(), 0);
    let mut feedback = db.prepare(
        "SELECT stream,verdict,COALESCE(time,0) FROM manager_events
         WHERE trigger='comments' AND verdict IN ('tell','reopen','restart')",
    )?;
    let mut rows = feedback.query([])?;
    while let Some(row) = rows.next()? {
        let (stream, verdict, time): (Option<String>, String, f64) =
            (row.get(0)?, row.get(1)?, row.get(2)?);
        let stream = stream.unwrap_or_default();
        if !wanted(&stream) || !in_period(time) {
            continue;
        }
        match verdict.as_str() {
            "tell" => delivered += 1,
            _ => _ = resumed.insert(stream),
        }
    }

    let mut statuses: HashMap<i64, Vec<String>> = HashMap::new();
    let mut reviewers =
        db.prepare("SELECT review,status FROM workstream_reviewers ORDER BY rowid")?;
    let mut rows = reviewers.query([])?;
    while let Some(row) = rows.next()? {
        let status: Option<String> = row.get(1)?;
        statuses
            .entry(row.get(0)?)
            .or_default()
            .push(status.unwrap_or_default());
    }
    let mut review = Review::default();
    let mut open: HashMap<(String, Option<String>), Episode> = HashMap::new();
    let mut episodes = Vec::new();
    let mut rounds = db.prepare(
        "SELECT r.id,r.stream,r.owner,r.created,r.implementer_provider,r.implementer_model,t.provider
         FROM workstream_reviews r LEFT JOIN workstream_terminals t ON t.id=r.owner ORDER BY r.created,r.id",
    )?;
    let mut rows = rounds.query([])?;
    while let Some(row) = rows.next()? {
        let (stream, created): (String, f64) = (row.get(1)?, row.get(3)?);
        let found = statuses.get(&row.get(0)?).map_or(&[][..], Vec::as_slice);
        let result = outcome(found);
        let active = |status: &String| status == "Queued" || status == "Reviewing";
        let pending = result != Outcome::Changes && found.iter().any(active);
        if wanted(&stream) && in_period(created) {
            let changes = result == Outcome::Changes;
            review.rounds += 1;
            review.changes_requested += u32::from(changes);
            review.incomplete += u32::from(result == Outcome::Incomplete && !pending);
            review.disagreements +=
                u32::from(changes && found.iter().any(|status| status == PASSED));
        }
        if pending || result == Outcome::Incomplete {
            continue;
        }
        let key = (stream, row.get(2)?);
        let text = |column| {
            Ok::<_, rusqlite::Error>(
                row.get::<_, Option<String>>(column)?
                    .filter(|text| !text.is_empty()),
            )
        };
        let (provider, model, terminal) = (text(4)?, text(5)?, text(6)?);
        let episode = open.entry(key.clone()).or_insert_with(|| {
            let own = parents
                .get(key.0.as_str())
                .and_then(|issue| issue["metadata"]["provider"].as_str())
                .filter(|provider| !provider.is_empty());
            let unknown = || "unknown".to_owned();
            Episode {
                stream: key.0.clone(),
                start: created,
                rounds: 0,
                provider: provider
                    .or(terminal)
                    .or(own.map(str::to_owned))
                    .unwrap_or_else(unknown),
                model: model.unwrap_or_else(unknown),
                passed: false,
            }
        });
        episode.rounds += 1;
        episode.passed = result == Outcome::Passed;
        if episode.passed {
            episodes.extend(open.remove(&key));
        }
    }
    episodes.extend(open.into_values());

    let (mut by_provider, mut by_model) =
        (BTreeMap::<_, Share>::new(), BTreeMap::<_, Share>::new());
    let (mut passed, mut passed_rounds) = (0, 0);
    for episode in episodes {
        if !wanted(&episode.stream) || !in_period(episode.start) {
            continue;
        }
        let first = u32::from(episode.passed && episode.rounds == 1);
        review.episodes += 1;
        review.first_pass += first;
        for share in [
            by_provider.entry(episode.provider).or_default(),
            by_model.entry(episode.model).or_default(),
        ] {
            share.episodes += 1;
            share.first_pass += first;
        }
        if episode.passed {
            passed += 1;
            passed_rounds += episode.rounds;
        }
    }
    let mut headline = "No reviews yet".to_owned();
    if review.episodes > 0 {
        let rate = f64::from(review.first_pass) / f64::from(review.episodes);
        review.first_pass_rate = Some(cents(rate));
        headline = format!("{}% pass first review", (rate * 100.0).round_ties_even());
    }
    if passed > 0 {
        review.rounds_to_pass = cents(f64::from(passed_rounds) / f64::from(passed));
    }

    let name = |key: &str| paths::split(key).1.to_owned();
    let mut keys: Vec<&String> = projects.values().filter(|key| !key.is_empty()).collect();
    keys.sort_by_cached_key(|key| (name(key).to_lowercase(), (*key).clone()));
    keys.dedup();
    let label = |key: &str| {
        Some(name(key))
            .filter(|name| !name.is_empty())
            .unwrap_or_else(|| key.to_owned())
    };
    let shown: Vec<Value> = keys
        .iter()
        .map(|key| json!({"key": key, "label": label(key)}))
        .collect();
    Ok(json!({
        "period": period, "project": project, "projects": shown, "headline": headline, "intake": intake,
        "implement": {"handoffs": review.episodes, "by_provider": by_provider, "by_model": by_model},
        "review": review, "merged": merged.iter().filter(|stream| wanted(stream)).count(),
        "questions": {"asked": asked, "answered": answered, "built": built},
        "scout": {"resumed": resumed.len(), "delivered": delivered},
    }))
}

const USAGE: &str = "Use workflow-summary 7d|30d|all PROJECT|all.";

fn column(db: &Connection, query: &str) -> Result<BTreeSet<String>> {
    let mut query = db.prepare(query)?;
    let rows = query.query_map([], |row| row.get(0))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reference_is_reduced_to_its_canonical_address() {
        let item = |text| github_item(text).unwrap_or_default();
        assert_eq!(
            item(" HTTP://GitHub.com/O/r.x/Pull/12/files?a=b#c "),
            "https://github.com/O/r.x/pull/12"
        );
        assert_eq!(
            item("https://github.com/o/r/issues/7"),
            "https://github.com/o/r/issues/7"
        );
        for other in [
            "https://github.com/o/../pull/1",
            "https://github.com/o/r/pull/0",
            "https://example.com/o/r/pull/1",
        ] {
            assert_eq!(item(other), "");
        }
    }
}
