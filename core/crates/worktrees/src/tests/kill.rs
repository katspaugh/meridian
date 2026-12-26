//! The program is killed before each change to files that it makes, in turn, and the donor stays whole.

use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{MetadataExt, PermissionsExt, symlink};
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::Command;

use super::hook;
use super::repos::{Repos, git, write};
use crate::git::Git;
use crate::place::{discard, link_shared};

const FOLDER: &str = "MERIDIAN_TEST_KILL_FOLDER";
/// Such as `move 2`: the third move. A folder's entries come in no fixed order, so numbers of all steps would not do.
const STEP: &str = "MERIDIAN_TEST_KILL_STEP";

/// Not a test of its own: the process that `the_donor_stays_whole` kills.
#[test]
#[ignore = "run by the_donor_stays_whole"]
fn victim() {
    let root = PathBuf::from(env::var_os(FOLDER).unwrap());
    let last = env::var(STEP).unwrap();
    let mut log = OpenOptions::new()
        .append(true)
        .create(true)
        .open(root.join("steps"))
        .unwrap();
    let mut counts = BTreeMap::new();
    hook(move |operation, _| {
        let count = counts.entry(operation.to_owned()).or_insert(0);
        let step = format!("{operation} {count}");
        *count += 1;
        writeln!(log, "{step}")?;
        if step == last {
            // SAFETY: a plain system call.
            unsafe { libc::kill(libc::getpid(), libc::SIGKILL) };
            // Another thread of the test may be the first to end.
            loop {
                std::thread::park();
            }
        }
        Ok(())
    });
    let checkout = root.join("wt");
    let clones = link_shared(&Git::default(), &root.join("donor"), &checkout).clones;
    let clones = clones
        .into_iter()
        .map(|(name, id)| (checkout.join(name), id));
    discard(&checkout, &clones.collect::<Vec<_>>()).unwrap();
}

/// Runs the victim, killed before a step or not at all, and returns the steps up to that one.
fn run(root: &Path, last: Option<&str>) -> Vec<String> {
    let _ = fs::remove_file(root.join("steps"));
    let mut command = Command::new(env::current_exe().unwrap());
    command.args(["--exact", "tests::kill::victim", "--ignored"]);
    let done = command
        .env(FOLDER, root)
        .env(STEP, last.unwrap_or_default())
        .output()
        .unwrap();
    let said = String::from_utf8_lossy(&done.stdout);
    let steps = fs::read_to_string(root.join("steps")).unwrap();
    let steps: Vec<_> = steps.lines().map(str::to_owned).collect();
    if last.is_some() {
        assert_eq!(
            done.status.signal(),
            Some(libc::SIGKILL),
            "{last:?}: {said}"
        );
        assert_eq!(steps.last().map(String::as_str), last);
    } else {
        assert!(done.status.success(), "{said}");
    }
    steps
}

/// Everything that can be told apart about a tree, except Git's own folder.
pub fn whole(folder: &Path) -> BTreeMap<PathBuf, String> {
    let (mut found, mut folders) = (BTreeMap::new(), vec![folder.to_owned()]);
    while let Some(folder) = folders.pop() {
        let at = fs::symlink_metadata(&folder).unwrap();
        found.insert(folder.clone(), format!("{} {:o}", at.ino(), at.mode()));
        for entry in fs::read_dir(folder).unwrap() {
            let path = entry.unwrap().path();
            let at = fs::symlink_metadata(&path).unwrap();
            if at.is_dir() {
                if !path.ends_with(".git") {
                    folders.push(path);
                }
                continue;
            }
            let content = if at.is_symlink() {
                fs::read_link(&path)
                    .unwrap()
                    .into_os_string()
                    .into_encoded_bytes()
            } else {
                fs::read(&path).unwrap()
            };
            let changed = (at.mtime(), at.mtime_nsec(), at.ctime(), at.ctime_nsec());
            found.insert(
                path,
                format!("{} {:o} {changed:?} {content:?}", at.ino(), at.mode()),
            );
        }
    }
    found
}

/// A donor for which every operation is needed. Without clones, as on Linux, only those for links are.
fn donor() -> Repos {
    let repos = Repos::new();
    // The worktree ignores neither target nor Pods, and Pods cannot even be hidden there.
    repos.commit(".gitignore", "node_modules/\n.env\n.venv/\n!Pods/\n");
    git(&repos.donor, &["branch", "older"]);
    repos.commit(
        ".gitignore",
        "node_modules/\n.env\n.venv/\ntarget/\nPods/\n.build/\n",
    );
    repos.folders(&[
        "node_modules/pkg",
        "node_modules/locked",
        "apps/web/node_modules",
        "target",
        "Pods",
        ".build",
    ]);
    let donor = &repos.donor;
    write(&donor.join(".env"), "SECRET=1\n");
    write(&donor.join("node_modules/pkg/.env"), "SECRET=2\n");
    symlink(donor.join("apps/web"), donor.join("node_modules/web")).unwrap();
    // Not cloned: the first is linked, and the second leads through it and is left out.
    fs::remove_dir_all(donor.join("apps/web/node_modules")).unwrap();
    symlink(donor.join("target"), donor.join("apps/web/node_modules")).unwrap();
    symlink("../apps/web/node_modules/a.txt", donor.join(".build/deps")).unwrap();
    let python = format!("#!{}/.venv/bin/python\n", donor.display());
    write(&donor.join(".venv/bin/tool"), &python);
    write(
        &donor.join(".venv/bin/activate"),
        &format!("VIRTUAL_ENV={}/.venv\n", donor.display()),
    );
    write(&donor.join(".venv/pyvenv.cfg"), "");
    #[cfg(target_os = "macos")]
    assert!(
        Command::new("chflags")
            .arg("uchg")
            .arg(donor.join("Pods/a.txt"))
            .status()
            .unwrap()
            .success()
    );
    fs::set_permissions(
        donor.join("node_modules/locked"),
        fs::Permissions::from_mode(0o555),
    )
    .unwrap();
    repos
}

#[test]
fn the_donor_stays_whole() {
    let repos = donor();
    let before = whole(&repos.donor);
    let exclude = fs::read_to_string(repos.exclude()).unwrap();
    let status = git(&repos.donor, &["status", "--porcelain"]);
    let check = |last: Option<&str>| {
        let checkout = repos.worktree("older");
        let steps = run(&repos.root, last);
        let place = format!("killed before {last:?}");
        assert!(before == whole(&repos.donor), "{place}");
        assert_eq!(
            git(&repos.donor, &["status", "--porcelain"]),
            status,
            "{place}"
        );
        // The Git folder is shared. A line for a path that did not get there may stay in it, but only a whole one.
        let excluded = fs::read_to_string(repos.exclude()).unwrap();
        let added = excluded
            .strip_prefix(&exclude)
            .unwrap_or_else(|| panic!("{place}: {excluded}"));
        let paths = [
            "target",
            "Pods",
            "node_modules",
            "apps/web/node_modules",
            ".build",
        ];
        let lines = paths.map(|path| format!("/{path}\n"));
        assert!(
            added
                .split_inclusive('\n')
                .all(|line| lines.iter().any(|whole| whole == line)),
            "{place}: {added}"
        );
        // What is left behind can be removed as usual, and that harms the donor no more than the kill did.
        write(&repos.exclude(), &format!("{exclude}{}", lines.concat()));
        git(
            &repos.donor,
            &["worktree", "remove", checkout.to_str().unwrap()],
        );
        for left in super::repos::beside(&repos.root) {
            crate::disk::remove(&left).unwrap();
        }
        assert!(before == whole(&repos.donor), "{place}, then removed");
        write(&repos.exclude(), &exclude);
        steps
    };
    let steps = check(None);
    for step in &steps {
        check(Some(step));
    }
    let mut wanted = BTreeSet::from([
        "make_temporary",
        "clone",
        "link",
        "set_mode",
        "append",
        "remove",
    ]);
    if cfg!(target_os = "macos") {
        wanted.extend([
            "identity", "unlink", "rewrite", "fill", "move", "truncate", "take", "unlock",
        ]);
    }
    let taken = steps
        .iter()
        .filter_map(|step| Some(step.split_once(' ')?.0));
    assert_eq!(taken.collect::<BTreeSet<_>>(), wanted);
    println!("killed before each of {} steps: {steps:?}", steps.len());
}
