//! Putting clones and links into a worktree, and taking them out again.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use meridian_common::Result;

use crate::clones::{Setup, stage};
use crate::disk::{self, Identity};
use crate::donor::{LINKED_DIRECTORIES, leaf, shared_paths};
use crate::git::Git;

#[derive(Debug, Default)]
pub struct Prepared {
    /// All hidden from Git. Those that are not in `clones` are links to the donor.
    pub placed: Vec<String>,
    /// For the owner.
    pub notes: Vec<String>,
    /// What `discard` needs.
    pub clones: Vec<(String, Identity)>,
}

/// Clone or link each shared path into the new worktree, where its folder exists and nothing is there yet. It never
/// fails: a path it cannot place, or cannot hide from Git, is left out. Clones are prepared in a folder beside the
/// worktree, so an unfinished one never appears in it.
pub fn link_shared(git: &Git, donor: &Path, checkout: &Path) -> Prepared {
    let mut done = Prepared::default();
    let (Ok(donor), Ok(inside)) = (donor.canonicalize(), checkout.canonicalize()) else {
        return done;
    };
    let setup = Setup {
        donor: &donor,
        checkout: &inside,
    };
    let names: Vec<_> = shared_paths(git, &donor, checkout)
        .into_iter()
        .filter(|name| free(&inside, name))
        .collect();
    let staging = beside(&inside).ok();
    // Without a folder for them nothing can be cloned, but the rest can still be linked.
    let copies = staging
        .as_ref()
        .and_then(|staging| stage(&setup, &names, staging).ok())
        .unwrap_or_default();
    for name in names {
        if let Ok(clone) = fill(git, &setup, &name, &copies) {
            done.clones.extend(clone.map(|clone| (name.clone(), clone)));
            done.placed.push(name);
        }
    }
    if let Some(staging) = staging.filter(|staging| disk::remove(staging).is_err()) {
        done.notes.push(format!(
            "Could not delete Meridian's temporary folder {}. It is safe to delete.",
            staging.display()
        ));
    }
    done
}

/// A temporary folder on the worktree's volume, outside it.
fn beside(checkout: &Path) -> io::Result<PathBuf> {
    let (Some(parent), Some(name)) = (checkout.parent(), checkout.file_name()) else {
        return Err(io::ErrorKind::InvalidInput.into());
    };
    disk::make_temporary(parent, &format!(".{}-", name.to_string_lossy()))
}

/// Whether the path can be filled. A tracked symlinked folder could lead outside the worktree; never write there.
fn free(checkout: &Path, name: &str) -> bool {
    let place = checkout.join(name);
    let folder = place.parent().and_then(|folder| folder.canonicalize().ok());
    folder.is_some_and(|folder| folder.is_dir() && folder.starts_with(checkout))
        && !disk::exists(&place)
}

fn fill(
    git: &Git,
    setup: &Setup,
    name: &str,
    copies: &BTreeMap<String, PathBuf>,
) -> Result<Option<Identity>> {
    let copy = copies.get(name).map(PathBuf::as_path);
    let clone = copy.map(disk::identity).transpose()?;
    if !free(setup.checkout, name) {
        return Err(format!("{name} is there already.").into());
    }
    place(git, setup, name, copy)?;
    Ok(clone)
}

/// Put one donor path into the worktree: `copy`, its finished clone, or without one a link. A folder without a clone is
/// linked or left out, by LINKED_DIRECTORIES. Nothing enters the worktree before Git ignores it. When it fails, the
/// worktree and info/exclude are as they were.
fn place(git: &Git, setup: &Setup, name: &str, copy: Option<&Path>) -> Result<()> {
    let (target, end) = (setup.donor.join(name), setup.checkout.join(name));
    if copy.is_none() && target.is_dir() && !LINKED_DIRECTORIES.contains(&leaf(name)) {
        return Err(format!("{name} cannot be cloned.").into());
    }
    // A pattern such as `node_modules/` does not match a link.
    let shown = if copy.is_some() {
        format!("{name}/")
    } else {
        name.to_owned()
    };
    let mut line = None;
    let mut enter = || -> Result<()> {
        if visible(git, setup.checkout, &shown) {
            line = exclude(git, setup.checkout, name)?;
            if visible(git, setup.checkout, &shown) {
                return Err(format!("{name} cannot be hidden from Git.").into());
            }
        }
        match copy {
            Some(copy) => disk::move_new(copy, &end)?,
            None => disk::link(&target, &end)?,
        }
        Ok(())
    };
    let entered = enter();
    if let (Err(_), Some(line)) = (&entered, line) {
        line.undo()?;
    }
    entered
}

/// Whether Git would show the path as untracked. When Git cannot answer, it counts as shown.
fn visible(git: &Git, checkout: &Path, name: &str) -> bool {
    !git.run(checkout, &["check-ignore", "-q", "--", name])
        .is_ok_and(|done| done.status.success())
}

/// An info/exclude pattern that matches exactly this repository-relative path.
pub fn literal(name: &str) -> String {
    let mut escaped = String::from("/");
    for letter in name.trim_end_matches(' ').chars() {
        if matches!(letter, '\\' | '*' | '?' | '[' | ']') {
            escaped.push('\\');
        }
        escaped.push(letter);
    }
    escaped + &"\\ ".repeat(name.len() - name.trim_end_matches(' ').len())
}

/// A line that was added to info/exclude.
struct Line {
    file: PathBuf,
    before: Vec<u8>,
    added: Vec<u8>,
}

impl Line {
    /// Take it out again, unless the file has changed since.
    fn undo(self) -> io::Result<()> {
        if fs::read(&self.file)? == [self.before.as_slice(), &self.added].concat() {
            disk::truncate(&self.file, self.before.len() as u64)?;
        }
        Ok(())
    }
}

/// A pattern such as `node_modules/` matches directories only, not a link. Append the exact path to info/exclude, which
/// lives in the shared Git directory and so applies to every checkout of the repository. None: the line was there.
fn exclude(git: &Git, checkout: &Path, name: &str) -> Result<Option<Line>> {
    let asked = [
        "rev-parse",
        "--path-format=absolute",
        "--git-path",
        "info/exclude",
    ];
    let file = git.output(checkout, &asked).filter(|path| !path.is_empty());
    let file = PathBuf::from(file.ok_or("Git did not report its info/exclude path.")?);
    let before = if file.exists() {
        fs::read(&file)?
    } else {
        Vec::new()
    };
    let line = literal(name);
    if before
        .split(|byte| *byte == b'\n')
        .any(|there| there.strip_suffix(b"\r").unwrap_or(there) == line.as_bytes())
    {
        return Ok(None);
    }
    let start = if before.is_empty() || before.ends_with(b"\n") {
        ""
    } else {
        "\n"
    };
    let added = format!("{start}{line}\n").into_bytes();
    disk::append(&file, &added)?;
    Ok(Some(Line {
        file,
        before,
        added,
    }))
}

/// Delete the clones that `link_shared` recorded. Fails before deleting any if one is not a path of the worktree or
/// something else took its place, so that the caller leaves the worktree alone. Each is first moved out of the worktree.
pub fn discard(checkout: &Path, clones: &[(PathBuf, Identity)]) -> Result<()> {
    for (folder, _) in clones {
        disk::inside(checkout, folder).map_err(|error| format!("{}: {error}", folder.display()))?;
    }
    let present: Vec<_> = clones
        .iter()
        .filter(|(folder, _)| disk::exists(folder))
        .collect();
    for (folder, original) in &present {
        if disk::identity(folder)? != *original {
            return Err(format!("{} was replaced during creation.", folder.display()).into());
        }
    }
    if present.is_empty() {
        return Ok(());
    }
    let trash = beside(checkout)?;
    for (number, (folder, original)) in present.iter().enumerate() {
        let moved = trash.join(number.to_string());
        if let Err(error) = disk::take(checkout, folder, &moved) {
            disk::remove(&trash)?; // Holds only clones.
            return Err(format!("{}: {error}", folder.display()).into());
        }
        if disk::identity(&moved)? != *original {
            return Err(format!(
                "{} was replaced during creation. Its replacement is now {}.",
                folder.display(),
                moved.display()
            )
            .into());
        }
    }
    Ok(disk::remove(&trash)?)
}
