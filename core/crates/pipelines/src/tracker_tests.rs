use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};
use std::thread;

use super::*;

/// A data folder of its own, with a plan and its ledger in `repo`.
struct Home(PathBuf);

impl Drop for Home {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

impl Home {
    fn new() -> Home {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let name = format!(
            "meridian-pipelines-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        );
        let home = Home(std::env::temp_dir().join(name));
        home.write(
            "docs/superpowers/plans/2026-11-10-a.md",
            "# A Plan\n### Task 1: One\n",
        );
        // What Python makes, in `pipeline_tracker.initialize`.
        let tables = "CREATE TABLE workstream_terminals (id TEXT PRIMARY KEY, stream TEXT);
            CREATE TABLE pipeline_runs (stream TEXT PRIMARY KEY, run TEXT NOT NULL);
            CREATE TABLE pipeline_docs
                (stream TEXT, path TEXT, kind TEXT, title TEXT, mtime REAL, PRIMARY KEY(stream,path));
            CREATE TABLE pipeline_scans (stream TEXT PRIMARY KEY, signature TEXT NOT NULL);
            CREATE TABLE pipeline_closed (stream TEXT PRIMARY KEY);";
        Connection::open(home.0.join("activity.sqlite"))
            .unwrap()
            .execute_batch(tables)
            .unwrap();
        home
    }

    fn write(&self, file: &str, text: &str) {
        let file = self.0.join("repo").join(file);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(file, text).unwrap();
    }

    fn open(&self) -> Connection {
        meridian_common::database(&self.0).unwrap()
    }

    /// A workstream that uses the folder directly, which is no repository.
    fn asked(&self) -> Asked {
        Asked {
            stream: "mx-s".into(),
            root: self.0.join("repo").to_str().unwrap().into(),
            created: Moment::Seconds(1.0),
            own_worktree: false,
            closed: false,
            waiting: false,
            active_agents: 0,
        }
    }
}

#[test]
fn concurrent_updates_keep_every_event() {
    let home = Home::new();
    let add = || {
        update(&home.open(), "mx-s", |run| {
            let mut run = run.unwrap_or_else(|| Run::new(0.0));
            let count = run.pr.unwrap_or(0);
            thread::sleep(Duration::from_millis(10));
            run.pr = Some(count + 1);
            Some(run)
        })
        .unwrap();
    };
    thread::scope(|scope| (0..8).for_each(|_| _ = scope.spawn(add)));
    assert_eq!(load(&home.open(), "mx-s").unwrap().unwrap().pr, Some(8));
}

#[test]
fn a_run_started_while_the_ledger_is_read_is_left_alone() {
    let home = Home::new();
    let (db, asked) = (home.open(), home.asked());
    snapshot(&db, &asked, 100.0, render).unwrap();
    home.write(
        ".superpowers/sdd/2026-11-10-a/plan-path",
        "docs/superpowers/plans/2026-11-10-a.md\n",
    );
    home.write(
        ".superpowers/sdd/2026-11-10-a/progress.md",
        "# SDD ledger\nTask 1: complete\n",
    );
    let ledger = read_ledger(&load(&db, "mx-s").unwrap().unwrap(), &asked.root).unwrap();
    let mut fresh = Run::new(150.0);
    fresh.advance(Phase::Brainstorm, 150.0);
    update(&home.open(), "mx-s", |_| Some(fresh)).unwrap();
    apply_ledger(&db, "mx-s", ledger, 200.0).unwrap();
    let run = load(&db, "mx-s").unwrap().unwrap();
    assert_eq!(
        (run.launched_at, run.tasks.len(), run.ledger_mtime),
        (150.0, 0, None)
    );
    assert_eq!(json!(run)["phases"]["execute"]["status"], "todo");
}

#[test]
fn a_run_that_cannot_be_rendered_keeps_its_documents() {
    let home = Home::new();
    let found = snapshot(&home.open(), &home.asked(), 100.0, |_, _, _| {
        panic!("a test's own")
    })
    .unwrap();
    assert_eq!(
        (&found["pipeline"], &found["failed"]),
        (&Value::Null, &json!("type=panic in=render"))
    );
    assert_eq!(found["documents"][0]["title"], "A Plan");
}
