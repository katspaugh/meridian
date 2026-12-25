//! A virtualenv names its own folder by absolute path, so a clone of one must be told where it is.

use std::collections::{BTreeMap, HashMap};
use std::ffi::OsStr;
use std::fs;
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

use crate::clones::{Plan, Setup, join, within};
use crate::disk;

/// Point the virtualenv at `inner` in a clone at the worktree: its activate scripts, commands and editable installs name
/// the donor by absolute path, so running them would change the donor's virtualenv or import its source. Fails when one
/// of them is a link out of the clone to such a file, which is not Meridian's to change.
pub fn relocate(
    setup: &Setup,
    name: &str,
    copy: &Path,
    inner: &Path,
    plan: &Plan,
) -> io::Result<()> {
    let new = setup.checkout.as_os_str().as_bytes();
    if new.iter().any(|byte| b"\"'$`\\\n".contains(byte)) {
        return Err(refused(
            "Cannot quote this path in a script",
            setup.checkout,
        ));
    }
    let mut texts = BTreeMap::new();
    for path in named_files(&join(&setup.checkout.join(name), inner), plan)? {
        // A command can be a link to its script.
        let Some(path) = located(&path, plan).filter(|path| path.is_file()) else {
            continue;
        };
        let data = fs::read(&path)?;
        if !data[..data.len().min(4096)].contains(&0) {
            texts.insert(path, data);
        }
    }
    let roots = roots(setup, texts.values());
    for (path, data) in &texts {
        if !(0..data.len()).any(|at| roots.at(data, at).is_some()) {
            continue;
        }
        if !path.starts_with(copy) {
            return Err(refused(
                "The virtualenv runs a file outside it that uses the original",
                path,
            ));
        }
        let mut data = data.clone();
        if path
            .file_name()
            .is_some_and(|name| name.as_bytes().starts_with(b"activate"))
        {
            data = quote(&data, &roots);
        }
        disk::rewrite(path, &replace(&start_with_sh(data, &roots), &roots))?;
    }
    Ok(())
}

fn refused(why: &str, path: &Path) -> io::Error {
    io::Error::other(format!("{why}: {}", path.display()))
}

/// Where a path of the finished clone is now, through any links.
fn located(path: &Path, plan: &Plan) -> Option<PathBuf> {
    Some(plan.staged(&plan.follow(Path::new("/"), path)?))
}

/// The files of a virtualenv that can name its folder.
fn named_files(venv: &Path, plan: &Plan) -> io::Result<Vec<PathBuf>> {
    let children = |folder: PathBuf| -> io::Result<Vec<PathBuf>> {
        let Some(here) = located(&folder, plan).filter(|here| here.is_dir()) else {
            return Ok(Vec::new());
        };
        fs::read_dir(here)?
            .map(|entry| Ok(folder.join(entry?.file_name())))
            .collect()
    };
    let starts = |path: &Path, prefix: &str| {
        path.file_name()
            .is_some_and(|name| name.as_bytes().starts_with(prefix.as_bytes()))
    };
    let mut files = children(venv.join("bin"))?;
    for python in children(venv.join("lib"))? {
        if starts(&python, "python") {
            files.extend(
                children(python.join("site-packages"))?
                    .into_iter()
                    .filter(|path| match path.extension().and_then(OsStr::to_str) {
                        Some("pth" | "egg-link") => true,
                        Some("py") => starts(path, "__editable__"),
                        _ => false,
                    }),
            );
        }
    }
    Ok(files)
}

/// The spellings of the donor, or of folders in it, that the files use -> the same folder in the worktree. The longest
/// comes first.
struct Roots(Vec<(Vec<u8>, Vec<u8>)>);

impl Roots {
    /// The spelling at this place, if it is one whole path or the start of one, and what replaces it.
    fn at(&self, data: &[u8], at: usize) -> Option<(usize, &[u8])> {
        let rest = data.get(at..)?;
        let found = self.0.iter().find(|(old, _)| {
            rest.starts_with(old)
                && rest
                    .get(old.len())
                    .is_none_or(|next| space(*next) || b"/\"':;,)".contains(next))
        })?;
        Some((found.0.len(), &found.1))
    }
}

/// A file may name the donor through any link to it or into it, such as /tmp for /private/tmp.
fn roots<'a>(setup: &Setup, texts: impl Iterator<Item = &'a Vec<u8>>) -> Roots {
    let bytes = |path: &Path| path.as_os_str().as_bytes().to_vec();
    let mut roots = HashMap::from([(bytes(setup.donor), bytes(setup.checkout))]);
    let mut known: HashMap<PathBuf, Option<PathBuf>> = HashMap::new();
    for spelled in texts.flat_map(|data| paths(data)) {
        // Without the slashes or dots around it, which stay in the file: a script may append a name to them.
        let spelled: PathBuf = Path::new(OsStr::from_bytes(spelled)).components().collect();
        let folders: Vec<_> = spelled.ancestors().collect();
        for folder in folders.into_iter().rev() {
            let inside = known.entry(folder.to_owned()).or_insert_with(|| {
                let actual = folder
                    .canonicalize()
                    .ok()
                    .filter(|actual| actual.is_dir())?;
                within(&actual, setup.donor)
            });
            if let Some(inside) = inside {
                roots
                    .entry(bytes(folder))
                    .or_insert_with(|| bytes(&join(setup.checkout, inside)));
                break;
            }
        }
    }
    let mut roots: Vec<_> = roots.into_iter().collect();
    roots.sort_by_key(|(old, _)| std::cmp::Reverse(old.len()));
    Roots(roots)
}

/// The absolute paths in a script: a quoted one ends at a quote, one that starts a line at its end, any other at white
/// space or punctuation.
fn paths(data: &[u8]) -> Vec<&[u8]> {
    let (mut found, mut at) = (Vec::new(), 0);
    while let Some(next) = data[at..].iter().position(|byte| *byte == b'/') {
        let start = at + next;
        let before = start.checked_sub(1).map(|before| data[before]);
        let ends = |byte: &u8| match before {
            Some(b'"' | b'\'') => b"\"'\n\0".contains(byte),
            None | Some(b'\n') => b"\n\0".contains(byte),
            _ => space(*byte) || b"\"':;,)\0".contains(byte),
        };
        let rest = &data[start + 1..];
        at = start + 1 + rest.iter().position(ends).unwrap_or(rest.len());
        if at > start + 1 {
            found.push(&data[start..at]);
        }
    }
    found
}

/// Newer Pythons quote the path in an activate script only when it needs it.
fn quote(data: &[u8], roots: &Roots) -> Vec<u8> {
    let (mut quoted, mut at) = (Vec::with_capacity(data.len()), 0);
    while at < data.len() {
        let bare = at > 0 && b"= ".contains(&data[at - 1]);
        if let Some((length, _)) = roots.at(data, at).filter(|_| bare) {
            let rest = &data[at + length..];
            let end = rest
                .iter()
                .position(|byte| space(*byte) || b"\"')".contains(byte))
                .unwrap_or(rest.len());
            quoted.push(b'"');
            quoted.extend(&data[at..at + length + end]);
            quoted.push(b'"');
            at += length + end;
        } else {
            quoted.push(data[at]);
            at += 1;
        }
    }
    quoted
}

/// A shebang cannot hold the space in Meridian's data folder, so let sh start Python, as pip itself does.
fn start_with_sh(data: Vec<u8>, roots: &Roots) -> Vec<u8> {
    let Some((length, _)) = roots.at(&data, 2).filter(|_| data.starts_with(b"#!")) else {
        return data;
    };
    let (root, rest) = data[2..].split_at(length);
    let Some(end) = rest.iter().position(|byte| *byte == b'\n') else {
        return data;
    };
    let (line, script) = (&rest[..end], &rest[end + 1..]);
    let (python, options) = line.split_at(line.iter().position(|byte| space(*byte)).unwrap_or(end));
    [
        b"#!/bin/sh\n'''exec' \"",
        root,
        python,
        b"\"",
        options,
        b" \"$0\" \"$@\"\n' '''\n",
        script,
    ]
    .concat()
}

fn replace(data: &[u8], roots: &Roots) -> Vec<u8> {
    let (mut replaced, mut at) = (Vec::with_capacity(data.len()), 0);
    while at < data.len() {
        if let Some((length, new)) = roots.at(data, at) {
            replaced.extend(new);
            at += length;
        } else {
            replaced.push(data[at]);
            at += 1;
        }
    }
    replaced
}

/// White space as Python's regular expressions know it in bytes.
fn space(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t'..=b'\r')
}
