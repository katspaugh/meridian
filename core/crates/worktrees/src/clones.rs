//! Clones of the donor's folders, finished beside the worktree before they are moved into it: nothing in them may lead
//! back into the donor.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};

use crate::disk;
use crate::donor::{LINKED_DIRECTORIES, env_file, leaf, secret};
use crate::venv;

/// One donor and the worktree that is being prepared, both without links in their paths.
pub struct Setup<'a> {
    pub donor: &'a Path,
    pub checkout: &'a Path,
}

/// The final path of each clone in the worktree -> its copy, and of each folder that will be linked -> a symlink like
/// it. Letter case counts only where it does on the worktree's volume.
pub struct Plan {
    case_sensitive: bool,
    copies: HashMap<Vec<u8>, PathBuf>,
}

impl Plan {
    fn new(checkout: &Path) -> Self {
        Plan {
            case_sensitive: case_sensitive(checkout),
            copies: HashMap::new(),
        }
    }

    fn key(&self, path: &Path) -> Vec<u8> {
        match path.to_str() {
            Some(text) if !self.case_sensitive => text
                .chars()
                .flat_map(char::to_uppercase)
                .flat_map(char::to_lowercase)
                .collect::<String>()
                .into(),
            _ => path.as_os_str().as_bytes().to_vec(),
        }
    }

    fn insert(&mut self, path: &Path, copy: PathBuf) {
        self.copies.insert(self.key(path), copy);
    }

    fn remove(&mut self, path: &Path) {
        self.copies.remove(&self.key(path));
    }

    /// Where `path` of the finished worktree is now.
    pub fn staged(&self, path: &Path) -> PathBuf {
        path.ancestors()
            .find_map(|head| {
                Some(join(
                    self.copies.get(&self.key(head))?,
                    path.strip_prefix(head).ok()?,
                ))
            })
            .unwrap_or_else(|| path.to_owned())
    }

    /// Where the link text `target` in `folder` leads once everything planned is in place, or None if it loops. Unlike
    /// realpath, this reads links below planned paths, where nothing is yet, from their copies.
    pub fn follow(&self, folder: &Path, target: &Path) -> Option<PathBuf> {
        let mut current = folder.to_owned();
        let steps = |path: &Path| -> Vec<PathBuf> {
            path.components()
                .rev()
                .map(|part| PathBuf::from(part.as_os_str()))
                .collect()
        };
        let (mut parts, mut links) = (steps(target), 0);
        while let Some(part) = parts.pop() {
            match part.components().next() {
                None | Some(Component::CurDir) => {}
                Some(Component::ParentDir) => {
                    current.pop();
                }
                Some(Component::RootDir | Component::Prefix(_)) => current = "/".into(),
                Some(Component::Normal(name)) => {
                    current.push(name);
                    // An error: not a link, or nothing there.
                    if let Ok(link) = fs::read_link(self.staged(&current)) {
                        links += 1;
                        if links > 40 {
                            return None; // More than macOS itself follows.
                        }
                        current.pop();
                        parts.extend(steps(&link));
                    }
                }
            }
        }
        Some(current)
    }
}

#[cfg(target_os = "macos")]
fn case_sensitive(folder: &Path) -> bool {
    let Ok(folder) = std::ffi::CString::new(folder.as_os_str().as_bytes()) else {
        return true;
    };
    // SAFETY: `folder` ends in NUL. An error, -1, counts as sensitive.
    unsafe { libc::pathconf(folder.as_ptr(), libc::_PC_CASE_SENSITIVE) != 0 }
}

#[cfg(not(target_os = "macos"))]
fn case_sensitive(_: &Path) -> bool {
    true
}

/// `folder.join(inner)`, without the slash that an empty `inner` would add.
pub fn join(folder: &Path, inner: &Path) -> PathBuf {
    if inner.as_os_str().is_empty() {
        folder.to_owned()
    } else {
        folder.join(inner)
    }
}

/// `path` relative to `folder`, or None outside it, however the volume lets either be spelled, as in other case.
pub fn within(path: &Path, folder: &Path) -> Option<PathBuf> {
    if let Ok(inner) = path.strip_prefix(folder) {
        return Some(inner.to_owned());
    }
    let same = |a: &fs::Metadata, b: &fs::Metadata| (a.dev(), a.ino()) == (b.dev(), b.ino());
    let wanted = fs::metadata(folder).ok()?;
    let parent = path
        .ancestors()
        .find(|parent| fs::metadata(parent).is_ok_and(|found| same(&found, &wanted)))?;
    path.strip_prefix(parent).ok().map(Path::to_owned)
}

/// Where the link `inner` of a clone leads, or None if it loops, and that path relative to the donor, or None when it
/// leads elsewhere.
fn into_donor(
    setup: &Setup,
    name: &str,
    copy: &Path,
    inner: &Path,
    plan: &Plan,
) -> io::Result<(Option<PathBuf>, Option<PathBuf>)> {
    let place = setup.checkout.join(name).join(inner);
    let folder = place.parent().unwrap_or(&place);
    let actual = plan.follow(folder, &fs::read_link(copy.join(inner))?);
    let outside = actual
        .as_deref()
        .filter(|actual| !actual.starts_with(setup.checkout));
    let inside = outside.and_then(|actual| within(actual, setup.donor));
    Ok((actual, inside))
}

/// Cut the ways back into the donor out of `copy`, a clone that will become `name` in the worktree: a link that leads
/// into the donor, however it is spelled, moves to the same path in the worktree; .env files become links, as everywhere
/// else, instead of further copies of the secrets; and virtualenvs run from the worktree. Folders become writable for
/// their owner, as `git worktree remove` stops at others. Returns the links that are not env files.
fn detach(setup: &Setup, name: &str, copy: &Path, plan: &Plan) -> io::Result<Vec<PathBuf>> {
    let (mut folders, mut links, mut venvs) = (vec![copy.to_owned()], Vec::new(), BTreeSet::new());
    if leaf(name) == ".venv" {
        venvs.insert(PathBuf::new());
    }
    while let Some(folder) = folders.pop() {
        let mode = fs::symlink_metadata(&folder)?.permissions().mode() & 0o7777;
        if mode & 0o700 != 0o700 {
            disk::set_mode(&folder, mode | 0o700)?;
        }
        let below = folder
            .strip_prefix(copy)
            .map_err(io::Error::other)?
            .to_owned();
        // Listed first, because the loop replaces entries.
        for entry in fs::read_dir(&folder)?.collect::<io::Result<Vec<_>>>()? {
            let kind = entry.file_type()?;
            if kind.is_dir() {
                folders.push(entry.path());
                continue;
            }
            let file = entry.file_name();
            if file == "pyvenv.cfg" {
                venvs.insert(below.clone());
            }
            let secret = file.to_str().is_some_and(secret);
            if !kind.is_symlink() && !secret {
                continue;
            }
            let inner = below.join(&file);
            let original = setup.donor.join(name).join(&inner);
            if secret && !original.is_dir() {
                disk::relink(&entry.path(), &original)?;
                continue;
            }
            if let (Some(actual), Some(inside)) = into_donor(setup, name, copy, &inner, plan)? {
                let target = if env_file(&actual) {
                    actual
                } else {
                    join(setup.checkout, &inside)
                };
                disk::relink(&entry.path(), &target)?;
            }
            links.push(inner);
        }
    }
    for venv in &venvs {
        venv::relocate(setup, name, copy, venv, plan)?;
    }
    Ok(links)
}

/// Clone the folders among `names` into `staging` and cut their ways back into the donor: name -> copy. All are cloned
/// first, as a link in one can lead through another. A folder is not in the result when it cannot be cloned, or when it
/// still leads into the donor, through a folder that will be linked.
pub fn stage(
    setup: &Setup,
    names: &[String],
    staging: &Path,
) -> io::Result<BTreeMap<String, PathBuf>> {
    let (mut copies, mut links) = (BTreeMap::new(), HashMap::new());
    let mut plan = Plan::new(setup.checkout);
    for name in names {
        match copy(setup, name, staging) {
            Ok(copy) => {
                plan.insert(&setup.checkout.join(name), copy.clone());
                copies.insert(name.clone(), copy);
            }
            Err(_) => fall_back(setup, name, staging, &mut copies, &mut plan)?,
        }
    }
    for (name, copy) in copies.clone() {
        match detach(setup, &name, &copy, &plan) {
            Ok(found) => {
                links.insert(name, found);
            }
            Err(_) => fall_back(setup, &name, staging, &mut copies, &mut plan)?,
        }
    }
    // Each folder that falls back can open a way into the donor for the others.
    while let Some(name) = unsafe_copy(setup, &copies, &links, &plan)? {
        fall_back(setup, &name, staging, &mut copies, &mut plan)?;
    }
    Ok(copies)
}

fn copy(setup: &Setup, name: &str, staging: &Path) -> io::Result<PathBuf> {
    let source = setup.donor.join(name);
    if !fs::symlink_metadata(&source)?.is_dir() {
        return Err(io::ErrorKind::NotADirectory.into());
    }
    let copy = disk::make_temporary(staging, "")?.join(leaf(name));
    disk::clone(&source, &copy)?;
    Ok(copy)
}

fn fall_back(
    setup: &Setup,
    name: &str,
    staging: &Path,
    copies: &mut BTreeMap<String, PathBuf>,
    plan: &mut Plan,
) -> io::Result<()> {
    let place = setup.checkout.join(name);
    copies.remove(name);
    plan.remove(&place);
    if LINKED_DIRECTORIES.contains(&leaf(name)) {
        let link = disk::make_temporary(staging, "")?.join("link");
        disk::link(&setup.donor.join(name), &link)?;
        plan.insert(&place, link);
    }
    Ok(())
}

/// A copy with a link that still leads into the donor, to something other than an env file.
fn unsafe_copy(
    setup: &Setup,
    copies: &BTreeMap<String, PathBuf>,
    links: &HashMap<String, Vec<PathBuf>>,
    plan: &Plan,
) -> io::Result<Option<String>> {
    for (name, copy) in copies {
        for inner in &links[name] {
            let (actual, inside) = into_donor(setup, name, copy, inner, plan)?;
            if inside.is_some() && !actual.is_some_and(|actual| env_file(&actual)) {
                return Ok(Some(name.clone()));
            }
        }
    }
    Ok(None)
}
