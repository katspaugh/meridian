//! Replacing a running host with another binary, keeping the program, the screen and the views.
//!
//! The host executes the new binary in its own process, so the program keeps its parent, the pid stays, and the
//! socket, the terminal and every view stay open: they are kept across `exec`. What only lives in memory is written
//! to `SOCKET.state`, a private file the new binary reads and removes. The screen goes as libghostty's snapshot and,
//! for a binary that cannot read it (another library version, or a damaged file), also as a redraw.
use crate::{
    Result, packet, pty,
    screen::Screen,
    server::{self, Queue, Server, State, View},
};
use std::{
    ffi::{CString, OsStr},
    fs,
    io::{self, Read, Write},
    os::fd::{AsRawFd, FromRawFd},
    os::unix::ffi::OsStrExt,
    os::unix::fs::OpenOptionsExt,
    os::unix::net::{UnixListener, UnixStream},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

const MAGIC: &[u8] = b"meridian-host state 1\n";

/// Whether `binary` is a meridian-host of this protocol: it must start and say so.
fn check(binary: &Path) -> Result<()> {
    let mut child = Command::new(binary)
        .arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("{}: {e}", binary.display()))?;
    let end = Instant::now() + Duration::from_secs(10);
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if Instant::now() > end {
            let _ = child.kill();
            return Err(format!("{}: --version did not finish", binary.display()).into());
        }
        std::thread::sleep(Duration::from_millis(5));
    };
    let mut said = String::new();
    child.stdout.take().map(|mut o| o.read_to_string(&mut said));
    let expected = format!("protocol {}", packet::PROTOCOL);
    if !status.success()
        || !said.starts_with("meridian-host ")
        || !said
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .ends_with(&expected)
    {
        return Err(format!(
            "{} is not a meridian-host of protocol {}: {}",
            binary.display(),
            packet::PROTOCOL,
            said.trim()
        )
        .into());
    }
    Ok(())
}

fn read_line(io: &mut UnixStream, within: Duration) -> Result<String> {
    io.set_read_timeout(Some(Duration::from_millis(50)))?;
    let (end, mut line) = (Instant::now() + within, Vec::new());
    let mut byte = [0u8; 1];
    while !line.ends_with(b"\n") {
        if Instant::now() > end {
            return Err("no answer".into());
        }
        match io.read(&mut byte) {
            Ok(0) => return Err("the host closed the connection".into()),
            Ok(_) => line.push(byte[0]),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::WouldBlock
                        | io::ErrorKind::TimedOut
                        | io::ErrorKind::Interrupted
                ) => {}
            Err(e) => return Err(e.into()),
        }
    }
    Ok(String::from_utf8_lossy(&line).into_owned())
}

/// `--replace SOCKET [BINARY]`: ask the host on SOCKET to become BINARY (this binary when not given). Succeeds when
/// the new binary answers a hello on the same connection.
pub fn request(socket: &Path, binary: Option<&Path>) -> Result<()> {
    let binary = match binary {
        Some(b) => fs::canonicalize(b).map_err(|e| format!("{}: {e}", b.display()))?,
        None => std::env::current_exe()?,
    };
    check(&binary)?;
    let mut io = UnixStream::connect(socket).map_err(|e| format!("{}: {e}", socket.display()))?;
    io.write_all(&packet::simple(packet::HELLO))?;
    let hello = read_line(&mut io, Duration::from_secs(2))
        .map_err(|e| format!("{}: not a meridian-host ({e})", socket.display()))?;
    if hello.as_bytes() != packet::HELLO_ANSWER {
        return Err(format!(
            "{}: not a meridian-host: {}",
            socket.display(),
            hello.trim()
        )
        .into());
    }
    let mut ask = Vec::new();
    for chunk in binary.as_os_str().as_bytes().chunks(8) {
        let mut p = packet::simple(packet::REPLACE_PATH);
        p[1] = chunk.len() as u8;
        p[2..2 + chunk.len()].copy_from_slice(chunk);
        ask.extend_from_slice(&p);
    }
    ask.extend_from_slice(&packet::simple(packet::REPLACE_NOW));
    // Answered by the new binary, or by the old one after a failure, which says so first.
    ask.extend_from_slice(&packet::simple(packet::HELLO));
    io.write_all(&ask)?;
    let answer = read_line(&mut io, Duration::from_secs(20))?;
    if answer.as_bytes() == packet::HELLO_ANSWER {
        Ok(())
    } else {
        Err(answer
            .trim()
            .trim_start_matches("meridian-host: ")
            .to_owned()
            .into())
    }
}

fn state_path(server: &Server) -> PathBuf {
    let mut p = server.path.clone().into_os_string();
    p.push(".state");
    PathBuf::from(p)
}

struct Writer(Vec<u8>);

impl Writer {
    fn u64(&mut self, v: u64) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn i32(&mut self, v: i32) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn bytes(&mut self, b: &[u8]) {
        self.u64(b.len() as u64);
        self.0.extend_from_slice(b);
    }
}

struct Reader<'a>(&'a [u8]);

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        if self.0.len() < n {
            return Err("the saved state ends early".into());
        }
        let (a, b) = self.0.split_at(n);
        self.0 = b;
        Ok(a)
    }
    fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into()?))
    }
    fn i32(&mut self) -> Result<i32> {
        Ok(i32::from_le_bytes(self.take(4)?.try_into()?))
    }
    fn bytes(&mut self) -> Result<&'a [u8]> {
        let n = self.u64()? as usize;
        self.take(n)
    }
}

/// FNV-1a: the new binary checks the snapshot with it before it trusts it.
fn checksum(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0xcbf29ce484222325, |h, &b| {
        (h ^ b as u64).wrapping_mul(0x100000001b3)
    })
}

fn state_of(server: &Server) -> Result<Vec<u8>> {
    let mut w = Writer(MAGIC.to_vec());
    w.bytes(std::env::current_exe()?.as_os_str().as_bytes());
    w.i32(server.pid);
    w.i32(server.master.as_raw_fd());
    w.i32(server.listener.as_raw_fd());
    w.bytes(server.path.as_os_str().as_bytes());
    w.u64(server.inode.0);
    w.u64(server.inode.1);
    w.u64(server.screen.cols() as u64);
    w.u64(server.screen.rows() as u64);
    // Input that waited in views for the program goes first in the new host's queue.
    let mut to_program = server.to_program.bytes().to_vec();
    for v in &server.views {
        to_program.extend_from_slice(v.waiting.bytes());
    }
    w.bytes(&to_program);
    w.u64(server.views.len() as u64);
    for v in &server.views {
        w.i32(v.io.as_raw_fd());
        w.u64(match v.state {
            State::Idle => 0,
            State::Waiting => 1,
            State::Attached => 2,
            State::Behind => 3,
        });
        w.bytes(&v.input);
        w.bytes(v.output.bytes());
        w.bytes(&v.replace_path);
    }
    w.bytes(&server.screen.redraw()?);
    // Last, so the rest can be read whatever happened to it.
    let snapshot = server.screen.save()?;
    w.u64(checksum(&snapshot));
    w.bytes(&snapshot);
    Ok(w.0)
}

fn fds(server: &Server) -> Vec<i32> {
    let mut all = vec![server.master.as_raw_fd(), server.listener.as_raw_fd()];
    all.extend(server.views.iter().map(|v| v.io.as_raw_fd()));
    all
}

fn block_signals(block: bool) {
    unsafe {
        let mut set: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut set);
        for s in [libc::SIGTERM, libc::SIGINT, libc::SIGCHLD] {
            libc::sigaddset(&mut set, s);
        }
        libc::sigprocmask(
            if block {
                libc::SIG_BLOCK
            } else {
                libc::SIG_UNBLOCK
            },
            &set,
            std::ptr::null_mut(),
        );
    }
}

/// Execute the requested binary in this process. Returns only when that failed; the requester is told why.
pub fn hand_over(server: &mut Server) {
    let Some((asker, binary)) = server.replace_request.take() else {
        return;
    };
    let state = state_path(server);
    let failed = match exec(server, &binary, &state) {
        Ok(()) => return,
        Err(e) => e,
    };
    let _ = fs::remove_file(&state);
    if let Some(v) = server.views.get_mut(asker) {
        v.output
            .push(format!("meridian-host: replace failed: {failed}\n").as_bytes());
    }
}

fn exec(server: &Server, binary: &Path, state: &Path) -> Result<()> {
    let bytes = state_of(server)?;
    let _ = fs::remove_file(state);
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(state)?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    drop(file);
    let program = CString::new(binary.as_os_str().as_bytes())?;
    let args = [
        program.clone(),
        CString::new("--resume")?,
        CString::new(state.as_os_str().as_bytes())?,
    ];
    let mut argv: Vec<*const libc::c_char> = args.iter().map(|a| a.as_ptr()).collect();
    argv.push(std::ptr::null());
    // A signal between here and the new binary's handlers waits instead of ending the host.
    block_signals(true);
    for fd in fds(server) {
        pty::set_cloexec(fd, false);
    }
    unsafe { libc::execv(program.as_ptr(), argv.as_ptr()) };
    let error = io::Error::last_os_error();
    for fd in fds(server) {
        pty::set_cloexec(fd, true);
    }
    block_signals(false);
    Err(format!("{}: {error}", binary.display()).into())
}

/// `--resume STATE`: take over a host that executed this binary.
pub fn resume(state: &Path) -> Result<()> {
    let bytes = fs::read(state)?;
    let result = take_over(&bytes, state);
    // Only reached when the state could not be used: give it back to the binary that wrote it.
    let error = result.err().unwrap_or_else(|| "the host ended".into());
    if let Ok(previous) = previous_binary(&bytes)
        && previous != std::env::current_exe()?
    {
        let program = CString::new(previous.as_os_str().as_bytes())?;
        let args = [
            program.clone(),
            CString::new("--resume")?,
            CString::new(state.as_os_str().as_bytes())?,
        ];
        let mut argv: Vec<*const libc::c_char> = args.iter().map(|a| a.as_ptr()).collect();
        argv.push(std::ptr::null());
        unsafe { libc::execv(program.as_ptr(), argv.as_ptr()) };
    }
    Err(error)
}

fn previous_binary(bytes: &[u8]) -> Result<PathBuf> {
    let mut r = Reader(bytes);
    if r.take(MAGIC.len())? != MAGIC {
        return Err("not a meridian-host state".into());
    }
    Ok(PathBuf::from(OsStr::from_bytes(r.bytes()?)))
}

fn take_over(bytes: &[u8], state: &Path) -> Result<()> {
    let mut r = Reader(bytes);
    if r.take(MAGIC.len())? != MAGIC {
        return Err("not a meridian-host state".into());
    }
    r.bytes()?;
    let (pid, master, listener) = (r.i32()?, r.i32()?, r.i32()?);
    let path = PathBuf::from(OsStr::from_bytes(r.bytes()?));
    let inode = (r.u64()?, r.u64()?);
    let (cols, rows) = (r.u64()? as u16, r.u64()? as u16);
    let to_program = r.bytes()?.to_vec();
    let mut views = Vec::new();
    for _ in 0..r.u64()? {
        let fd = r.i32()?;
        let state = match r.u64()? {
            0 => State::Idle,
            1 => State::Waiting,
            2 => State::Attached,
            _ => State::Behind,
        };
        views.push((
            fd,
            state,
            r.bytes()?.to_vec(),
            r.bytes()?.to_vec(),
            r.bytes()?.to_vec(),
        ));
    }
    let redraw = r.bytes()?;
    let screen = match (r.u64(), r.bytes()) {
        (Ok(sum), Ok(snapshot)) if checksum(snapshot) == sum => Screen::load(snapshot).ok(),
        _ => None,
    };
    let screen = match screen {
        Some(s) => s,
        None => {
            let mut s = Screen::new(cols, rows)?;
            s.write(redraw);
            s.take_answers();
            s
        }
    };
    // Everything is read: from here this binary owns the host.
    let signals = server::catch_signals()?;
    block_signals(false);
    let _ = fs::remove_file(state);
    for fd in [master, listener]
        .into_iter()
        .chain(views.iter().map(|v| v.0))
    {
        pty::set_cloexec(fd, true);
    }
    let (master, listener) = unsafe {
        (
            std::os::fd::OwnedFd::from_raw_fd(master),
            UnixListener::from_raw_fd(listener),
        )
    };
    let mut server = Server::with_inode(screen, master, pid, listener, path, inode);
    server.to_program.push(&to_program);
    for (fd, state, input, output, replace_path) in views {
        let io = unsafe { UnixStream::from_raw_fd(fd) };
        let _ = io.set_nonblocking(true);
        let mut v = View::new(io, state);
        v.input = input;
        v.output = Queue::default();
        v.output.push(&output);
        v.replace_path = replace_path;
        server.views.push(v);
    }
    server::serve(&mut server, &signals);
    std::process::exit(0)
}
