//! One Superpowers run as phases and plan tasks, and what each event does to it. Times are epoch seconds.
//!
//! A run is stored as JSON that the previous version reads and writes too. Reading it is its check: a field of a wrong
//! type makes it no run at all, and so does a number out of range.

use std::collections::{BTreeMap, BTreeSet};
use std::ops::{Index, IndexMut};

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value};

use crate::text::{MAX_NUMBER, number, patterns, slug};

patterns! {
    HEADING = r"^#{2,4}\s+Task\s+(\d+)\s*[:.–—-]?\s*(.*)$";
    FENCE = r"^\s*(```|~~~)";
    LEDGER_COMPLETE = r"\bTask (\d+): complete\b";
    LEDGER_ROUND = r"\bTask (\d+): fix round (\d+)";
    PR_URL = r"https?://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)";
    SDD_WORKSPACE = r"\bsdd-workspace\b";
    WORKSPACE_LINE = r"^(/.*/\.superpowers/sdd/[^/\s]+)\s*$";
    TASK_BRIEF = r#"\btask-brief["']?\s+(?:"[^"]*"|'[^']*'|\S+)\s+(\d+)"#;
    TASK_BRIEF_NAME = r"\btask-brief\b";
    REVIEW_PACKAGE = r"\breview-package\b";
    PR_CREATE = r"\bgh\s+pr\s+create\b";
    PR_MERGE = r"\bgh\s+pr\s+merge\b";
    PR_MERGE_AUTO = r"--auto\b";
    PR_MERGE_NUMBER = r"\bgh\s+pr\s+merge\s+#?(\d+)";
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Todo,
    Running,
    Done,
    Failed,
    Skipped,
}
use Status::*;

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Phase {
    Brainstorm,
    Plan,
    Execute,
    FinalReview,
    Verify,
    Pr,
    Ci,
    Merge,
}

/// Every phase with its name in a stored run and in the app.
pub const PHASES: [(Phase, &str, &str); 8] = [
    (Phase::Brainstorm, "brainstorm", "brainstorm"),
    (Phase::Plan, "plan", "plan"),
    (Phase::Execute, "execute", "tasks"),
    (Phase::FinalReview, "final-review", "final review"),
    (Phase::Verify, "verify", "verify"),
    (Phase::Pr, "pr", "PR"),
    (Phase::Ci, "ci", "CI"),
    (Phase::Merge, "merge", "merged"),
];

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Stamp {
    pub status: Status,
    #[serde(
        rename = "startedAt",
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub started: Option<f64>,
    #[serde(
        rename = "endedAt",
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub ended: Option<f64>,
}

impl Stamp {
    fn new(status: Status, started: Option<f64>, ended: Option<f64>) -> Stamp {
        Stamp {
            status,
            started,
            ended,
        }
    }

    fn begin(&mut self, now: f64) {
        if !matches!(self.status, Running | Done) {
            *self = Stamp::new(Running, Some(now), None);
        }
    }

    /// No start is invented for a stamp that was never seen running, so a task that a resumed ledger reports as
    /// complete does not drag the average of the tasks to 0.
    fn finish(&mut self, now: f64) {
        if self.status != Done {
            *self = Stamp::new(Done, self.started, Some(now));
        }
    }
}

const TODO: Stamp = Stamp {
    status: Todo,
    started: None,
    ended: None,
};

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "BTreeMap<String, Value>", into = "BTreeMap<String, Stamp>")]
pub struct Phases([Stamp; 8]);

impl TryFrom<BTreeMap<String, Value>> for Phases {
    type Error = serde_json::Error;

    fn try_from(mut stored: BTreeMap<String, Value>) -> Result<Phases, serde_json::Error> {
        let mut phases = Phases([TODO; 8]);
        for (phase, name, _) in PHASES {
            phases[phase] = serde_json::from_value(stored.remove(name).unwrap_or_default())?;
        }
        Ok(phases)
    }
}

impl From<Phases> for BTreeMap<String, Stamp> {
    fn from(phases: Phases) -> Self {
        PHASES
            .iter()
            .map(|(phase, name, _)| ((*name).to_owned(), phases[*phase]))
            .collect()
    }
}

impl Index<Phase> for Phases {
    type Output = Stamp;

    fn index(&self, phase: Phase) -> &Stamp {
        &self.0[phase as usize]
    }
}

impl IndexMut<Phase> for Phases {
    fn index_mut(&mut self, phase: Phase) -> &mut Stamp {
        &mut self.0[phase as usize]
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Task {
    pub n: i64,
    pub title: String,
    pub implement: Stamp,
    pub review: Stamp,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub round: Option<i64>,
    #[serde(flatten)]
    rest: Map<String, Value>,
}

impl Task {
    fn new(n: i64, title: Option<String>) -> Task {
        Task {
            n,
            title: title.unwrap_or_else(|| format!("Task {n}")),
            implement: TODO,
            review: TODO,
            round: None,
            rest: Map::new(),
        }
    }

    fn is_done(&self) -> bool {
        self.review.status == Done
    }
}

/// A task as a plan names it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Planned {
    pub n: i64,
    pub title: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Run {
    pub name: String,
    pub launched_at: f64,
    pub phases: Phases,
    pub tasks: Vec<Task>,
    #[serde(
        default,
        deserialize_with = "text",
        skip_serializing_if = "Option::is_none"
    )]
    pub spec_path: Option<String>,
    #[serde(
        default,
        deserialize_with = "text",
        skip_serializing_if = "Option::is_none"
    )]
    pub plan_path: Option<String>,
    #[serde(
        default,
        deserialize_with = "text",
        skip_serializing_if = "Option::is_none"
    )]
    pub workspace: Option<String>,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub current_task: Option<i64>,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub ledger_mtime: Option<f64>,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub pr: Option<i64>,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub pr_url: Option<String>,
    #[serde(
        default,
        deserialize_with = "present",
        skip_serializing_if = "Option::is_none"
    )]
    pub ci_detail: Option<String>,
    /// What another version added.
    #[serde(flatten)]
    rest: Map<String, Value>,
}

/// An optional field that is there has a value: null is a wrong type.
fn present<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    field: D,
) -> Result<Option<T>, D::Error> {
    T::deserialize(field).map(Some)
}

/// A path that is not text counts as absent, so it cannot break every refresh.
fn text<'de, D: Deserializer<'de>>(field: D) -> Result<Option<String>, D::Error> {
    Ok(match Value::deserialize(field)? {
        Value::String(text) => Some(text),
        _ => None,
    })
}

/// A path, unless it is empty.
pub fn path(field: &Option<String>) -> Option<&str> {
    field.as_deref().filter(|path| !path.is_empty())
}

impl Run {
    pub fn new(now: f64) -> Run {
        Run {
            name: "superpowers".into(),
            launched_at: now,
            phases: Phases([TODO; 8]),
            tasks: Vec::new(),
            spec_path: None,
            plan_path: None,
            workspace: None,
            current_task: None,
            ledger_mtime: None,
            pr: None,
            pr_url: None,
            ci_detail: None,
            rest: Map::new(),
        }
    }

    /// A run that cannot be decoded (hand-edited, or from a later version) counts as no run.
    pub fn read(stored: &str) -> Option<Run> {
        let run: Run = serde_json::from_str(stored).ok()?;
        let fits = |task: &Task| {
            (1..=MAX_NUMBER).contains(&task.n)
                && task
                    .round
                    .is_none_or(|round| (0..=MAX_NUMBER).contains(&round))
        };
        run.tasks.iter().all(fits).then_some(run)
    }

    pub fn is_finished(&self) -> bool {
        matches!(self.phases[Phase::Merge].status, Done | Failed)
    }

    pub fn has_started(&self, phase: Phase) -> bool {
        !matches!(self.phases[phase].status, Todo | Skipped)
    }

    pub fn advance(&mut self, phase: Phase, now: f64) {
        let at = phase as usize;
        if PHASES[at + 1..]
            .iter()
            .any(|(later, ..)| self.has_started(*later))
        {
            return;
        }
        for earlier in &mut self.phases.0[..at] {
            match earlier.status {
                Running | Failed => earlier.finish(now),
                Todo => *earlier = Stamp::new(Skipped, None, None),
                Done | Skipped => {}
            }
        }
        self.phases[phase].begin(now);
    }

    pub fn complete(&mut self, phase: Phase, now: f64) {
        self.advance(phase, now);
        self.phases[phase].finish(now);
    }

    fn fail(&mut self, phase: Phase, now: f64) {
        self.advance(phase, now);
        self.phases[phase] = Stamp::new(Failed, self.phases[phase].started, Some(now));
    }

    fn all_tasks_done(&self) -> bool {
        !self.tasks.is_empty() && self.tasks.iter().all(Task::is_done)
    }

    pub fn with_plan(&mut self, path: &str, planned: &[Planned]) {
        let tasks = planned.iter().map(|item| {
            let known = self.tasks.iter().find(|task| task.n == item.n);
            let mut task = known.cloned().unwrap_or_else(|| Task::new(item.n, None));
            task.title.clone_from(&item.title);
            task
        });
        let tasks: Vec<Task> = tasks.collect();
        self.plan_path = Some(path.into());
        self.name = slug(path).into();
        if !tasks.is_empty() {
            self.tasks = tasks;
        }
    }

    fn with_spec(&mut self, spec: &str) {
        self.spec_path = Some(spec.into());
        if path(&self.plan_path).is_none() {
            self.name = slug(spec).into();
        }
    }

    pub fn start_task(&mut self, n: i64, now: f64) {
        self.advance(Phase::Execute, now);
        if !self.tasks.iter().any(|task| task.n == n) {
            self.tasks.push(Task::new(n, None));
        }
        for task in &mut self.tasks {
            if task.n == n && !task.is_done() {
                task.implement.begin(now);
            }
        }
        self.tasks.sort_by_key(|task| task.n);
        self.current_task = Some(n);
    }

    pub fn review_task(&mut self, now: f64) {
        let current = self.current_task;
        let mut tasks = self.tasks.iter_mut();
        if let Some(task) = tasks.find(|task| Some(task.n) == current && !task.is_done()) {
            task.implement.finish(now);
            task.review.begin(now);
        } else if self.all_tasks_done() {
            self.advance(Phase::FinalReview, now);
        }
    }

    pub fn apply_ledger(&mut self, text: &str, now: f64) {
        let complete: BTreeSet<i64> = LEDGER_COMPLETE
            .captures_iter(text)
            .filter_map(|found| number(&found[1], 1))
            .collect();
        let rounds: BTreeMap<i64, i64> = LEDGER_ROUND
            .captures_iter(text)
            .filter_map(|found| Some((number(&found[1], 1)?, number(&found[2], 0)?)))
            .collect();
        let known: BTreeSet<i64> = self.tasks.iter().map(|task| task.n).collect();
        let named: BTreeSet<i64> = complete.iter().chain(rounds.keys()).copied().collect();
        self.tasks
            .extend(named.difference(&known).map(|n| Task::new(*n, None)));
        for task in &mut self.tasks {
            task.round = rounds.get(&task.n).copied().or(task.round);
            if complete.contains(&task.n) && !task.is_done() {
                task.implement.finish(now);
                task.review.finish(now);
            }
        }
        self.tasks.sort_by_key(|task| task.n);
        if self.all_tasks_done() && self.phases[Phase::Execute].status == Running {
            self.complete(Phase::Execute, now);
        }
    }

    pub fn pull_request_created(&mut self, url: &str, now: f64) {
        let found = PR_URL.captures(url);
        let named = found.and_then(|found| Some((found[1].parse().ok()?, found[0].to_owned())));
        if let Some((number, url)) = named.filter(|_| !self.is_finished()) {
            self.complete(Phase::Pr, now);
            self.advance(Phase::Ci, now);
            self.pr = Some(number);
            self.pr_url = Some(url);
        }
    }

    pub fn command(&mut self, command: &str, output: &str, now: f64) {
        if self.is_finished() {
        } else if let Some(brief) = TASK_BRIEF.captures(command) {
            if let Some(n) = number(&brief[1], 1) {
                self.start_task(n, now);
            }
        } else if REVIEW_PACKAGE.is_match(command) {
            self.review_task(now);
        } else if PR_CREATE.is_match(command) {
            self.pull_request_created(output, now);
        } else if let Some(merge) = PR_MERGE
            .find(command)
            .filter(|_| !PR_MERGE_AUTO.is_match(command))
        {
            // A pull-request URL anywhere in the merge command names its PR like a bare number.
            let named = PR_MERGE_NUMBER
                .captures(command)
                .or_else(|| PR_URL.captures_at(command, merge.end()));
            if named.is_none_or(|named| self.pr.is_some() && named[1].parse().ok() == self.pr) {
                self.complete(Phase::Merge, now);
            }
        }
    }

    /// gh's view of the run's pull request.
    pub fn apply_pull_request(&mut self, view: &Value, now: f64) {
        match view["state"].as_str() {
            Some("MERGED") => return self.complete(Phase::Merge, now),
            Some("CLOSED") => return self.fail(Phase::Merge, now),
            _ if !view.is_object() => return,
            _ => {}
        }
        let checks = view["statusCheckRollup"]
            .as_array()
            .map_or(&[][..], Vec::as_slice);
        let count = |wanted| {
            checks
                .iter()
                .filter(|check| Check::of(check) == wanted)
                .count()
        };
        let (failing, pending, total) = (count(Check::Fail), count(Check::Pending), checks.len());
        self.ci_detail = Some(if failing > 0 {
            self.fail(Phase::Ci, now);
            format!("{failing} of {total} failing")
        } else if pending > 0 || total == 0 {
            if self.phases[Phase::Ci].status == Failed {
                self.phases[Phase::Ci] = TODO;
            }
            self.advance(Phase::Ci, now);
            match total {
                0 => "waiting for checks".into(),
                _ => format!("{} of {total} checks", total - pending),
            }
        } else {
            self.complete(Phase::Ci, now);
            self.advance(Phase::Merge, now);
            format!("{total} passed")
        });
    }
}

#[derive(PartialEq)]
enum Check {
    Pass,
    Pending,
    Fail,
}

impl Check {
    /// A null is treated like an absent field.
    fn of(check: &Value) -> Check {
        let conclusion = &check["conclusion"];
        let verdict = match conclusion.as_str() {
            Some(text) if !text.is_empty() => conclusion,
            _ => &check["state"],
        };
        if !check["status"].is_null() && check["status"] != "COMPLETED" {
            return Check::Pending;
        }
        match verdict.as_str() {
            Some("SUCCESS" | "SKIPPED" | "NEUTRAL") => Check::Pass,
            Some("PENDING" | "EXPECTED") => Check::Pending,
            None if verdict.is_null() => Check::Pending,
            _ => Check::Fail,
        }
    }
}

pub fn plan_tasks(text: &str) -> Vec<Planned> {
    let mut tasks: Vec<Planned> = Vec::new();
    let mut fenced = false;
    for line in text.split('\n') {
        fenced ^= FENCE.is_match(line);
        let Some(found) = HEADING.captures(line).filter(|_| !fenced) else {
            continue;
        };
        let Some(n) = number(&found[1], 1).filter(|n| tasks.iter().all(|task| task.n != *n)) else {
            continue;
        };
        let title = found[2].replace(['*', '_', '`'], "");
        let title = match meridian_rules::unicode::strip(&title) {
            "" => format!("Task {n}"),
            title => title.to_owned(),
        };
        tasks.push(Planned { n, title });
    }
    tasks
}

/// Whether one of the rules for commands can act on this one.
pub fn may_change(command: &str) -> bool {
    [
        &SDD_WORKSPACE,
        &TASK_BRIEF_NAME,
        &REVIEW_PACKAGE,
        &PR_CREATE,
        &PR_MERGE,
    ]
    .iter()
    .any(|pattern| pattern.is_match(command))
}

fn live(run: Option<Run>) -> Option<Run> {
    run.filter(|run| !run.is_finished())
}

/// The phase that a skill starts.
pub fn starter(skill: &str) -> Option<Phase> {
    match skill.strip_prefix("superpowers:").unwrap_or(skill) {
        "brainstorming" => Some(Phase::Brainstorm),
        "writing-plans" => Some(Phase::Plan),
        "subagent-driven-development" | "executing-plans" => Some(Phase::Execute),
        _ => None,
    }
}

pub fn skill(run: Option<Run>, skill: &str, now: f64) -> Option<Run> {
    if let Some(phase) = starter(skill) {
        let goes_on = |run: &Run| phase == Phase::Execute || !run.has_started(Phase::Execute);
        let mut run = live(run).filter(goes_on).unwrap_or_else(|| Run::new(now));
        run.advance(phase, now);
        return Some(run);
    }
    let mut run = run?;
    if !run.is_finished() {
        match skill.strip_prefix("superpowers:") {
            Some("requesting-code-review") if run.all_tasks_done() => {
                run.advance(Phase::FinalReview, now)
            }
            Some("verification-before-completion") if run.all_tasks_done() => {
                run.advance(Phase::Verify, now)
            }
            Some("finishing-a-development-branch") if run.has_started(Phase::Execute) => {
                run.advance(Phase::Pr, now);
            }
            _ => {}
        }
    }
    Some(run)
}

#[derive(Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Spec,
    Plan,
}

pub struct Document<'a> {
    pub kind: Kind,
    pub path: &'a str,
    pub tasks: &'a [Planned],
    pub is_new: bool,
}

pub fn document(run: Option<Run>, document: &Document, now: f64) -> Option<Run> {
    let is = |path: &Option<String>| path.as_deref() == Some(document.path);
    if !document.is_new {
        let mut run = run?;
        if !run.is_finished() && is(&run.plan_path) {
            run.with_plan(document.path, document.tasks);
        }
        return Some(run);
    }
    let goes_on =
        |run: &Run| !run.has_started(Phase::Execute) || is(&run.spec_path) || is(&run.plan_path);
    let mut run = live(run).filter(goes_on).unwrap_or_else(|| Run::new(now));
    match document.kind {
        Kind::Spec => {
            run.with_spec(document.path);
            run.advance(Phase::Brainstorm, now);
        }
        Kind::Plan => {
            run.with_plan(document.path, document.tasks);
            run.advance(Phase::Plan, now);
        }
    }
    Some(run)
}

/// The workspace that an `sdd-workspace` command printed.
pub fn workspace(command: &str, output: &str) -> Option<String> {
    if !SDD_WORKSPACE.is_match(command) {
        return None;
    }
    let mut lines = output.split('\n').rev();
    lines.find_map(|line| Some(WORKSPACE_LINE.captures(line)?[1].to_owned()))
}

pub fn attach(
    run: Option<Run>,
    workspace: &str,
    plan: Option<&str>,
    tasks: &[Planned],
    now: f64,
) -> Run {
    let goes_on = |run: &Run| {
        let other = path(&run.plan_path)
            .zip(plan)
            .is_some_and(|(own, plan)| own != plan);
        !(other && run.has_started(Phase::Execute))
    };
    let mut run = live(run).filter(goes_on).unwrap_or_else(|| Run::new(now));
    if let Some(plan) = plan {
        run.with_plan(plan, tasks);
    }
    run.advance(Phase::Execute, now);
    run.workspace = Some(workspace.into());
    run.ledger_mtime = None;
    run
}
