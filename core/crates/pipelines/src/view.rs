//! What the app shows of a run: its phases and tasks with their marks, and when each is expected to end.

use serde::Serialize;
use serde_json::{Value, json};

use crate::run::{PHASES, Phase, Run, Stamp, Status, Task, path};
use crate::text::slug;
use Status::*;

pub const MIN: f64 = 60.0;
const SLOW_FACTOR: f64 = 1.5;
const DEFAULT_TASK: f64 = 12.0 * MIN;
const IMPLEMENT_SHARE: f64 = 0.6;

/// Brainstorm and plan wait on the person, so they carry no estimate.
fn estimate(phase: Phase) -> Option<f64> {
    match phase {
        Phase::Brainstorm | Phase::Plan | Phase::Execute => None,
        Phase::FinalReview => Some(10.0 * MIN),
        Phase::Ci => Some(15.0 * MIN),
        Phase::Verify | Phase::Pr | Phase::Merge => Some(3.0 * MIN),
    }
}

#[derive(Clone, Copy, Serialize)]
pub struct Slot {
    pub start: Option<f64>,
    pub end: Option<f64>,
    pub estimate: bool,
    pub view: &'static str,
}

fn slot(start: Option<f64>, end: Option<f64>, estimate: bool, view: &'static str) -> Slot {
    Slot {
        start,
        end,
        estimate,
        view,
    }
}

#[derive(Serialize)]
pub struct TaskSlot {
    pub n: i64,
    #[serde(flatten)]
    pub slot: Slot,
    pub implement: &'static str,
    pub review: &'static str,
}

pub struct Schedule {
    pub phases: [Slot; 8],
    pub tasks: Vec<TaskSlot>,
    pub finish: Option<f64>,
    /// How long a task takes, in seconds.
    pub task: f64,
}

fn average_task(run: &Run) -> f64 {
    let spans = run
        .tasks
        .iter()
        .filter_map(|task| Some(task.review.ended? - task.implement.started?));
    let spans: Vec<f64> = spans.collect();
    match spans.len() {
        0 => DEFAULT_TASK,
        count => spans.iter().sum::<f64>() / count as f64,
    }
}

fn stage(stamp: &Stamp, now: f64, budget: f64) -> &'static str {
    match stamp.status {
        Running
            if stamp
                .started
                .is_some_and(|started| now - started > budget * SLOW_FACTOR) =>
        {
            "slow"
        }
        Running => "running",
        Todo | Skipped => "todo",
        Done => "done",
        Failed => "failed",
    }
}

/// A run without a workspace or any task that has started gives no signals of its tasks, so while it executes nothing
/// is guessed about them.
fn tracks_tasks(run: &Run) -> bool {
    let seen = |task: &Task| task.implement.status != Todo || task.review.status != Todo;
    path(&run.workspace).is_some() || run.tasks.iter().any(seen)
}

pub fn schedule(run: &Run, now: f64) -> Schedule {
    let task = average_task(run);
    let mut phases = [slot(None, None, false, "todo"); 8];
    let mut tasks = Vec::new();
    // None once an open-ended step (brainstorm, an unparsed plan, untracked tasks) stands between now and the rest:
    // nothing after it gets a time.
    let mut cursor = Some(now);
    for (phase, ..) in PHASES {
        let stamp = run.phases[phase];
        phases[phase as usize] = match (stamp.status, estimate(phase)) {
            _ if phase == Phase::Execute => execute(run, now, task, &mut cursor, &mut tasks),
            (Done, _) => slot(stamp.started, stamp.ended, false, "done"),
            (Failed, _) => slot(stamp.started, stamp.ended, false, "failed"),
            (Skipped, _) => slot(None, None, false, "todo"),
            (Running, None) => {
                if phase != Phase::Plan || run.tasks.is_empty() {
                    cursor = None;
                }
                slot(stamp.started, None, true, "running")
            }
            (Running, Some(estimate)) => {
                let start = stamp.started.unwrap_or(now);
                let end = (now + MIN).max(start + estimate);
                cursor = cursor.map(|cursor| cursor.max(end));
                slot(Some(start), Some(end), true, stage(&stamp, now, estimate))
            }
            (Todo, None) => slot(cursor, None, true, "todo"),
            (Todo, Some(estimate)) => {
                let start = cursor;
                cursor = start.map(|start| start + estimate);
                slot(start, cursor, true, "todo")
            }
        };
    }
    let last = PHASES
        .iter()
        .rev()
        .find(|(phase, ..)| run.phases[*phase].status != Skipped);
    let finish = last.and_then(|(phase, ..)| phases[*phase as usize].end);
    Schedule {
        phases,
        tasks,
        finish,
        task,
    }
}

fn execute(
    run: &Run,
    now: f64,
    seconds: f64,
    cursor: &mut Option<f64>,
    tasks: &mut Vec<TaskSlot>,
) -> Slot {
    let stamp = run.phases[Phase::Execute];
    let tracks = tracks_tasks(run);
    let is_over = stamp.status == Done;
    let is_untracked = stamp.status == Running && !tracks;
    if (run.tasks.is_empty() && !is_over) || is_untracked {
        *cursor = None;
    }
    let mut previous_end = stamp.started;
    let runs = |task: &Task| task.implement.status == Running || task.review.status == Running;
    let mut has_running = is_untracked || run.tasks.iter().any(runs);
    for task in &run.tasks {
        let (implement, review) = (&task.implement, &task.review);
        let done = |stamp: &Stamp| if stamp.status == Done { "done" } else { "todo" };
        let (slot, implement, review) = if review.status == Done {
            previous_end = review.ended.or(previous_end);
            (
                slot(implement.started, review.ended, false, "done"),
                "done",
                "done",
            )
        } else if is_over && !tracks {
            // An untracked run's tasks are drawn as done, a tracked run's unfinished ones as left undone.
            (slot(None, None, false, "done"), "done", "done")
        } else if is_over {
            (
                slot(None, None, false, "todo"),
                done(implement),
                done(review),
            )
        } else if runs(task) || (!has_running && stamp.status == Running) {
            has_running = true;
            let start = implement.started.or(previous_end).unwrap_or(now);
            let end = (now + MIN).max(start + seconds);
            *cursor = cursor.map(|cursor| cursor.max(end));
            let is_slow = now - start > seconds * SLOW_FACTOR;
            (
                slot(
                    Some(start),
                    Some(end),
                    true,
                    if is_slow { "slow" } else { "running" },
                ),
                match implement.status {
                    Todo => "running",
                    _ => stage(implement, now, seconds * IMPLEMENT_SHARE),
                },
                stage(review, now, seconds * (1.0 - IMPLEMENT_SHARE)),
            )
        } else {
            let start = *cursor;
            *cursor = start.map(|start| start + seconds);
            (slot(start, *cursor, true, "todo"), "todo", "todo")
        };
        tasks.push(TaskSlot {
            n: task.n,
            slot,
            implement,
            review,
        });
    }
    match is_over {
        true => slot(stamp.started, stamp.ended, false, "done"),
        false => slot(
            stamp.started,
            *cursor,
            true,
            stage(&stamp, now, f64::INFINITY),
        ),
    }
}

/// A row's time, and whether it is an estimate.
fn when(slot: &Slot) -> (Option<f64>, bool) {
    match slot.end {
        Some(end) => (Some(end), slot.estimate),
        None if slot.view != "todo" => (slot.start, false),
        None => (None, false),
    }
}

fn detail(run: &Run, plan: &Schedule, phase: Phase) -> String {
    let name = |file| path(file).map(slug).unwrap_or_default().to_owned();
    match (phase, run.tasks.len()) {
        (Phase::Brainstorm, _) => name(&run.spec_path),
        (Phase::Plan, 0) => name(&run.plan_path),
        (Phase::Plan, 1) => "1 task".into(),
        (Phase::Plan, count) => format!("{count} tasks"),
        (Phase::Execute, count) if count > 0 => {
            let done = plan
                .tasks
                .iter()
                .filter(|task| task.slot.view == "done")
                .count();
            format!("{done} of {count}")
        }
        (Phase::Pr, _) => run.pr.map(|pr| format!("#{pr}")).unwrap_or_default(),
        (Phase::Ci, _) => run.ci_detail.clone().unwrap_or_default(),
        _ => String::new(),
    }
}

/// What the workstream around a run does.
#[derive(Default)]
pub struct Around {
    pub waiting: bool,
    pub active_agents: i64,
    /// The workstream is completed. Its run keeps only the recorded times of finished rows: rows that were in progress
    /// lose their time along with their mark, and estimates are dropped.
    pub frozen: bool,
}

pub fn render(run: &Run, now: f64, around: &Around) -> Value {
    let plan = schedule(run, now);
    let merge = &run.phases[Phase::Merge];
    let finished = match merge.status {
        Done => Some("merged"),
        Failed => Some("closed"),
        _ => None,
    };
    let running = PHASES
        .iter()
        .rev()
        .find(|(phase, ..)| run.phases[*phase].status == Running);
    let needs = running.filter(|_| {
        around.waiting
            && !around.frozen
            && finished.is_none()
            && around.active_agents == 0
            && run.phases[Phase::Ci].status != Running
    });
    // A mark and what a completed workstream shows for it.
    let still = |mark: &'static str| match mark {
        "running" | "slow" if around.frozen => "todo",
        mark => mark,
    };
    let timed = |slot: &Slot, was_live: bool| match when(slot) {
        (_, estimate) if around.frozen && (was_live || estimate) => (None, false),
        shown => shown,
    };
    let task = |(task, shown): (&Task, &TaskSlot)| {
        let marks = [shown.slot.view, shown.implement, shown.review];
        let (time, estimate) = timed(&shown.slot, marks.iter().any(|mark| still(mark) != *mark));
        // A round is shown only while the task is in a fix loop.
        let round = task.round.filter(|_| shown.review != "done");
        json!({"n": task.n, "title": task.title, "mark": still(marks[0]), "implement": still(marks[1]),
               "review": still(marks[2]), "round": round, "time": time, "estimate": estimate})
    };
    let phase = |(phase, id, label): &(Phase, &str, &str)| {
        let slot = &plan.phases[*phase as usize];
        let needs = needs.is_some_and(|(waiting, ..)| waiting == phase);
        let (time, estimate) = timed(slot, still(slot.view) != slot.view);
        let tasks = (*phase == Phase::Execute).then(|| {
            run.tasks
                .iter()
                .zip(&plan.tasks)
                .map(task)
                .collect::<Vec<Value>>()
        });
        json!({"id": id, "label": label, "mark": if needs { "needs" } else { still(slot.view) }, "time": time,
               "estimate": estimate, "detail": detail(run, &plan, *phase),
               "url": run.pr_url.as_ref().filter(|_| *phase == Phase::Pr), "tasks": tasks})
    };
    let shown = PHASES
        .iter()
        .filter(|(phase, ..)| run.phases[*phase].status != Skipped);
    let finish = match finished {
        Some("merged") => merge.ended,
        _ if around.frozen => None,
        _ => plan.finish,
    };
    json!({
        "name": run.name, "startedAt": run.launched_at, "finishAt": finish, "finished": finished,
        "needsYou": needs.is_some(),
        "polling": path(&run.pr_url).is_some() && finished.is_none() && !around.frozen,
        "frozen": around.frozen, "activeAgents": if around.frozen { 0 } else { around.active_agents },
        "phases": shown.map(phase).collect::<Vec<Value>>(),
    })
}

/// The schedule alone.
pub fn times(run: &Run, now: f64) -> Value {
    let plan = schedule(run, now);
    let phases: serde_json::Map<_, _> = PHASES
        .iter()
        .map(|(phase, id, _)| ((*id).to_owned(), json!(plan.phases[*phase as usize])))
        .collect();
    json!({"phases": phases, "tasks": plan.tasks, "finish": plan.finish, "task": plan.task})
}
