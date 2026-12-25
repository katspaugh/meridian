//! Prepares a new workstream worktree: it starts from the fetched default branch, gets copy-on-write clones of the
//! chosen checkout's ignored dependency and build folders and links to its env files, so the agent can work without
//! installing or copying secrets. The chosen checkout is called the donor here. Nothing in it is ever changed, except
//! that its Git directory, which the worktree shares, can gain lines in info/exclude.

mod base;
mod clones;
mod disk;
mod donor;
mod git;
mod guide;
mod place;
#[cfg(test)]
mod tests;
mod venv;

use std::path::{Path, PathBuf};
use std::time::Duration;

use meridian_common::Result;
use serde_json::{Value, json};

use base::Fetched;
use disk::Identity;
use git::Git;

pub fn call(_home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    let run = match command {
        "refresh" => refresh,
        "base" => base,
        "link" => link,
        "discard" => discard,
        "guide" => guide,
        _ => return None,
    };
    Some(run(&input))
}

/// `{folder}`: null outside Git, else the repository and what `base` needs of the fetch.
fn refresh(input: &Value) -> Result<Value> {
    let Some((repository, found)) = base::refresh(&Git::default(), &path(input, "folder")?) else {
        return Ok(Value::Null);
    };
    Ok(json!({"repository": text(&repository)?, "found": found.to_json()}))
}

/// `{repository, found?, age?}`, with a `refresh` that ended `age` seconds ago: `[commit, ref, note]`.
fn base(input: &Value) -> Result<Value> {
    let age = input["age"].as_f64().unwrap_or(f64::INFINITY);
    let recent = Fetched::from_json(&input["found"]).filter(|_| age < base::REFRESH_TTL);
    let found = base::base(
        &Git::default(),
        &path(input, "repository")?,
        recent,
        NETWORK_BUDGET,
    );
    Ok(json!([found.commit, found.reference, found.note]))
}

/// Seconds for asking origin its default branch and fetching it, together.
const NETWORK_BUDGET: Duration = Duration::from_secs(30);

/// `{donor, checkout}`: the names placed, the notes for the owner, and each clone's name and identity.
fn link(input: &Value) -> Result<Value> {
    let done = place::link_shared(
        &Git::default(),
        &path(input, "donor")?,
        &path(input, "checkout")?,
    );
    let clones: Vec<_> = done
        .clones
        .iter()
        .map(|(name, at)| json!([name, at.device, at.inode]))
        .collect();
    Ok(json!({"placed": done.placed, "notes": done.notes, "clones": clones}))
}

/// `{checkout, clones}`, with each clone's path and identity.
fn discard(input: &Value) -> Result<Value> {
    let clones = input["clones"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|clone| {
            let (path, device, inode) = (clone[0].as_str(), clone[1].as_i64(), clone[2].as_u64());
            match (path, device, inode) {
                (Some(path), Some(device), Some(inode)) => {
                    Ok((PathBuf::from(path), Identity { device, inode }))
                }
                _ => Err("discard needs each clone's path, device and inode.".into()),
            }
        });
    place::discard(
        &path(input, "checkout")?,
        &clones.collect::<Result<Vec<_>>>()?,
    )?;
    Ok(Value::Null)
}

/// `{metadata}` of a workstream: what its agent is told about its worktree.
fn guide(input: &Value) -> Result<Value> {
    Ok(guide::guide(&input["metadata"]).into())
}

fn path(input: &Value, key: &str) -> Result<PathBuf> {
    Ok(input[key]
        .as_str()
        .ok_or_else(|| format!("{key} is missing."))?
        .into())
}

fn text(path: &Path) -> Result<&str> {
    Ok(path
        .to_str()
        .ok_or_else(|| format!("{} is not UTF-8.", path.display()))?)
}
