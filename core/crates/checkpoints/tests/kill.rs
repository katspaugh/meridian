//! A rewind is killed before and after every Git command it runs, in the middle of replacing the files, and when the
//! files are replaced but not yet recorded as the checkpoint they match. Each time the files are either as they were,
//! or a checkpoint in the list holds them all, and the next rewind works.

use std::collections::BTreeMap;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::{Command, id};
use std::sync::atomic::{AtomicU32, Ordering};
use std::thread::sleep;
use std::time::{Duration, Instant};
use std::{env, fs};

use serde_json::{Value, json};

/// Git, which counts its calls and kills the process that runs it before or after one of them.
const GIT: &str = r#"#!/bin/sh
n=$(($(cat "$KILL_FOLDER/count") + 1))
echo $n > "$KILL_FOLDER/count"
export KILL_PARENT=$PPID
[ "$KILL_AT" = "$n before" ] && kill -9 $PPID && exit 1
if [ "$KILL_AT" = "$n locked" ]; then
    touch "$KILL_FOLDER/last"
    while [ ! -e "$KILL_FOLDER/locked" ]; do sleep 0.02; done
    "$REAL_GIT" "$@" && touch "$KILL_FOLDER/replaced"
    exit
fi
[ "$KILL_AT" = "$n after" ] || exec "$REAL_GIT" "$@"
"$REAL_GIT" "$@" > /dev/null
kill -9 $PPID
"#;
/// What Git runs to write `middle.txt`: the end of the process and of Git, with some files replaced and some not.
const SMUDGE: &str = r#"[ "$KILL_AT" = middle ] && kill -9 $KILL_PARENT 0; cat"#;

static FOLDERS: AtomicU32 = AtomicU32::new(0);

type Files = BTreeMap<PathBuf, Vec<u8>>;

/// A repository with a checkpoint, changed in every way since then.
struct Case {
    folder: PathBuf,
    git: PathBuf,
}

impl Drop for Case {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.folder);
    }
}

impl Case {
    fn copy(&self) -> Case {
        let folder = new_folder();
        let done = Command::new("cp")
            .arg("-Rp")
            .arg(&self.folder)
            .arg(&folder)
            .status()
            .unwrap();
        assert!(done.success());
        Case {
            folder,
            git: self.git.clone(),
        }
    }

    fn new() -> Case {
        let folder = new_folder();
        fs::create_dir_all(folder.join("bin")).unwrap();
        fs::create_dir_all(folder.join("temp")).unwrap();
        fs::write(folder.join("bin/git"), GIT).unwrap();
        fs::set_permissions(folder.join("bin/git"), fs::Permissions::from_mode(0o755)).unwrap();
        let paths = env::var_os("PATH").unwrap();
        let git = env::split_paths(&paths)
            .map(|path| path.join("git"))
            .find(|git| git.is_file());
        let case = Case {
            folder,
            git: git.unwrap(),
        };
        let db = rusqlite::Connection::open(case.folder.join("activity.sqlite")).unwrap();
        db.execute_batch(
            "CREATE TABLE checkpoints (stream TEXT, seq INTEGER, tree TEXT NOT NULL, head TEXT NOT NULL,
                 kind TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(stream,seq));
             CREATE TABLE checkpoint_positions (stream TEXT PRIMARY KEY, seq INTEGER NOT NULL);
             CREATE TABLE workstream_terminals (id TEXT PRIMARY KEY, stream TEXT, provider TEXT, title TEXT);
             CREATE TABLE activity (id TEXT PRIMARY KEY, session TEXT, state TEXT, detail TEXT, transcript TEXT);",
        )
        .unwrap();

        fs::create_dir(case.work()).unwrap();
        case.git(&["init", "-q"]);
        case.git(&["config", "filter.stop.smudge", SMUDGE]);
        case.write(".gitignore", "*.log\n");
        case.write(".gitattributes", "middle.txt filter=stop\n");
        for name in ["a.txt", "middle.txt", "sub/removed.txt", "z.txt"] {
            case.write(name, "committed");
        }
        case.git(&["add", "."]);
        case.git(&[
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e",
            "commit",
            "-qm",
            "first",
        ]);
        for name in ["a.txt", "middle.txt", "new.txt", "data.csv", "z.txt"] {
            case.write(name, "good");
        }
        #[cfg(target_os = "linux")] // macOS has no such names.
        fs::write(
            case.work()
                .join(<std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(b"\xff")),
            "good",
        )
        .unwrap();
        assert_eq!(
            case.call(
                "capture",
                json!({"stream": "s", "worktree": case.work(), "kind": "turn"})
            )["seq"],
            1
        );

        for name in [
            "a.txt",
            "middle.txt",
            "new.txt",
            "z.txt",
            "junk/deep/file.txt",
        ] {
            case.write(name, "bad");
        }
        fs::remove_dir_all(case.work().join("sub")).unwrap();
        // The turn ignored files that the checkpoint has, and no longer ignores one that it leaves out.
        case.write(".gitignore", "*.csv\n");
        case.write("data.csv", "bad and ignored");
        case.write("private.csv", "ignored");
        case.write("debug.log", "ignored again by the rewind");
        case
    }

    fn work(&self) -> PathBuf {
        self.folder.join("work")
    }

    fn write(&self, name: &str, text: &str) {
        let path = self.work().join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn git(&self, args: &[&str]) {
        let done = Command::new(&self.git)
            .arg("-C")
            .arg(self.work())
            .args(args)
            .output()
            .unwrap();
        assert!(
            done.status.success(),
            "{}",
            String::from_utf8_lossy(&done.stderr)
        );
    }

    fn call(&self, command: &str, input: Value) -> Value {
        meridian_checkpoints::call(&self.folder, command, input)
            .unwrap()
            .unwrap()
    }

    fn rewind(&self, seq: i64) -> Value {
        self.call("rewind", rewind(&self.work(), seq))
    }

    /// The program that rewinds to the first checkpoint in a process of its own.
    fn child(&self, at: &str) -> Command {
        fs::write(self.folder.join("count"), "0").unwrap();
        let mut path = self.folder.join("bin").into_os_string();
        path.push(":");
        path.push(env::var_os("PATH").unwrap());
        let mut child = Command::new(env::current_exe().unwrap());
        child
            .args(["--exact", "child", "--nocapture"])
            .env("PATH", path)
            .env("REAL_GIT", &self.git)
            .env("TMPDIR", self.folder.join("temp"))
            .env("KILL_FOLDER", &self.folder)
            .env("KILL_AT", at);
        child
    }

    /// Run it. Returns how many Git commands it ran, or none when it was killed.
    fn killed(&self, at: &str) -> Option<u32> {
        let done = self.child(at).output().unwrap();
        if done.status.success() {
            return Some(
                fs::read_to_string(self.folder.join("count"))
                    .unwrap()
                    .trim()
                    .parse()
                    .unwrap(),
            );
        }
        assert_eq!(
            done.status.signal(),
            Some(libc::SIGKILL),
            "{}",
            String::from_utf8_lossy(&done.stderr)
        );
        None
    }

    /// Kill it while it waits to record where the files are now, which is after its last Git command.
    fn killed_before_the_position(&self, commands: u32) {
        let wait = |name: &str| {
            let end = Instant::now() + Duration::from_secs(60);
            while !self.folder.join(name).exists() {
                assert!(Instant::now() < end, "{name}");
                sleep(Duration::from_millis(20));
            }
        };
        let mut child = self.child(&format!("{commands} locked")).spawn().unwrap();
        wait("last");
        let db = rusqlite::Connection::open(self.folder.join("activity.sqlite")).unwrap();
        db.execute_batch("BEGIN IMMEDIATE").unwrap();
        fs::write(self.folder.join("locked"), "").unwrap();
        wait("replaced");
        sleep(Duration::from_millis(300)); // Until it waits for the database, for up to 10 seconds.
        child.kill().unwrap();
        assert_eq!(child.wait().unwrap().signal(), Some(libc::SIGKILL));
        let at = "SELECT kind FROM checkpoints JOIN checkpoint_positions USING(stream,seq)";
        let kind: String = db.query_row(at, [], |row| row.get(0)).unwrap();
        assert_eq!(kind, "safety", "the files were recorded as replaced");
    }

    fn files(&self) -> Files {
        fn add(folder: &Path, files: &mut Files) {
            for entry in fs::read_dir(folder).unwrap() {
                let path = entry.unwrap().path();
                match path.is_dir() {
                    true if path.ends_with(".git") => {}
                    true => add(&path, files),
                    false => {
                        files.insert(path.clone(), fs::read(&path).unwrap());
                    }
                }
            }
        }
        let mut files = Files::new();
        add(&self.work(), &mut files);
        files
    }
}

fn new_folder() -> PathBuf {
    let number = FOLDERS.fetch_add(1, Ordering::Relaxed);
    env::temp_dir().join(format!("checkpoints-kill-{}-{number}", id()))
}

fn rewind(work: &Path, seq: i64) -> Value {
    json!({"issue": {"id": "s", "status": "open", "metadata": {"worktreeRoot": work}}, "seq": seq,
           "terminals": work.with_file_name("terminals")})
}

/// Not a test of its own: the process that is killed.
#[test]
fn child() {
    if let Some(folder) = env::var_os("KILL_FOLDER").map(PathBuf::from) {
        let input = rewind(&folder.join("work"), 1);
        meridian_checkpoints::call(&folder, "rewind", input)
            .unwrap()
            .unwrap();
    }
}

/// What a kill left, in the order in which a rewind reaches it.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Left {
    Unsaved,
    Saved,
    Changed,
}

/// Kill a rewind of a copy of `case`, then use the workstream again.
fn check(case: &Case, at: &str, good: &[Vec<u8>], kill: impl Fn(&Case)) -> Left {
    let case = case.copy();
    let before = case.files();
    kill(&case);
    let same = case.files() == before;
    let list = case.call("history", json!({"stream": "s"}));
    let safety = list
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["kind"] == "safety");
    if let Some(row) = safety {
        case.rewind(row["seq"].as_i64().unwrap());
    }
    assert_eq!(case.files(), before, "{at}: not all files came back");
    case.rewind(1);
    assert_eq!(case.files().into_values().collect::<Vec<_>>(), good, "{at}");
    match (safety, same) {
        (None, _) => Left::Unsaved,
        (_, true) => Left::Saved,
        _ => Left::Changed,
    }
}

#[test]
fn a_killed_rewind_loses_nothing() {
    let case = Case::new();
    let whole = case.copy();
    let commands = whole.killed("never").unwrap();
    let good: Vec<_> = whole.files().into_values().collect();
    assert_ne!(good, case.files().into_values().collect::<Vec<_>>());

    let mut kills: Vec<String> = (1..=commands)
        .flat_map(|n| [format!("{n} before"), format!("{n} after")])
        .collect();
    kills.push("middle".to_owned());
    let next = AtomicU32::new(0);
    let mut left: Vec<(usize, Left)> = std::thread::scope(|scope| {
        let work = || {
            let mut left = Vec::new();
            loop {
                let number = next.fetch_add(1, Ordering::Relaxed) as usize;
                let Some(at) = kills.get(number) else {
                    return left;
                };
                let kill = |case: &Case| assert_eq!(case.killed(at), None, "{at}");
                left.push((number, check(&case, at, &good, kill)));
            }
        };
        let threads: Vec<_> = (0..4).map(|_| scope.spawn(work)).collect();
        threads
            .into_iter()
            .flat_map(|thread| thread.join().unwrap())
            .collect()
    });
    left.sort_by_key(|(number, _)| *number);
    assert_eq!(left.pop().unwrap().1, Left::Changed, "in the middle");
    let kill = |case: &Case| case.killed_before_the_position(commands);
    let last = check(&case, "before the position", &good, kill);
    assert_eq!(last, Left::Changed, "before the position");
    let count = |kind| left.iter().filter(|(_, left)| *left == kind).count();
    let counts = [Left::Unsaved, Left::Saved, Left::Changed].map(count);
    println!(
        "{commands} commands, kills with nothing saved yet, all saved, files changed: {counts:?}"
    );
    assert!(counts.iter().all(|&count| count > 0), "{left:?}");
}
