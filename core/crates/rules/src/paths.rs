//! Paths as Python's `os.path` and `pathlib` spell them. They need not exist.

use std::env;
use std::ffi::{CStr, CString};
use std::fs;
use std::path::Path;

/// Too many links to follow, as in a loop.
const MOST_LINKS: usize = 40;

pub fn join(folder: &str, name: &str) -> String {
    match folder {
        _ if name.starts_with('/') => name.to_owned(),
        _ if folder.is_empty() || folder.ends_with('/') => format!("{folder}{name}"),
        _ => format!("{folder}/{name}"),
    }
}

/// The folder and the name in it.
pub fn split(path: &str) -> (&str, &str) {
    let (folder, name) = path.split_at(path.rfind('/').map_or(0, |at| at + 1));
    let bare = folder.trim_end_matches('/');
    (if bare.is_empty() { folder } else { bare }, name)
}

/// `~` and `~user` as the account's folder.
pub fn expand_user(path: &str) -> String {
    let Some(rest) = path.strip_prefix('~') else {
        return path.to_owned();
    };
    let (user, rest) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
    let set = env::var("HOME").ok().filter(|_| user.is_empty());
    let Some(home) = set.or_else(|| account(user)) else {
        return path.to_owned();
    };
    let found = home.trim_end_matches('/').to_owned() + rest;
    if found.is_empty() { "/".into() } else { found }
}

/// An account's folder; of the account this runs in without a name.
fn account(user: &str) -> Option<String> {
    let name = CString::new(user).ok()?;
    // SAFETY: nothing else in this process reads the account database, and the answer is copied at once.
    unsafe {
        let entry = match user.is_empty() {
            true => libc::getpwuid(libc::getuid()),
            false => libc::getpwnam(name.as_ptr()),
        };
        let folder = entry.as_ref()?.pw_dir;
        Some(CStr::from_ptr(folder).to_str().ok()?.to_owned())
    }
}

/// Without `.`, `..` and doubled slashes, and without a look at the disk.
pub fn normal(path: &str) -> String {
    // Two slashes at the start, but not three, mean something else than one.
    let root = match path.len() - path.trim_start_matches('/').len() {
        0 => "",
        2 => "//",
        _ => "/",
    };
    let mut parts: Vec<&str> = Vec::new();
    for part in path.split('/') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|last| *last != "..") => {
                parts.pop();
            }
            ".." if parts.is_empty() && !root.is_empty() => {}
            _ => parts.push(part),
        }
    }
    let path = root.to_owned() + &parts.join("/");
    if path.is_empty() { ".".into() } else { path }
}

/// With every link resolved, as far as the path exists.
pub fn real(path: &str) -> String {
    let mut links = 0;
    let found = resolve(String::new(), path, &mut links);
    let folder = match found.starts_with('/') {
        true => String::new(),
        false => env::current_dir()
            .map(|folder| folder.to_string_lossy().into_owned())
            .unwrap_or_default(),
    };
    normal(&join(&folder, &found))
}

fn resolve(mut path: String, rest: &str, links: &mut usize) -> String {
    if rest.starts_with('/') {
        path = "/".into();
    }
    for name in rest.split('/') {
        match name {
            "" | "." => continue,
            ".." => {
                let (folder, last) = split(&path);
                path = match last {
                    "" if path.is_empty() => "..".into(),
                    ".." => join(&path, ".."),
                    _ => folder.to_owned(),
                };
                continue;
            }
            _ => {}
        }
        let next = join(&path, name);
        path = match fs::read_link(&next) {
            Ok(link) if *links < MOST_LINKS => {
                *links += 1;
                resolve(path, &link.to_string_lossy(), links)
            }
            _ => next,
        };
    }
    path
}

/// The checkout that holds a folder, or the folder itself outside Git.
pub fn repository(folder: &str) -> String {
    let root = match folder.len() - folder.trim_start_matches('/').len() {
        0 => "",
        2 => "//",
        _ => "/",
    };
    let parts: Vec<&str> = folder
        .split('/')
        .filter(|part| !matches!(*part, "" | "."))
        .collect();
    let up = |count: usize| match root.to_owned() + &parts[..count].join("/") {
        path if path.is_empty() => ".".to_owned(),
        path => path,
    };
    (0..=parts.len())
        .rev()
        .map(up)
        .find(|path| Path::new(path).join(".git").exists())
        .unwrap_or_else(|| up(parts.len()))
}
