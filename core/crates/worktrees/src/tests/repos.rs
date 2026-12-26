//! A bare origin, the owner's checkout of it, which is the donor, and room for worktrees.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};

use crate::disk;
use crate::git::Git;

pub struct Repos {
    pub root: PathBuf,
    pub donor: PathBuf,
}

/// Standard output of a Git that must succeed.
pub fn git(folder: &Path, args: &[&str]) -> String {
    let mut command = Command::new("git");
    for who in ["GIT_AUTHOR", "GIT_COMMITTER"] {
        command
            .env(format!("{who}_NAME"), "t")
            .env(format!("{who}_EMAIL"), "t@e");
    }
    let done = command.arg("-C").arg(folder).args(args).output().unwrap();
    assert!(
        done.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&done.stderr)
    );
    String::from_utf8(done.stdout).unwrap().trim().to_owned()
}

pub fn write(path: &Path, text: &str) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, text).unwrap();
}

/// What is left of Meridian's temporary folders beside the worktrees in `root`.
pub fn beside(root: &Path) -> Vec<PathBuf> {
    let entries = fs::read_dir(root)
        .unwrap()
        .map(|entry| entry.unwrap().path());
    entries
        .filter(|path| {
            path.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with(".wt")
        })
        .collect()
}

impl Repos {
    pub fn new() -> Self {
        static NUMBER: AtomicUsize = AtomicUsize::new(0);
        let number = NUMBER.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!(
            "meridian-worktrees-{}-{number}",
            std::process::id()
        ));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        let repos = Repos {
            donor: root.join("donor"),
            root,
        };
        git(
            &repos.root,
            &["init", "-q", "--bare", "-b", "main", "origin.git"],
        );
        git(&repos.root, &["init", "-q", "-b", "main", "donor"]);
        repos.commit(".gitignore", "node_modules\n.env\n.env.*\n!.env.example\n");
        repos.commit("apps/web/package.json", "{}\n");
        git(&repos.donor, &["remote", "add", "origin", "../origin.git"]);
        git(&repos.donor, &["push", "-q", "-u", "origin", "main"]);
        git(&repos.donor, &["remote", "set-head", "origin", "main"]);
        repos
    }

    pub fn commit(&self, name: &str, text: &str) {
        write(&self.donor.join(name), text);
        git(&self.donor, &["add", name]);
        git(&self.donor, &["commit", "-qm", name]);
    }

    /// Another clone pushes a commit, which this returns.
    pub fn advance_origin(&self) -> String {
        git(&self.root, &["clone", "-q", "origin.git", "other"]);
        let other = self.root.join("other");
        git(&other, &["commit", "-q", "--allow-empty", "-m", "newer"]);
        git(&other, &["push", "-q", "origin", "main"]);
        git(&other, &["rev-parse", "HEAD"])
    }

    pub fn worktree(&self, base: &str) -> PathBuf {
        git(
            &self.donor,
            &["worktree", "add", "-q", "--detach", "../wt", base],
        );
        self.root.join("wt")
    }

    /// Donor folders with a file each.
    pub fn folders(&self, names: &[&str]) {
        for name in names {
            write(&self.donor.join(name).join("a.txt"), "donor\n");
        }
    }

    pub fn exclude(&self) -> PathBuf {
        self.donor.join(".git/info/exclude")
    }

    pub fn excluded(&self) -> String {
        let text = fs::read_to_string(self.exclude()).unwrap_or_default();
        text.split_inclusive('\n')
            .filter(|line| !line.starts_with('#'))
            .collect()
    }

    /// Git, after this shell script.
    pub fn git_that(&self, script: &str) -> Git {
        let path = self.root.join("git-stand-in");
        write(&path, &format!("#!/bin/sh\n{script}\nexec git \"$@\"\n"));
        fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
        Git::at(&path)
    }
}

impl Drop for Repos {
    fn drop(&mut self) {
        super::HOOK.set(None);
        let _ = disk::remove(&self.root);
    }
}
