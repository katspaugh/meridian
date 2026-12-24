//! The two clients, `-p` and `-a`. Both work with a dtach socket too.
use crate::{
    Result,
    packet::{self, Size},
};
use std::{
    io::{self, Read, Write},
    os::fd::AsRawFd,
    os::unix::net::UnixStream,
    path::Path,
    sync::atomic::{AtomicBool, Ordering},
};

fn connect(socket: &Path) -> Result<UnixStream> {
    UnixStream::connect(socket).map_err(|e| format!("{}: {e}", socket.display()).into())
}

/// Pass standard input on as typed input, as `dtach -p`.
pub fn push(socket: &Path) -> Result<()> {
    let mut io = connect(socket)?;
    let mut stdin = io::stdin().lock();
    let mut chunk = vec![0u8; 8192];
    loop {
        let n = match stdin.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e.into()),
        };
        io.write_all(&packet::input(&chunk[..n]))?;
    }
    Ok(())
}

static RESIZED: AtomicBool = AtomicBool::new(false);
extern "C" fn on_winch(_: libc::c_int) {
    RESIZED.store(true, Ordering::Relaxed);
}

fn window_size() -> Size {
    let mut ws: libc::winsize = unsafe { std::mem::zeroed() };
    unsafe { libc::ioctl(0, libc::TIOCGWINSZ, &mut ws) };
    Size {
        cols: ws.ws_col,
        rows: ws.ws_row,
        xpixel: ws.ws_xpixel,
        ypixel: ws.ws_ypixel,
    }
}

struct Raw(libc::termios);

impl Raw {
    fn new() -> Result<Raw> {
        let mut saved: libc::termios = unsafe { std::mem::zeroed() };
        if unsafe { libc::tcgetattr(0, &mut saved) } != 0 {
            return Err("Attaching to a session requires a terminal.".into());
        }
        let raw = Raw(saved);
        raw.enter();
        Ok(raw)
    }
    fn enter(&self) {
        let mut t = self.0;
        unsafe {
            libc::cfmakeraw(&mut t);
            t.c_cc[libc::VMIN] = 1;
            t.c_cc[libc::VTIME] = 0;
            libc::tcsetattr(0, libc::TCSADRAIN, &t);
        }
    }
    fn leave(&self) {
        unsafe { libc::tcsetattr(0, libc::TCSADRAIN, &self.0) };
    }
}

impl Drop for Raw {
    fn drop(&mut self) {
        self.leave();
    }
}

/// Attach this terminal, as `dtach -a`. The detach key (^\ unless -E) leaves the program running; the suspend key
/// (unless -z) suspends this client.
pub fn attach(socket: &Path, detach_key: Option<u8>, suspend: bool) -> Result<()> {
    let mut io = connect(socket)?;
    let raw = Raw::new()?;
    let suspend_key = suspend
        .then_some(raw.0.c_cc[libc::VSUSP])
        .filter(|&k| k != 0xff && k != 0);
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = on_winch as *const () as usize;
        libc::sigaction(libc::SIGWINCH, &action, std::ptr::null_mut());
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
    }
    let hello = |io: &mut UnixStream| -> io::Result<()> {
        io.write_all(&packet::simple(packet::ATTACH))?;
        io.write_all(&packet::size(
            packet::REDRAW,
            packet::REDRAW_WINCH,
            window_size(),
        ))
    };
    hello(&mut io)?;
    let mut out = io::stdout().lock();
    let mut buffer = vec![0u8; 65536];
    loop {
        if RESIZED.swap(false, Ordering::Relaxed) {
            io.write_all(&packet::size(packet::WINCH, 0, window_size()))?;
        }
        let mut polls = [
            libc::pollfd {
                fd: 0,
                events: libc::POLLIN,
                revents: 0,
            },
            libc::pollfd {
                fd: io.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            },
        ];
        if unsafe { libc::poll(polls.as_mut_ptr(), 2, -1) } < 0 {
            continue;
        }
        if polls[1].revents != 0 {
            let n = match io.read(&mut buffer) {
                Ok(n) => n,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => 0,
            };
            if n == 0 {
                drop(raw);
                println!("\r\n[EOF - meridian-host terminating]\r");
                return Ok(());
            }
            out.write_all(&buffer[..n])?;
            out.flush()?;
        }
        if polls[0].revents != 0 {
            let n = unsafe { libc::read(0, buffer.as_mut_ptr().cast(), buffer.len()) };
            if n <= 0 {
                continue;
            }
            let typed = &buffer[..n as usize];
            if let Some(at) = detach_key.and_then(|k| typed.iter().position(|&b| b == k)) {
                io.write_all(&packet::input(&typed[..at]))?;
                io.write_all(&packet::simple(packet::DETACH))?;
                drop(raw);
                println!("\r\n[detached]\r");
                return Ok(());
            }
            if let Some(at) = suspend_key.and_then(|k| typed.iter().position(|&b| b == k)) {
                io.write_all(&packet::input(&typed[..at]))?;
                io.write_all(&packet::simple(packet::DETACH))?;
                raw.leave();
                unsafe { libc::kill(0, libc::SIGTSTP) };
                // Continued.
                raw.enter();
                hello(&mut io)?;
                continue;
            }
            io.write_all(&packet::input(typed))?;
        }
    }
}
