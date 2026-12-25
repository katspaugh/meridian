//! The commit a new worktree starts from.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::git::Git;

/// Seconds. A long-lived bridge process must not reuse an old fetch.
pub const REFRESH_TTL: f64 = 120.0;

/// The network part of choosing a base.
#[derive(Clone, Debug, PartialEq)]
pub struct Fetched {
    pub has_origin: bool,
    pub branch: Option<String>,
    /// Whether origin itself named the branch.
    pub asked: bool,
    pub fetched: bool,
}

impl Fetched {
    pub fn to_json(&self) -> Value {
        json!([self.has_origin, self.branch, self.asked, self.fetched])
    }

    pub fn from_json(value: &Value) -> Option<Self> {
        Some(Fetched {
            has_origin: value[0].as_bool()?,
            branch: value[1].as_str().map(str::to_owned),
            asked: value[2].as_bool()?,
            fetched: value[3].as_bool()?,
        })
    }
}

#[derive(Debug, PartialEq)]
pub struct Base {
    pub commit: Option<String>,
    /// The remote ref the commit came from.
    pub reference: Option<String>,
    /// For the owner, when the commit is not that of the freshly fetched current default branch.
    pub note: Option<String>,
}

/// Origin can change its default branch, so ask it first; fall back to the remembered origin/HEAD when origin cannot be
/// reached.
fn default_branch(git: &Git, repository: &Path, limit: Duration) -> (Option<String>, bool) {
    let answer = git.remote(
        repository,
        &["ls-remote", "--symref", "origin", "HEAD"],
        limit,
    );
    let named = answer
        .as_deref()
        .unwrap_or_default()
        .lines()
        .find_map(|line| {
            let mut words = line.strip_prefix("ref: refs/heads/")?.split_whitespace();
            let branch = words.next()?;
            (words.next() == Some("HEAD") && words.next().is_none()).then(|| branch.to_owned())
        });
    if named.is_some() {
        return (named, true);
    }
    let head = git.output(
        repository,
        &["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
    );
    (
        head.and_then(|head| Some(head.strip_prefix("origin/")?.to_owned())),
        false,
    )
}

pub fn fetch_default(git: &Git, repository: &Path, budget: Duration) -> Fetched {
    let mut found = Fetched {
        has_origin: false,
        branch: None,
        asked: false,
        fetched: false,
    };
    if git
        .output(repository, &["remote", "get-url", "origin"])
        .is_none()
    {
        return found;
    }
    found.has_origin = true;
    let deadline = Instant::now() + budget;
    let remaining = || {
        deadline
            .saturating_duration_since(Instant::now())
            .max(Duration::from_secs(1))
    };
    (found.branch, found.asked) = default_branch(git, repository, remaining());
    if let Some(branch) = &found.branch {
        let refs = format!("+refs/heads/{branch}:refs/remotes/origin/{branch}");
        let fetch = [
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            "origin",
            &refs,
        ];
        found.fetched = git.remote(repository, &fetch, remaining()).is_some();
    }
    found
}

/// Fetch the default branch of the checkout that holds `folder` ahead of `base`. The bridge does this before it takes
/// bridge.lock, which every other command and agent hook waits on, so a slow remote stalls nothing.
pub fn refresh(git: &Git, folder: &Path) -> Option<(PathBuf, Fetched)> {
    if !folder.is_dir() {
        return None;
    }
    let top = git
        .output(folder, &["rev-parse", "--show-toplevel"])
        .filter(|top| !top.is_empty())?;
    let repository = PathBuf::from(top).canonicalize().ok()?;
    let found = fetch_default(git, &repository, crate::NETWORK_BUDGET);
    Some((repository, found))
}

/// `recent` is what a `refresh` found; without it this fetches.
pub fn base(git: &Git, repository: &Path, recent: Option<Fetched>, budget: Duration) -> Base {
    let head = git.output(repository, &["rev-parse", "--verify", "HEAD^{commit}"]);
    let found = recent.unwrap_or_else(|| fetch_default(git, repository, budget));
    let from_head = |note: Option<String>| Base {
        commit: head.clone(),
        reference: None,
        note,
    };
    if !found.has_origin {
        return from_head(None);
    }
    let Some(branch) = found.branch else {
        return from_head(Some(
            "Could not find origin's default branch, so this worktree starts from the checkout's current commit.".into(),
        ));
    };
    let reference = format!("origin/{branch}");
    let commit = git.output(
        repository,
        &[
            "rev-parse",
            "--verify",
            &format!("refs/remotes/{reference}^{{commit}}"),
        ],
    );
    if commit.as_deref().is_none_or(str::is_empty) {
        return from_head(Some(format!(
            "Could not fetch {branch} from origin, so this worktree starts from the checkout's current commit."
        )));
    }
    let note = if !found.fetched {
        Some(format!(
            "Could not fetch {branch} from origin, so this worktree starts from the last fetched {reference}, which may \
             be behind."
        ))
    } else if !found.asked {
        Some(format!(
            "Could not ask origin for its default branch, so this worktree starts from {reference}, fetched just now, \
             which origin may no longer use as its default branch."
        ))
    } else {
        None
    };
    Base {
        commit,
        reference: Some(reference),
        note,
    }
}
