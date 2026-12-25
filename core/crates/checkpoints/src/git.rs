//! Git as Meridian runs it on the owner's repository, and the files of a worktree as a tree.

use std::collections::{BTreeSet, HashSet};
use std::ffi::OsStr;
use std::fs::{self, DirBuilder, File, TryLockError};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread::sleep;
use std::time::{Duration, Instant, SystemTime};
use std::{env, process};

use meridian_common::{Result, run};

/// The owner's repository hooks and Git settings must not act on, or be told about, Meridian's own snapshots.
const OPTIONS: [&str; 6] = [
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.splitIndex=false",
    "core.safecrlf=false",
    "submodule.recurse=false",
    "advice.addEmbeddedRepo=false",
];

/// A worktree, and how long one step in it may take.
#[derive(Clone, Copy)]
pub struct Worktree<'a> {
    pub root: &'a Path,
    pub limit: Duration,
}

pub struct Git {
    command: Command,
    name: String,
    stdin: Vec<u8>,
    limit: Duration,
    /// Also an answer, beside 0.
    accept: i32,
}

impl Git {
    pub fn index(mut self, index: &Path) -> Self {
        self.command.env("GIT_INDEX_FILE", index);
        self
    }

    pub fn stdin(mut self, stdin: Vec<u8>) -> Self {
        self.stdin = stdin;
        self
    }

    fn or(mut self, status: i32) -> Self {
        self.accept = status;
        self
    }

    pub fn bytes(mut self) -> Result<Vec<u8>> {
        let done = run(&mut self.command, &self.stdin, self.limit)?;
        if done.status.success() || done.status.code() == Some(self.accept) {
            return Ok(done.stdout);
        }
        let problem = String::from_utf8_lossy(&done.stderr).trim().to_owned();
        Err(match problem.is_empty() {
            true => format!("git {} failed.", self.name),
            false => problem,
        }
        .into())
    }

    pub fn text(self) -> Result<String> {
        Ok(String::from_utf8(self.bytes()?)?.trim().to_owned())
    }
}

impl<'a> Worktree<'a> {
    pub fn git(&self, args: &[&str]) -> Git {
        let mut command = Command::new("git");
        // A caller inside another repository, such as a Git hook, must not redirect these commands.
        for (name, _) in env::vars_os().filter(|(name, _)| name.as_bytes().starts_with(b"GIT_")) {
            command.env_remove(name);
        }
        command.env("LC_ALL", "C").env("GIT_OPTIONAL_LOCKS", "0");
        if args[0] == "add" {
            command.env("GIT_LITERAL_PATHSPECS", "1"); // check-ignore refuses this setting.
        }
        for option in OPTIONS {
            command.args(["-c", option]);
        }
        command.arg("-C").arg(self.root).args(args);
        Git {
            command,
            name: args[0].to_owned(),
            stdin: Vec::new(),
            limit: self.limit,
            accept: 0,
        }
    }

    /// One snapshot or rewind of a worktree at a time, across the hooks of all its terminals and across versions.
    /// Released when the file is closed.
    pub fn lock(&self) -> Result<File> {
        let folder = self.git(&["rev-parse", "--absolute-git-dir"]).text()?;
        let path = Path::new(&folder).join("meridian-checkpoints.lock");
        let file = File::options().append(true).create(true).open(path)?;
        let end = Instant::now() + self.limit;
        loop {
            match file.try_lock() {
                Ok(()) => return Ok(file),
                Err(TryLockError::Error(error)) => return Err(error.into()),
                Err(TryLockError::WouldBlock) if Instant::now() > end => {
                    return Err(
                        "Another checkpoint of this workstream is still being saved. Try again."
                            .into(),
                    );
                }
                Err(TryLockError::WouldBlock) => sleep(Duration::from_millis(50)),
            }
        }
    }

    /// The files as they are now: tracked and new ones, without the ignored.
    pub fn files(self) -> Result<Files<'a>> {
        let folder = Folder::new()?;
        let index = folder.0.join("index");
        let actual = self
            .git(&["rev-parse", "--path-format=absolute", "--git-path", "index"])
            .text()?;
        if Path::new(&actual).exists() {
            fs::copy(&actual, &index)?;
            // With the index's own time, so Git still rereads a file that changed right after it was written.
            let written = fs::metadata(&actual)?.modified()?;
            File::options()
                .write(true)
                .open(&index)?
                .set_modified(written)?;
        }
        let mut files = Files {
            worktree: self,
            index,
            tree: String::new(),
            _folder: folder,
        };
        files.git(&["add", "-A", "--", "."]).bytes()?;
        files.tree = files.git(&["write-tree"]).text()?;
        Ok(files)
    }
}

/// A folder of this process, removed with what is in it.
struct Folder(PathBuf);

impl Folder {
    fn new() -> Result<Folder> {
        let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH)?;
        let name = format!("meridian-checkpoint-{}-{}", process::id(), now.as_nanos());
        let path = env::temp_dir().join(name);
        DirBuilder::new().mode(0o700).create(&path)?;
        Ok(Folder(path))
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// A snapshot in an index of its own, so the worktree's index, branch and history never change.
pub struct Files<'a> {
    worktree: Worktree<'a>,
    index: PathBuf,
    pub tree: String,
    _folder: Folder,
}

fn names(list: &[u8]) -> impl Iterator<Item = &[u8]> {
    list.split(|&byte| byte == 0)
        .filter(|name| !name.is_empty())
}

impl Files<'_> {
    fn git(&self, args: &[&str]) -> Git {
        self.worktree.git(args).index(&self.index)
    }

    /// Add the ignored files that `target` would replace, with a file or a folder, so that they are saved first.
    pub fn include_ignored(&mut self, target: &str) -> Result<()> {
        let listed = self.git(&["ls-files", "-z"]).bytes()?;
        let known: HashSet<&[u8]> = names(&listed).collect();
        let listed = self
            .worktree
            .git(&["ls-tree", "-r", "-z", target])
            .bytes()?;
        // `MODE TYPE HASH<tab>NAME`. A repository inside, which is a commit here, is never replaced or removed.
        let (mut wanted, mut files) = (Vec::new(), HashSet::new());
        for entry in names(&listed) {
            let tab = entry
                .iter()
                .position(|&c| c == b'\t')
                .ok_or("git ls-tree gave no name.")?;
            let name = &entry[tab + 1..];
            wanted.push(name);
            if !entry.starts_with(b"160000 ") {
                files.insert(name);
            }
        }
        let root = self.worktree.root.canonicalize()?;
        let there = |name: &&[u8]| {
            let name = Path::new(OsStr::from_bytes(name));
            let path = self.worktree.root.join(name);
            let folder = |path: &Path| path.parent().map(Path::to_path_buf).unwrap_or_default();
            // Git itself refuses to write through a linked folder.
            (path.is_symlink() || path.exists())
                && folder(&path)
                    .canonicalize()
                    .is_ok_and(|real| real == folder(&root.join(name)))
        };
        // Each file and the folders it is in: an ignored file can be in the place of either.
        let places: BTreeSet<&[u8]> = wanted
            .into_iter()
            .flat_map(|name| {
                let ends = (0..=name.len()).filter(|&at| name.get(at).is_none_or(|&c| c == b'/'));
                ends.map(move |end| &name[..end])
            })
            .collect();
        let mut found = Vec::new();
        for name in places.into_iter().filter(|name| !known.contains(name)) {
            let path = Path::new(OsStr::from_bytes(name));
            let folder = self.worktree.root.join(path);
            // A folder in the place of a folder stays, and only the files in it are looked at.
            if (files.contains(name) || folder.is_symlink() || folder.is_file()) && there(&name) {
                self.unsaved(path, &known, &mut found)?;
            }
        }
        if !found.is_empty() {
            let add = ["add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"];
            self.git(&add).stdin(found.join(&0)).bytes()?;
        }
        self.tree = self.git(&["write-tree"]).text()?;
        Ok(())
    }

    /// Add to `found` the files at `path`, in every folder below it, that are not `known`.
    fn unsaved(&self, path: &Path, known: &HashSet<&[u8]>, found: &mut Vec<Vec<u8>>) -> Result<()> {
        let name = path.as_os_str().as_bytes();
        let full = self.worktree.root.join(path);
        if known.contains(name) {
            return Ok(());
        }
        if path.file_name() == Some(OsStr::new(".git")) {
            let place = path.parent().unwrap_or(path).display();
            return Err(format!(
                "The folder {place} is a Git repository in the place of a file of this checkpoint. Move it away and \
                 try again."
            )
            .into());
        }
        if full.is_symlink() || !full.is_dir() {
            found.push(name.to_owned());
        } else {
            for entry in full.read_dir()? {
                self.unsaved(&path.join(entry?.file_name()), known, found)?;
            }
        }
        Ok(())
    }

    /// Change the files to `target`. Git checks every file first and changes none when one was edited since the
    /// snapshot or an unsaved file is in the way.
    pub fn become_tree(&self, target: &str) -> Result<()> {
        let current = self.tree.as_str();
        self.git(&["read-tree", "-m", "-u", current, target])
            .bytes()?;
        let changes = [
            "diff-tree",
            "-r",
            "-z",
            "--no-renames",
            "--diff-filter=D",
            "--name-only",
        ];
        let removed = self
            .worktree
            .git(&[&changes[..], &[current, target]].concat())
            .bytes()?;
        // Nothing can be put back where a folder is now, or below a link or a file that took the place of a folder.
        // Git refuses to look through the link.
        let covered = |name: &&[u8]| {
            let path = Path::new(OsStr::from_bytes(name));
            let folders = path.ancestors().skip(1);
            self.worktree.root.join(path).is_dir()
                || folders
                    .filter(|folder| *folder != Path::new(""))
                    .map(|folder| self.worktree.root.join(folder))
                    .any(|folder| folder.is_symlink() || folder.is_file())
        };
        let removed: Vec<&[u8]> = names(&removed).filter(|name| !covered(name)).collect();
        if removed.is_empty() {
            return Ok(());
        }
        let removed = removed.join(&0);
        // Dependencies and env files look new to a turn that broke .gitignore. Ignored again, they are not its work.
        let kept = self
            .git(&["check-ignore", "-z", "--stdin"])
            .stdin(removed)
            .or(1)
            .bytes()?;
        if !kept.is_empty() {
            self.git(&["read-tree", current]).bytes()?;
            self.git(&["checkout-index", "-z", "--stdin"])
                .stdin(kept)
                .bytes()?;
        }
        Ok(())
    }
}
