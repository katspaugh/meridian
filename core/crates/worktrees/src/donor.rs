//! Which paths of the donor a new worktree gets.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use crate::git::Git;

const CLONED_DIRECTORIES: [&str; 5] = ["node_modules", ".venv", ".build", "target", "Pods"];
/// Linked when they cannot be cloned. The others are left out then: a build or install through a link would write into
/// the donor, and the agent can create its own.
pub const LINKED_DIRECTORIES: [&str; 1] = ["node_modules"];

pub fn leaf(name: &str) -> &str {
    name.rsplit('/').next().unwrap_or(name)
}

/// `.env` and `.env.*`.
pub fn secret(leaf: &str) -> bool {
    leaf == ".env"
        || leaf
            .strip_prefix(".env.")
            .is_some_and(|rest| !rest.is_empty() && !rest.contains('\n'))
}

pub fn env_file(path: &Path) -> bool {
    path.file_name()
        .and_then(|name| name.to_str())
        .is_some_and(secret)
        && path.is_file()
}

/// Whether this donor path is one to prepare: a dependency or build folder or a .env file, under a name an info/exclude
/// line can hold.
fn shared(donor: &Path, name: &str) -> bool {
    if name.contains(['\n', '\r']) {
        return false;
    }
    let path = donor.join(name);
    if CLONED_DIRECTORIES.contains(&leaf(name)) {
        path.is_dir()
    } else {
        secret(leaf(name)) && path.is_file()
    }
}

/// Ignored dependency and build folders and .env files anywhere in the donor, relative to it and sorted. Git lists a
/// wholly ignored folder as one entry; when the new worktree has that folder, whatever its name, it is kept and only
/// looked into. Nothing inside a listed folder is listed itself, as it comes with that folder. A name that is not UTF-8
/// is left out.
pub fn shared_paths(git: &Git, donor: &Path, checkout: &Path) -> Vec<String> {
    let list = [
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
    ];
    let listing = git
        .run(donor, &list)
        .ok()
        .filter(|done| done.status.success());
    let there = |name: &str| checkout.join(name).is_dir();
    let mut paths = BTreeSet::new();
    for entry in listing
        .iter()
        .flat_map(|done| done.stdout.split(|byte| *byte == 0))
    {
        let Ok(entry) = std::str::from_utf8(entry) else {
            continue;
        };
        let name = entry.trim_end_matches('/');
        if name.is_empty() {
            continue;
        }
        if shared(donor, name) && !there(name) {
            paths.insert(name.to_owned());
        } else if entry.ends_with('/') && there(name) {
            look_into(donor, name, &there, &mut paths);
        }
    }
    let inside = |name: &str| {
        name.match_indices('/')
            .any(|(end, _)| paths.contains(&name[..end]))
    };
    paths.iter().filter(|name| !inside(name)).cloned().collect()
}

fn look_into(
    donor: &Path,
    folder: &str,
    there: &impl Fn(&str) -> bool,
    paths: &mut BTreeSet<String>,
) {
    for entry in fs::read_dir(donor.join(folder))
        .into_iter()
        .flatten()
        .flatten()
    {
        let Ok(child) = entry.file_name().into_string() else {
            continue;
        };
        let name = format!("{folder}/{child}");
        let kept = there(&name);
        if shared(donor, &name) && !kept {
            paths.insert(name.clone());
        }
        let real_folder = entry.file_type().is_ok_and(|kind| kind.is_dir());
        if real_folder && child != ".git" && (kept || !CLONED_DIRECTORIES.contains(&child.as_str()))
        {
            look_into(donor, &name, there, paths);
        }
    }
}
