//! The program's terminal.
use crate::packet::Size;
use std::{
    ffi::OsString,
    io,
    os::fd::{FromRawFd, OwnedFd, RawFd},
    os::unix::process::CommandExt,
    process::{Command, Stdio},
};

pub fn winsize(s: Size) -> libc::winsize {
    libc::winsize {
        ws_row: s.rows,
        ws_col: s.cols,
        ws_xpixel: s.xpixel,
        ws_ypixel: s.ypixel,
    }
}

pub fn set_cloexec(fd: RawFd, on: bool) {
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFD);
        libc::fcntl(
            fd,
            libc::F_SETFD,
            if on {
                flags | libc::FD_CLOEXEC
            } else {
                flags & !libc::FD_CLOEXEC
            },
        );
    }
}

pub fn set_nonblocking(fd: RawFd) {
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFL);
        libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
    }
}

/// Start the command on a new terminal, as the leader of its own session. Returns the master side and the pid.
/// A command that cannot start is an error here, with the reason.
pub fn spawn(command: &[OsString], size: Size) -> io::Result<(OwnedFd, i32)> {
    let (mut master, mut slave) = (0, 0);
    let mut ws = winsize(size);
    if unsafe {
        libc::openpty(
            &mut master,
            &mut slave,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut ws,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    let (master, slave) = unsafe { (OwnedFd::from_raw_fd(master), OwnedFd::from_raw_fd(slave)) };
    set_cloexec(std::os::fd::AsRawFd::as_raw_fd(&master), true);
    set_cloexec(std::os::fd::AsRawFd::as_raw_fd(&slave), true);
    let mut c = Command::new(&command[0]);
    c.args(&command[1..])
        .stdin(Stdio::from(slave.try_clone()?))
        .stdout(Stdio::from(slave.try_clone()?))
        .stderr(Stdio::from(slave));
    unsafe {
        c.pre_exec(|| {
            // The host ignores some signals; the program must not inherit that.
            for s in [
                libc::SIGHUP,
                libc::SIGINT,
                libc::SIGQUIT,
                libc::SIGTERM,
                libc::SIGCHLD,
                libc::SIGPIPE,
                libc::SIGTTIN,
                libc::SIGTTOU,
                libc::SIGTSTP,
                libc::SIGWINCH,
                libc::SIGXFSZ,
            ] {
                libc::signal(s, libc::SIG_DFL);
            }
            if libc::setsid() < 0 || libc::ioctl(0, libc::TIOCSCTTY as _, 0) < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let child = c
        .spawn()
        .map_err(|e| io::Error::new(e.kind(), format!("{}: {e}", command[0].to_string_lossy())))?;
    Ok((master, child.id() as i32))
}
