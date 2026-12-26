//! One stored run per workstream, fed from agent events, its documents and its ledger.
//!
//! Hooks run beside each other and beside refreshes, so every read-modify-write of a run goes through `update`, which
//! holds the database's write lock from the read until the commit. An event is one transaction: a killed process leaves
//! all of it or nothing.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{self, Metadata};
use std::os::unix::fs::MetadataExt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::Path;
use std::process::Command;
use std::time::Duration;

use meridian_common::Result;
use meridian_rules::paths;
use rusqlite::types::Value as Cell;
use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::run::{self, Document, Kind, Phase, Run, path, plan_tasks};
use crate::text::{patterns, quoted, read, slug, timestamp};
use crate::view::{Around, render};

patterns! {
    SPEC = r"/docs/superpowers/specs/[^/]+\.md$";
    PLAN = r"/docs/superpowers/plans/[^/]+\.md$";
    WORKSPACE_SUFFIX = r"/\.superpowers/sdd/[^/]+$";
}

const FOLDERS: [(Kind, &str); 2] = [
    (Kind::Spec, "docs/superpowers/specs"),
    (Kind::Plan, "docs/superpowers/plans"),
];
const GIT_RETRY_SECONDS: f64 = 60.0;
const GIT_LIMIT: Duration = Duration::from_secs(4);
const GH_LIMIT: Duration = Duration::from_secs(20);

/// The workstream of a terminal.
fn owner(db: &Connection, key: &str) -> Result<String> {
    let mut query = db.prepare_cached("SELECT stream FROM workstream_terminals WHERE id=?1")?;
    let stream = query.query_row([key], |row| row.get(0)).optional()?;
    Ok(stream.unwrap_or_else(|| key.to_owned()))
}

/// Whether the workstream is completed: its events never change a run or list a document.
fn is_closed(db: &Connection, stream: &str) -> Result<bool> {
    let mut query = db.prepare_cached("SELECT 1 FROM pipeline_closed WHERE stream=?1")?;
    Ok(query.exists([stream])?)
}

pub fn load(db: &Connection, stream: &str) -> Result<Option<Run>> {
    let mut query = db.prepare_cached("SELECT run FROM pipeline_runs WHERE stream=?1")?;
    let stored = query.query_row([stream], |row| row.get(0)).optional()?;
    Ok(match stored {
        Some(Cell::Text(run)) => Run::read(&run),
        _ => None,
    })
}

fn begin(db: &Connection) -> Result<Transaction<'_>> {
    Ok(Transaction::new_unchecked(
        db,
        TransactionBehavior::Immediate,
    )?)
}

/// Read, change and store a run inside a transaction that holds the write lock already.
fn change(
    db: &Transaction,
    stream: &str,
    change: impl FnOnce(Option<Run>) -> Option<Run>,
) -> Result<()> {
    match change(load(db, stream)?) {
        None => db.execute("DELETE FROM pipeline_runs WHERE stream=?1", [stream])?,
        Some(run) => db.execute(
            "INSERT OR REPLACE INTO pipeline_runs VALUES (?1,?2)",
            [stream, &serde_json::to_string(&run)?],
        )?,
    };
    Ok(())
}

pub fn update(
    db: &Connection,
    stream: &str,
    with: impl FnOnce(Option<Run>) -> Option<Run>,
) -> Result<()> {
    let transaction = begin(db)?;
    change(&transaction, stream, with)?;
    Ok(transaction.commit()?)
}

pub fn reset(db: &Connection, stream: &str) -> Result<()> {
    db.execute("DELETE FROM pipeline_runs WHERE stream=?1", [stream])?;
    Ok(())
}

/// The same number as Python's `st_mtime`: it is compared with the ones that the previous version stored.
fn mtime(stat: &Metadata) -> f64 {
    stat.mtime() as f64 + 1e-9 * stat.mtime_nsec() as f64
}

/// List a document and tell the run of it. Without `created` it never starts a run.
fn record_document(
    db: &Connection,
    stream: &str,
    kind: Kind,
    file: &str,
    now: f64,
    created: bool,
) -> Result<()> {
    // One file has one row, whichever spelling (a symlinked folder) reached it.
    let file = paths::real(file);
    // A link to another kind of file is no document: Open in Editor would launch it.
    if !file.ends_with(".md") || is_closed(db, stream)? {
        return Ok(());
    }
    let Some((text, stat)) = read(&file).zip(fs::metadata(&file).ok()) else {
        return Ok(());
    };
    let heading = text.split('\n').find_map(|line| line.strip_prefix("# "));
    let title = match heading.map(meridian_rules::unicode::strip) {
        None | Some("") => slug(&file),
        Some(title) => title,
    };
    let tasks = match kind {
        Kind::Plan => plan_tasks(&text),
        Kind::Spec => Vec::new(),
    };
    // Lock before the lookup, so two creating writes of one path cannot both see it as new.
    let transaction = begin(db)?;
    let is_known = transaction
        .prepare_cached("SELECT 1 FROM pipeline_docs WHERE stream=?1 AND path=?2")?
        .exists([stream, &file])?;
    transaction.execute(
        "INSERT OR REPLACE INTO pipeline_docs VALUES (?1,?2,?3,?4,?5)",
        params![stream, file, name(kind), title, mtime(&stat)],
    )?;
    let document = Document {
        kind,
        path: &file,
        tasks: &tasks,
        is_new: created && !is_known,
    };
    change(&transaction, stream, |run| {
        run::document(run, &document, now)
    })?;
    Ok(transaction.commit()?)
}

fn name(kind: Kind) -> &'static str {
    match kind {
        Kind::Spec => "spec",
        Kind::Plan => "plan",
    }
}

/// What a tool printed.
fn printed(response: &Value) -> String {
    let text = response["stdout"].as_str().or(response.as_str());
    text.map_or_else(|| response.to_string(), str::to_owned)
}

/// A finished tool call of an agent: `{key, name, args, response, now}`.
pub fn tool(db: &Connection, input: &Value) -> Result<()> {
    let (tool, args, response) = (
        crate::text(input, "name")?,
        &input["args"],
        &input["response"],
    );
    let (key, now) = (crate::text(input, "key")?, crate::now(input)?);
    let argument = |field: &str| args[field].as_str().unwrap_or_default();
    match tool {
        "Bash" => return command(db, key, argument("command"), &printed(response), now),
        "Skill" | "Write" | "Edit" => {}
        _ if !is_pull_request_tool(tool) => return Ok(()),
        _ => {}
    }
    let stream = owner(db, key)?;
    if is_closed(db, &stream)? {
        return Ok(());
    }
    match tool {
        "Skill" => {
            let skill = argument("skill");
            // Only a starter can begin a run, so other skills take no write lock without one.
            if run::starter(skill).is_none() && load(db, &stream)?.is_none() {
                return Ok(());
            }
            update(db, &stream, |run| run::skill(run, skill, now))
        }
        "Write" | "Edit" => {
            let file = argument("file_path");
            let kind = match file {
                _ if SPEC.is_match(file) => Kind::Spec,
                _ if PLAN.is_match(file) => Kind::Plan,
                _ => return Ok(()),
            };
            // An Edit, or a Write over an existing file, never starts a run.
            let kept = &response["type"];
            let created = tool == "Write" && (kept.is_null() || kept == "create");
            record_document(db, &stream, kind, file, now, created)
        }
        _ => match load(db, &stream)? {
            None => Ok(()),
            Some(_) => update(db, &stream, |run| {
                let mut run = run?;
                run.pull_request_created(&printed(response), now);
                Some(run)
            }),
        },
    }
}

fn is_pull_request_tool(name: &str) -> bool {
    let name = name.to_lowercase();
    name.contains("github") && name.contains("create_pull_request")
}

/// The plan that an SDD workspace names.
fn workspace_plan(workspace: &str) -> Option<String> {
    let marker = read(&paths::join(workspace, "plan-path"))?;
    let marker = meridian_rules::unicode::strip(&marker);
    let root = WORKSPACE_SUFFIX.replace(workspace, "");
    // Real, like a recorded document's path, so the run's plan compares equal to it.
    (!marker.is_empty()).then(|| paths::real(&paths::join(&root, marker)))
}

/// A shell command of an agent and its output.
pub fn command(db: &Connection, key: &str, command: &str, output: &str, now: f64) -> Result<()> {
    // Most commands are not the pipeline's, and cost a live run no write.
    if !run::may_change(command) {
        return Ok(());
    }
    let stream = owner(db, key)?;
    if is_closed(db, &stream)? {
        return Ok(());
    }
    let Some(workspace) = run::workspace(command, output) else {
        // Only a workspace can start a run, so other commands take no write lock without one.
        if load(db, &stream)?.is_none() {
            return Ok(());
        }
        return update(db, &stream, |run| {
            let mut run = run?;
            run.command(command, output, now);
            Some(run)
        });
    };
    let plan = workspace_plan(&workspace);
    let text = plan.as_deref().and_then(read).unwrap_or_default();
    let tasks = plan_tasks(&text);
    update(db, &stream, |run| {
        Some(run::attach(run, &workspace, plan.as_deref(), &tasks, now))
    })
}

/// gh's view of a pull request's state and checks, None when gh cannot answer.
fn pull_request(url: &str) -> Option<Value> {
    let mut gh = Command::new("gh");
    gh.args(["pr", "view", url, "--json", "state,statusCheckRollup"]);
    let done = meridian_common::run(&mut gh, b"", GH_LIMIT).ok()?;
    let text = String::from_utf8_lossy(&done.stdout);
    let view: Value = serde_json::from_str(&text)
        .ok()
        .filter(|_| done.status.success())?;
    view.is_object().then_some(view)
}

/// Apply gh's view of a live run's pull request. gh runs with no transaction open.
fn poll(db: &Connection, stream: &str, now: f64) -> Result<()> {
    let url = |run: &Run| {
        path(&run.pr_url)
            .filter(|_| !run.is_finished())
            .map(str::to_owned)
    };
    let Some(asked) = load(db, stream)?.as_ref().and_then(url) else {
        return Ok(());
    };
    let Some(view) = pull_request(&asked) else {
        return Ok(());
    };
    update(db, stream, |run| {
        let mut run = run?;
        // A hook may have finished the run or opened another pull request while gh ran.
        if url(&run).as_ref() == Some(&asked) {
            run.apply_pull_request(&view, now);
        }
        Some(run)
    })
}

/// Poll the pull requests of `{streams, now}`. One workstream's failure is reported and the others are still polled.
pub fn poll_all(db: &Connection, input: &Value) -> Result<Value> {
    let now = crate::now(input)?;
    let streams = input["streams"].as_array().into_iter().flatten();
    let polled = streams
        .filter_map(Value::as_str)
        .map(|stream| guarded("poll_pull_request", || poll(db, stream, now)));
    Ok(polled.filter_map(std::result::Result::err).collect())
}

/// What `work` gives, or its failure in names only: never paths or text of the owner's.
fn guarded<T>(name: &str, work: impl FnOnce() -> Result<T>) -> std::result::Result<T, String> {
    let kind = match catch_unwind(AssertUnwindSafe(work)) {
        Ok(Ok(done)) => return Ok(done),
        Ok(Err(error)) => match error.downcast_ref::<rusqlite::Error>() {
            Some(error) => match error.sqlite_error_code() {
                Some(code) => format!("SQLite.{code:?}"),
                None => "SQLite".into(),
            },
            None => "Error".into(),
        },
        Err(_) => "panic".into(),
    };
    Err(format!("type={kind} in={name}"))
}

/// The regular Markdown files in the two document folders of a real root.
fn listing(root: &str) -> BTreeMap<String, (Kind, Metadata)> {
    let mut found = BTreeMap::new();
    for (kind, folder) in FOLDERS {
        let folder = paths::join(root, folder);
        for entry in fs::read_dir(&folder).into_iter().flatten().flatten() {
            let name = entry.file_name();
            let Some(name) = name.to_str().filter(|name| name.ends_with(".md")) else {
                continue;
            };
            let mut file = paths::join(&folder, name);
            // Of a link the file it leads to.
            let Some(stat) = fs::metadata(&file).ok().filter(Metadata::is_file) else {
                continue;
            };
            if entry.file_type().is_ok_and(|kind| kind.is_symlink()) {
                file = paths::real(&file);
            }
            found.insert(file, (kind, stat));
        }
    }
    found
}

/// The candidates Git does not track (ignored ones included), or None when Git cannot answer.
fn untracked(
    root: &str,
    candidates: BTreeSet<String>,
    own_worktree: bool,
) -> Option<BTreeSet<String>> {
    let mut git = Command::new("git");
    git.args(["-C", root, "ls-files", "-z", "--others", "--"]);
    git.args(FOLDERS.map(|(_, folder)| folder))
        .env("LC_ALL", "C");
    let done = meridian_common::run(&mut git, b"", GIT_LIMIT).ok()?;
    if !done.status.success() {
        // A folder used directly that is not a repository has nothing tracked.
        let bare = String::from_utf8_lossy(&done.stderr).contains("not a git repository");
        return (bare && !own_worktree).then_some(candidates);
    }
    let output = String::from_utf8_lossy(&done.stdout);
    let names = output.split('\0').filter(|name| !name.is_empty());
    let named: BTreeSet<String> = names
        .map(|name| paths::real(&paths::join(root, name)))
        .collect();
    Some(candidates.intersection(&named).cloned().collect())
}

/// When a workstream was made: epoch seconds, or as Beads writes it.
#[derive(Deserialize)]
#[serde(untagged)]
enum Moment {
    Seconds(f64),
    Text(String),
}

/// One workstream of a refresh.
#[derive(Deserialize)]
pub struct Asked {
    stream: String,
    root: String,
    created: Moment,
    own_worktree: bool,
    closed: bool,
    waiting: bool,
    active_agents: i64,
}

/// Look for new and changed documents.
fn scan(db: &Connection, asked: &Asked, root: &str, now: f64) -> Result<()> {
    let stream = asked.stream.as_str();
    let stored: Option<String> = db
        .prepare_cached("SELECT signature FROM pipeline_scans WHERE stream=?1")?
        .query_row([stream], |row| row.get(0))
        .optional()?;
    let stored = stored.unwrap_or_else(|| "[]".into());
    // Git failed lately: wait a minute before asking again, so a broken checkout costs no subprocess per refresh.
    if stored.starts_with('{') {
        let record: Value = serde_json::from_str(&stored).unwrap_or_default();
        let failed = record["gitFailedAt"].as_f64();
        if failed.is_some_and(|at| at <= now && now < at + GIT_RETRY_SECONDS) {
            return Ok(());
        }
    }
    let root = paths::real(root);
    let listing = listing(&root);
    // As the previous version spells it, so that neither scans again after the other.
    let entries: Vec<String> = listing
        .iter()
        .map(|(file, (_, stat))| {
            let nanoseconds =
                i128::from(stat.mtime()) * 1_000_000_000 + i128::from(stat.mtime_nsec());
            format!("[{}, {nanoseconds}]", quoted(file))
        })
        .collect();
    let signature = format!("[{}]", entries.join(", "));
    if signature == stored {
        return Ok(());
    }
    let known: HashMap<String, Option<f64>> = db
        .prepare_cached("SELECT path,mtime FROM pipeline_docs WHERE stream=?1")?
        .query_map([stream], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let candidates: BTreeSet<String> = listing
        .keys()
        .filter(|file| !known.contains_key(*file))
        .cloned()
        .collect();
    let adopted = match candidates.is_empty() {
        true => Some(candidates),
        false => untracked(&root, candidates, asked.own_worktree),
    };
    let created = match &asked.created {
        Moment::Seconds(seconds) => *seconds,
        Moment::Text(text) => timestamp(text),
    };
    let mut found: Vec<(f64, &String, Kind)> = listing
        .iter()
        .map(|(file, (kind, stat))| (mtime(stat), file, *kind))
        .filter(|(time, file, _)| match known.get(*file) {
            Some(seen) => *seen != Some(*time),
            None => {
                adopted
                    .as_ref()
                    .is_some_and(|adopted| adopted.contains(*file))
                    && (asked.own_worktree || *time > created)
            }
        })
        .collect();
    found.sort_by(|a, b| a.0.total_cmp(&b.0));
    for (_, file, kind) in found {
        record_document(db, stream, kind, file, now, true)?;
    }
    // A Git failure is recorded instead of the signature, so the scan is retried after a minute.
    let record = match adopted {
        Some(_) => signature,
        None => json!({ "gitFailedAt": now }).to_string(),
    };
    db.execute(
        "INSERT OR REPLACE INTO pipeline_scans VALUES (?1,?2)",
        [stream, &record],
    )?;
    Ok(())
}

/// A run's ledger that has changed since it was last applied.
struct Ledger {
    /// The run it was read for: a hook may start another one meanwhile.
    launched: f64,
    plan: Option<String>,
    workspace: String,
    text: String,
    mtime: f64,
}

fn read_ledger(run: &Run, root: &str) -> Option<Ledger> {
    let workspace = match path(&run.workspace) {
        _ if run.is_finished() => return None,
        Some(workspace) => workspace.to_owned(),
        None => {
            let (_, plan) = paths::split(path(&run.plan_path)?);
            let folder = paths::join(root, ".superpowers/sdd");
            let workspace = paths::join(&folder, plan.strip_suffix(".md").unwrap_or(plan));
            Path::new(&workspace)
                .join("plan-path")
                .is_file()
                .then_some(workspace)?
        }
    };
    let file = paths::join(&workspace, "progress.md");
    let mtime = mtime(&fs::metadata(&file).ok()?);
    if run.ledger_mtime == Some(mtime) {
        return None;
    }
    Some(Ledger {
        launched: run.launched_at,
        plan: run.plan_path.clone(),
        workspace,
        text: read(&file)?,
        mtime,
    })
}

fn apply_ledger(db: &Connection, stream: &str, ledger: Ledger, now: f64) -> Result<()> {
    update(db, stream, |run| {
        let mut run = run?;
        if !run.is_finished() && run.launched_at == ledger.launched && run.plan_path == ledger.plan
        {
            run.advance(Phase::Execute, now);
            run.apply_ledger(&ledger.text, now);
            run.workspace = Some(ledger.workspace);
            run.ledger_mtime = Some(ledger.mtime);
        }
        Some(run)
    })
}

#[derive(Serialize)]
struct Listed {
    kind: String,
    title: String,
    path: String,
}

/// The documents that are still there, newest first.
fn documents(db: &Connection, stream: &str) -> Result<Vec<Listed>> {
    let rows: Vec<Listed> = db
        .prepare_cached(
            "SELECT path,kind,title FROM pipeline_docs WHERE stream=?1 ORDER BY mtime DESC,path",
        )?
        .query_map([stream], |row| {
            Ok(Listed {
                path: row.get(0)?,
                kind: row.get(1)?,
                title: row.get(2)?,
            })
        })?
        .collect::<rusqlite::Result<_>>()?;
    let (there, gone): (Vec<_>, Vec<_>) = rows
        .into_iter()
        .partition(|row| Path::new(&row.path).exists());
    if !gone.is_empty() {
        let transaction = begin(db)?;
        for row in gone {
            transaction.execute(
                "DELETE FROM pipeline_docs WHERE stream=?1 AND path=?2",
                [stream, &row.path],
            )?;
        }
        transaction.commit()?;
    }
    Ok(there)
}

/// How a run is drawn: `render`, but in a test of its failure.
type Draw = fn(&Run, f64, &Around) -> Value;

/// The rendered run (or null) and the documents, newest first, with the failure of either.
///
/// A refresh in which no file changed only reads: refreshes run every few seconds for every workstream while hooks
/// contend for the write lock.
fn snapshot(db: &Connection, asked: &Asked, now: f64, draw: Draw) -> Result<Value> {
    let stream = asked.stream.as_str();
    // Written only when the workstream is completed or reopened, and before the scan, so that a reopened one's
    // `record_document` is no longer turned away.
    if asked.closed != is_closed(db, stream)? {
        let change = match asked.closed {
            true => "INSERT OR IGNORE INTO pipeline_closed VALUES (?1)",
            false => "DELETE FROM pipeline_closed WHERE stream=?1",
        };
        db.execute(change, [stream])?;
    }
    if !asked.closed {
        scan(db, asked, &asked.root, now)?;
        if let Some(ledger) = load(db, stream)?.and_then(|run| read_ledger(&run, &asked.root)) {
            apply_ledger(db, stream, ledger, now)?;
        }
    }
    let documents = documents(db, stream)?;
    let Some(run) = load(db, stream)? else {
        return Ok(json!({"pipeline": null, "documents": documents}));
    };
    let around = Around {
        waiting: asked.waiting,
        active_agents: asked.active_agents,
        frozen: asked.closed,
    };
    // Without a view the documents are still listed, and Clear Pipeline stays in reach.
    Ok(match guarded("render", || Ok(draw(&run, now, &around))) {
        Ok(view) => json!({"pipeline": view, "documents": documents}),
        Err(failed) => json!({"pipeline": null, "documents": documents, "failed": failed}),
    })
}

/// One answer for each of `{streams, now}`, in their order. One workstream's failure leaves the others alone.
pub fn snapshots(db: &Connection, input: &Value) -> Result<Value> {
    let now = crate::now(input)?;
    let asked = input["streams"].as_array().map_or(&[][..], Vec::as_slice);
    let answers = asked.iter().map(|asked| {
        guarded("snapshot", || {
            snapshot(db, &crate::read(asked)?, now, render)
        })
        .unwrap_or_else(|failed| json!({"pipeline": null, "documents": [], "failed": failed}))
    });
    Ok(answers.collect())
}

#[cfg(test)]
#[path = "tracker_tests.rs"]
mod tests;
