//! Every change to files that preparing a worktree makes. Each one goes through here, so the tests can stop the program
//! before any of them, make it fail or change something just before it.

use std::ffi::{CString, OsStr};
use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{MetadataExt, PermissionsExt, symlink};
use std::path::{Component, Path, PathBuf};

#[cfg(test)]
use crate::tests::step;

/// Called with an operation and its path before it happens.
#[cfg(not(test))]
fn step(_: &str, _: &Path) -> io::Result<()> {
    Ok(())
}

/// What identifies a folder on disk, also after a rename.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Identity {
    pub device: i64,
    pub inode: u64,
}

pub fn identity(folder: &Path) -> io::Result<Identity> {
    step("identity", folder)?;
    let status = fs::symlink_metadata(folder)?;
    Ok(Identity {
        device: status.dev() as i64,
        inode: status.ino(),
    })
}

/// Whether anything is there, a broken link too.
pub fn exists(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok()
}

/// A new private folder.
pub fn make_temporary(parent: &Path, prefix: &str) -> io::Result<PathBuf> {
    step("make_temporary", parent)?;
    let mut name = c_path(&parent.join(format!("{prefix}XXXXXX")))?.into_bytes_with_nul();
    // SAFETY: `name` is a writable string that ends in NUL.
    if unsafe { libc::mkdtemp(name.as_mut_ptr().cast()) }.is_null() {
        return Err(io::Error::last_os_error());
    }
    name.pop();
    Ok(std::ffi::OsString::from_vec(name).into())
}

/// Clone a folder copy-on-write with clonefile(2), or fail. `cp -c` instead copies every byte where the volume cannot
/// clone.
pub fn clone(source: &Path, destination: &Path) -> io::Result<()> {
    step("clone", source)?;
    #[cfg(target_os = "macos")]
    {
        let (source, destination) = (c_path(source)?, c_path(destination)?);
        // SAFETY: both are strings that end in NUL.
        done(unsafe { libc::clonefile(source.as_ptr(), destination.as_ptr(), 0) })
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = destination;
        Err(io::ErrorKind::Unsupported.into())
    }
}

/// Rename a folder, never onto anything that is already there.
pub fn move_new(source: &Path, destination: &Path) -> io::Result<()> {
    step("move", destination)?;
    #[cfg(target_os = "macos")]
    {
        let (source, destination) = (c_path(source)?, c_path(destination)?);
        // SAFETY: both are strings that end in NUL.
        done(unsafe { libc::renamex_np(source.as_ptr(), destination.as_ptr(), libc::RENAME_EXCL) })
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = source;
        Err(io::ErrorKind::Unsupported.into())
    }
}

pub fn link(target: &Path, path: &Path) -> io::Result<()> {
    step("link", path)?;
    symlink(target, path)
}

pub fn relink(path: &Path, target: &Path) -> io::Result<()> {
    step("unlink", path)?;
    fs::remove_file(path)?;
    link(target, path)
}

/// Not for a link: this would change what it leads to.
pub fn set_mode(path: &Path, mode: u32) -> io::Result<()> {
    step("set_mode", path)?;
    fs::set_permissions(path, Permissions::from_mode(mode))
}

pub fn rewrite(path: &Path, data: &[u8]) -> io::Result<()> {
    step("rewrite", path)?;
    let mut file = OpenOptions::new().write(true).truncate(true).open(path)?;
    step("fill", path)?;
    file.write_all(data)
}

pub fn append(path: &Path, data: &[u8]) -> io::Result<()> {
    step("append", path)?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    OpenOptions::new()
        .append(true)
        .create(true)
        .open(path)?
        .write_all(data)
}

pub fn truncate(path: &Path, length: u64) -> io::Result<()> {
    step("truncate", path)?;
    OpenOptions::new().write(true).open(path)?.set_len(length)
}

/// `folder` relative to the worktree that holds it. Refuses any other, also one spelled with `..`, which would lead out
/// of the folders that `take` holds open.
pub fn inside<'a>(checkout: &Path, folder: &'a Path) -> io::Result<&'a Path> {
    let plain = |path: &&Path| {
        let mut parts = path.components().peekable();
        parts.peek().is_some() && parts.all(|part| matches!(part, Component::Normal(_)))
    };
    let inner = folder.strip_prefix(checkout).ok().filter(plain);
    inner.ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "not a folder of the worktree"))
}

/// Rename a folder of the worktree, failing if a link now leads to it: its parents are held open without following
/// links, so that replacing one meanwhile cannot lead this elsewhere.
pub fn take(checkout: &Path, folder: &Path, destination: &Path) -> io::Result<()> {
    step("take", folder)?;
    let inner = inside(checkout, folder)?;
    let name = c_text(inner.file_name().unwrap_or_default())?;
    let mut held = open_folder(libc::AT_FDCWD, checkout.as_os_str())?;
    for part in inner.parent().into_iter().flatten() {
        held = open_folder(held.as_raw_fd(), part)?;
    }
    let destination = c_path(destination)?;
    // SAFETY: an open folder and two strings that end in NUL.
    done(unsafe {
        libc::renameat(
            held.as_raw_fd(),
            name.as_ptr(),
            libc::AT_FDCWD,
            destination.as_ptr(),
        )
    })
}

fn open_folder(at: libc::c_int, name: &OsStr) -> io::Result<File> {
    let name = c_text(name)?;
    let flags = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    // SAFETY: `name` ends in NUL; the new descriptor is owned by the File alone.
    unsafe {
        let descriptor = libc::openat(at, name.as_ptr(), flags);
        done(descriptor.min(0))?;
        Ok(File::from_raw_fd(descriptor))
    }
}

/// Delete a folder with everything in it, even where folders inside are read-only or files are locked. Never follows
/// links.
pub fn remove(folder: &Path) -> io::Result<()> {
    unlock(folder)?;
    step("remove", folder)?;
    fs::remove_dir_all(folder)
}

fn unlock(folder: &Path) -> io::Result<()> {
    set_mode(folder, 0o700)?;
    for entry in fs::read_dir(folder)? {
        let path = entry?.path();
        let status = fs::symlink_metadata(&path)?;
        #[cfg(target_os = "macos")]
        if std::os::macos::fs::MetadataExt::st_flags(&status) & libc::UF_IMMUTABLE != 0 {
            step("unlock", &path)?;
            let path = c_path(&path)?;
            // SAFETY: `path` ends in NUL.
            done(unsafe { libc::lchflags(path.as_ptr(), 0) })?;
        }
        if status.is_dir() {
            unlock(&path)?;
        }
    }
    Ok(())
}

fn c_path(path: &Path) -> io::Result<CString> {
    c_text(path.as_os_str())
}

fn c_text(text: &OsStr) -> io::Result<CString> {
    Ok(CString::new(text.as_bytes())?)
}

fn done(status: libc::c_int) -> io::Result<()> {
    if status < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}
