//! The host: one thread and `poll` over the program's terminal, the socket, the views and signals.
use crate::{
    Result,
    packet::{self, Packet},
    pty,
    screen::Screen,
};
use std::{
    io::{self, Read, Write},
    os::fd::{AsRawFd, OwnedFd, RawFd},
    os::unix::fs::MetadataExt,
    os::unix::net::{UnixListener, UnixStream},
    path::PathBuf,
    sync::atomic::{AtomicI32, Ordering},
    time::{Duration, Instant},
};

/// Output waiting for one view beyond this is dropped; the view gets a redraw when it reads again.
pub const VIEW_BUFFER: usize = 8 << 20;
/// Input waiting for the program beyond this stops reading from views, so a paste waits in their sockets.
const INPUT_BUFFER: usize = 64 << 10;
/// Input from one view that waits for room in the program's input. Past this, that view is not read until the
/// program takes some; the other views are read, and every view's hello, attach, detach and sizes are handled.
const VIEW_BACKLOG: usize = 16 << 10;
/// Scrollback is compressed after this long without output.
const IDLE: Duration = Duration::from_secs(10);
/// At most this much of the program's output per turn, so views and input are served in between.
const READ_PER_TURN: usize = 1 << 20;
/// How long a view that does not read may delay the end of a terminal whose program has ended.
const LAST_FLUSH: Duration = Duration::from_secs(1);

/// A byte queue that is cheap to take from the front.
#[derive(Default)]
pub struct Queue {
    data: Vec<u8>,
    start: usize,
}

impl Queue {
    pub fn len(&self) -> usize {
        self.data.len() - self.start
    }
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
    pub fn bytes(&self) -> &[u8] {
        &self.data[self.start..]
    }
    pub fn push(&mut self, bytes: &[u8]) {
        if self.start > 0 && self.start >= self.data.len() / 2 {
            self.data.drain(..self.start);
            self.start = 0;
        }
        self.data.extend_from_slice(bytes);
    }
    pub fn take(&mut self, n: usize) {
        self.start += n;
        if self.start == self.data.len() {
            self.clear();
        }
    }
    pub fn clear(&mut self) {
        self.data = Vec::new();
        self.start = 0;
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    /// Connected only: may send input or a hello.
    Idle,
    /// Attached, waiting for its size before it gets the screen.
    Waiting,
    Attached,
    /// Attached, but it stopped reading and output was dropped: it gets a redraw when it reads again.
    Behind,
}

pub struct View {
    pub io: UnixStream,
    pub state: State,
    pub input: Vec<u8>,
    /// Input this view typed that waits, in order, for room in the program's input.
    pub waiting: Queue,
    pub output: Queue,
    /// The view has closed its side; it is dropped once its packets are handled.
    pub closed: bool,
    /// The path of a replacement binary as it arrives.
    pub replace_path: Vec<u8>,
}

impl View {
    pub fn new(io: UnixStream, state: State) -> View {
        View {
            io,
            state,
            input: Vec::new(),
            waiting: Queue::default(),
            output: Queue::default(),
            closed: false,
            replace_path: Vec::new(),
        }
    }

    /// Its side is gone. Packets it sent before still go to the program.
    fn close(&mut self) {
        self.closed = true;
        self.state = State::Idle;
        self.output.clear();
    }
}

pub struct Server {
    pub screen: Screen,
    pub master: OwnedFd,
    pub pid: i32,
    pub listener: UnixListener,
    pub path: PathBuf,
    /// The socket file this host made, so it never removes another one at the same path.
    pub inode: (u64, u64),
    pub views: Vec<View>,
    pub to_program: Queue,
    /// The view that asked for a replacement, and the binary.
    pub replace_request: Option<(usize, PathBuf)>,
    last_output: Instant,
    compressed: bool,
}

static SIGNALS: AtomicI32 = AtomicI32::new(-1);

extern "C" fn on_signal(signal: libc::c_int) {
    let fd = SIGNALS.load(Ordering::Relaxed);
    if fd >= 0 {
        let byte = signal as u8;
        unsafe { libc::write(fd, (&raw const byte).cast(), 1) };
    }
}

/// Signals arrive as bytes on a pipe that `poll` watches. Returns the reading end.
pub fn catch_signals() -> io::Result<OwnedFd> {
    let mut fds = [0; 2];
    if unsafe { libc::pipe(fds.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    for fd in fds {
        pty::set_cloexec(fd, true);
        pty::set_nonblocking(fd);
    }
    SIGNALS.store(fds[1], Ordering::Relaxed);
    unsafe {
        for s in [
            libc::SIGHUP,
            libc::SIGPIPE,
            libc::SIGTTIN,
            libc::SIGTTOU,
            libc::SIGXFSZ,
        ] {
            libc::signal(s, libc::SIG_IGN);
        }
        for s in [libc::SIGTERM, libc::SIGINT, libc::SIGCHLD] {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = on_signal as *const () as usize;
            action.sa_flags = libc::SA_RESTART;
            libc::sigaction(s, &action, std::ptr::null_mut());
        }
        Ok(std::os::fd::FromRawFd::from_raw_fd(fds[0]))
    }
}

pub fn inode(path: &PathBuf) -> (u64, u64) {
    std::fs::symlink_metadata(path)
        .map(|m| (m.dev(), m.ino()))
        .unwrap_or((0, 0))
}

/// Why the loop stopped.
#[derive(Debug, PartialEq, Eq)]
pub enum End {
    /// The program ended or closed its terminal.
    Program,
    /// SIGTERM or SIGINT.
    Terminated,
    /// A view asked for a replacement: hand everything to that binary.
    Replace,
}

impl Server {
    pub fn new(
        screen: Screen,
        master: OwnedFd,
        pid: i32,
        listener: UnixListener,
        path: PathBuf,
    ) -> Server {
        let inode = inode(&path);
        Server::with_inode(screen, master, pid, listener, path, inode)
    }

    pub fn with_inode(
        screen: Screen,
        master: OwnedFd,
        pid: i32,
        listener: UnixListener,
        path: PathBuf,
        inode: (u64, u64),
    ) -> Server {
        pty::set_nonblocking(master.as_raw_fd());
        let _ = listener.set_nonblocking(true);
        Server {
            screen,
            master,
            pid,
            listener,
            path,
            inode,
            views: Vec::new(),
            to_program: Queue::default(),
            replace_request: None,
            last_output: Instant::now(),
            compressed: false,
        }
    }

    fn attached(&self) -> bool {
        self.views.iter().any(|v| v.state == State::Attached)
    }

    /// Run until the program ends, a signal ends the host, or a replacement is asked for.
    pub fn run(&mut self, signals: &OwnedFd) -> Result<End> {
        // A program that ended before this loop started, for example during a replacement, is seen at once.
        if self.program_ended() {
            return Ok(self.finish());
        }
        let mut buffer = vec![0u8; 65536];
        loop {
            let mut polls = vec![
                poll(signals.as_raw_fd(), libc::POLLIN),
                poll(
                    self.master.as_raw_fd(),
                    libc::POLLIN
                        | if self.to_program.is_empty() {
                            0
                        } else {
                            libc::POLLOUT
                        },
                ),
                poll(self.listener.as_raw_fd(), libc::POLLIN),
            ];
            let reading: Vec<bool> = self
                .views
                .iter()
                // A closed view is at its end: reading it again would wake the loop at once, every time.
                .map(|v| !v.closed && v.waiting.len() < VIEW_BACKLOG)
                .collect();
            for (v, &read) in self.views.iter().zip(&reading) {
                let wants_out = !v.output.is_empty() || v.state == State::Behind;
                let mut p = poll(
                    v.io.as_raw_fd(),
                    if read { libc::POLLIN } else { 0 } | if wants_out { libc::POLLOUT } else { 0 },
                );
                if !read && !wants_out {
                    // poll reports a hang-up even when nothing is asked; such a view waits without waking the loop.
                    p.fd = -1;
                }
                polls.push(p);
            }
            // Input waiting in a view goes on as soon as the program's queue has room.
            let waiting = self.to_program.len() < INPUT_BUFFER
                && self.views.iter().any(|v| !v.waiting.is_empty());
            let timeout = if waiting {
                0
            } else if self.compressed {
                -1
            } else {
                IDLE.saturating_sub(self.last_output.elapsed())
                    .as_millis()
                    .min(i32::MAX as u128) as i32
            };
            if unsafe { libc::poll(polls.as_mut_ptr(), polls.len() as libc::nfds_t, timeout) } < 0 {
                let e = io::Error::last_os_error();
                if e.kind() != io::ErrorKind::Interrupted {
                    return Err(e.into());
                }
                continue;
            }
            if polls[0].revents != 0 {
                let mut got = [0u8; 64];
                let n =
                    unsafe { libc::read(signals.as_raw_fd(), got.as_mut_ptr().cast(), got.len()) };
                for &s in &got[..n.max(0) as usize] {
                    match s as i32 {
                        libc::SIGTERM | libc::SIGINT => return Ok(self.terminate()),
                        _ => {}
                    }
                }
                if self.program_ended() {
                    return Ok(self.finish());
                }
            }
            if polls[1].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0
                && self.read_program(&mut buffer)
            {
                return Ok(self.finish());
            }
            if polls[2].revents & libc::POLLIN != 0 {
                self.accept();
            }
            let polled: Vec<i16> = polls[3..].iter().map(|p| p.revents).collect();
            for (i, revents) in polled.into_iter().enumerate() {
                if reading[i] && revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR) != 0 {
                    self.read_view(i);
                }
            }
            self.handle_packets();
            self.take_waiting_input();
            if self.replace_request.is_some() {
                // The views keep their place in the list: the request names one of them.
                return Ok(End::Replace);
            }
            // A view that closed after a paste stays until the program has taken it.
            self.views.retain(|v| !v.closed || !v.waiting.is_empty());
            self.write_views();
            self.write_program();
            if !self.compressed && self.last_output.elapsed() >= IDLE {
                // Bounded steps, so a view that attaches meanwhile waits a few milliseconds at most.
                let started = Instant::now();
                loop {
                    if !self.screen.compress_step() {
                        self.compressed = true;
                        break;
                    }
                    if started.elapsed() > Duration::from_millis(5) {
                        break;
                    }
                }
            }
        }
    }

    fn program_ended(&mut self) -> bool {
        let mut status = 0;
        unsafe { libc::waitpid(self.pid, &mut status, libc::WNOHANG) == self.pid }
    }

    /// Read the program's output; true when its terminal closed.
    fn read_program(&mut self, buffer: &mut [u8]) -> bool {
        let mut total = 0;
        while total < READ_PER_TURN {
            let n = unsafe {
                libc::read(
                    self.master.as_raw_fd(),
                    buffer.as_mut_ptr().cast(),
                    buffer.len(),
                )
            };
            if n > 0 {
                total += n as usize;
                self.output(&buffer[..n as usize]);
                continue;
            }
            if n == 0 {
                return true;
            }
            return match io::Error::last_os_error().raw_os_error() {
                Some(libc::EAGAIN) | Some(libc::EINTR) => false,
                // EIO: every program side of the terminal is closed.
                _ => true,
            };
        }
        false
    }

    fn output(&mut self, bytes: &[u8]) {
        self.screen.write(bytes);
        self.last_output = Instant::now();
        self.compressed = false;
        let answers = self.screen.take_answers();
        // A view that receives the queries answers them itself, as with dtach.
        if !self.attached() {
            self.to_program.push(&answers);
        }
        for v in self.views.iter_mut().filter(|v| v.state == State::Attached) {
            if v.output.len() + bytes.len() > VIEW_BUFFER {
                v.output.clear();
                v.state = State::Behind;
            } else {
                v.output.push(bytes);
            }
        }
    }

    fn accept(&mut self) {
        while let Ok((io, _)) = self.listener.accept() {
            pty::set_cloexec(io.as_raw_fd(), true);
            if io.set_nonblocking(true).is_ok() {
                self.views.push(View::new(io, State::Idle));
            }
        }
    }

    fn read_view(&mut self, i: usize) {
        let v = &mut self.views[i];
        let mut chunk = [0u8; 16384];
        // Read a little at a time, so a paste waits in the socket when the program reads slowly.
        match v.io.read(&mut chunk) {
            Ok(0) => v.close(),
            Ok(n) => v.input.extend_from_slice(&chunk[..n]),
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
                ) => {}
            Err(_) => v.close(),
        }
    }

    /// Input that waited in views goes to the program while it has room, oldest view first.
    fn take_waiting_input(&mut self) {
        for v in &mut self.views {
            let room = INPUT_BUFFER.saturating_sub(self.to_program.len());
            let n = room.min(v.waiting.len());
            if n > 0 {
                self.to_program.push(&v.waiting.bytes()[..n]);
                v.waiting.take(n);
            }
        }
    }

    /// A screen error closes the view that asked, and never ends the program.
    fn handle_packets(&mut self) {
        for i in 0..self.views.len() {
            let mut at = 0;
            let mut failed = false;
            while self.replace_request.is_none() && self.views[i].input.len() - at >= packet::SIZE {
                let p: [u8; packet::SIZE] = self.views[i].input[at..at + packet::SIZE]
                    .try_into()
                    .unwrap();
                at += packet::SIZE;
                match packet::parse(&p) {
                    // The program is behind: this view's input waits; its other packets are handled.
                    Packet::Input(bytes)
                        if !self.views[i].waiting.is_empty()
                            || self.to_program.len() >= INPUT_BUFFER =>
                    {
                        self.views[i].waiting.push(bytes)
                    }
                    Packet::Input(bytes) => self.to_program.push(bytes),
                    Packet::Attach => self.views[i].state = State::Waiting,
                    Packet::Detach => {
                        self.views[i].state = State::Idle;
                        self.views[i].output.clear();
                    }
                    Packet::Winch(size) | Packet::Redraw(size) => {
                        let shown = self.resize(size).and_then(|_| {
                            if self.views[i].state == State::Waiting {
                                self.send_screen(i, false)
                            } else {
                                Ok(())
                            }
                        });
                        if shown.is_err() {
                            self.views[i].close();
                            failed = true;
                            break;
                        }
                    }
                    Packet::Hello => {
                        if self.views[i].state == State::Idle {
                            self.views[i].output.push(packet::HELLO_ANSWER);
                        }
                    }
                    Packet::ReplacePath(bytes) => {
                        self.views[i].replace_path.extend_from_slice(bytes)
                    }
                    Packet::ReplaceNow => {
                        use std::os::unix::ffi::OsStrExt;
                        let path = std::mem::take(&mut self.views[i].replace_path);
                        self.replace_request =
                            Some((i, PathBuf::from(std::ffi::OsStr::from_bytes(&path))));
                    }
                    Packet::Other => {}
                }
            }
            let v = &mut self.views[i];
            if failed {
                v.input.clear();
            } else {
                v.input.drain(..at);
            }
        }
    }

    fn resize(&mut self, size: packet::Size) -> Result<()> {
        if size.cols == 0
            || size.rows == 0
            || (size.cols, size.rows) == (self.screen.cols(), self.screen.rows())
        {
            return Ok(());
        }
        self.screen.resize(size.cols, size.rows)?;
        let ws = pty::winsize(size);
        unsafe { libc::ioctl(self.master.as_raw_fd(), libc::TIOCSWINSZ, &ws) };
        Ok(())
    }

    /// Give a view the whole screen. A view that already shows something is reset first.
    fn send_screen(&mut self, i: usize, reset: bool) -> Result<()> {
        let redraw = self.screen.redraw()?;
        // Reading compressed history restored it: compress again once the terminal is idle.
        self.compressed = false;
        self.last_output = Instant::now();
        let v = &mut self.views[i];
        v.output.clear();
        if reset {
            v.output.push(b"\x18\x1bc");
        }
        v.output.push(&redraw);
        v.state = State::Attached;
        Ok(())
    }

    fn write_views(&mut self) {
        for i in 0..self.views.len() {
            if self.views[i].state == State::Behind {
                // It is reading again when its socket has room.
                let mut p = poll(self.views[i].io.as_raw_fd(), libc::POLLOUT);
                if unsafe { libc::poll(&mut p, 1, 0) } > 0
                    && p.revents & libc::POLLOUT != 0
                    && self.send_screen(i, true).is_err()
                {
                    self.views[i].close();
                }
            }
            let v = &mut self.views[i];
            while !v.output.is_empty() {
                match v.io.write(v.output.bytes()) {
                    Ok(0) => break,
                    Ok(n) => v.output.take(n),
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                    Err(_) => {
                        v.close();
                        break;
                    }
                }
            }
        }
        self.views.retain(|v| !v.closed || !v.waiting.is_empty());
    }

    fn write_program(&mut self) {
        while !self.to_program.is_empty() {
            let bytes = self.to_program.bytes();
            let n =
                unsafe { libc::write(self.master.as_raw_fd(), bytes.as_ptr().cast(), bytes.len()) };
            if n > 0 {
                self.to_program.take(n as usize);
            } else {
                break;
            }
        }
    }

    /// The program ended: pass on what it printed last, close the views, remove the socket.
    fn finish(&mut self) -> End {
        let mut buffer = vec![0u8; 65536];
        // Another process may still hold the program's side of the terminal: read only what is there.
        let _ = self.read_program(&mut buffer);
        let end = Instant::now() + LAST_FLUSH;
        while Instant::now() < end
            && self
                .views
                .iter()
                .any(|v| !v.output.is_empty() && v.state == State::Attached)
        {
            self.write_views();
            let mut polls: Vec<_> = self
                .views
                .iter()
                .filter(|v| !v.output.is_empty())
                .map(|v| poll(v.io.as_raw_fd(), libc::POLLOUT))
                .collect();
            unsafe { libc::poll(polls.as_mut_ptr(), polls.len() as libc::nfds_t, 50) };
        }
        self.remove_socket();
        End::Program
    }

    /// SIGTERM: hang up the program and remove the socket.
    fn terminate(&mut self) -> End {
        self.remove_socket();
        self.views.clear();
        unsafe { libc::killpg(self.pid, libc::SIGHUP) };
        // Closing the master side hangs up the terminal for every process on it.
        let master = std::mem::replace(&mut self.master, dev_null());
        drop(master);
        let end = Instant::now() + Duration::from_secs(2);
        while Instant::now() < end && !self.program_ended() {
            std::thread::sleep(Duration::from_millis(10));
        }
        End::Terminated
    }

    pub fn remove_socket(&self) {
        if inode(&self.path) == self.inode {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

fn dev_null() -> OwnedFd {
    std::fs::File::open("/dev/null").expect("/dev/null").into()
}

fn poll(fd: RawFd, events: i16) -> libc::pollfd {
    libc::pollfd {
        fd,
        events,
        revents: 0,
    }
}

/// `-n`: make the socket, start the command under a new host in the background, and return once both are there.
pub fn start(path: &std::path::Path, command: &[std::ffi::OsString]) -> Result<()> {
    let path = path.to_path_buf();
    if std::fs::symlink_metadata(&path).is_ok() {
        return Err(format!("{}: the socket exists", path.display()).into());
    }
    // Private from the start: no moment in which another user could connect.
    let umask = unsafe { libc::umask(0o177) };
    let bound = UnixListener::bind(&path);
    unsafe { libc::umask(umask) };
    let listener = bound.map_err(|e| format!("{}: {e}", path.display()))?;
    pty::set_cloexec(listener.as_raw_fd(), true);
    let mut status = [0; 2];
    if unsafe { libc::pipe(status.as_mut_ptr()) } != 0 {
        let _ = std::fs::remove_file(&path);
        return Err(io::Error::last_os_error().into());
    }
    for fd in status {
        pty::set_cloexec(fd, true);
    }
    // Only this thread runs, so the child may go on as an ordinary Rust program.
    match unsafe { libc::fork() } {
        -1 => {
            let _ = std::fs::remove_file(&path);
            Err(io::Error::last_os_error().into())
        }
        0 => {
            unsafe { libc::close(status[0]) };
            let mut report =
                unsafe { <std::fs::File as std::os::fd::FromRawFd>::from_raw_fd(status[1]) };
            let code = match host(listener, path.clone(), command, &mut report) {
                Ok(()) => 0,
                Err(e) => {
                    let _ = write!(report, "{e}");
                    let _ = std::fs::remove_file(&path);
                    1
                }
            };
            unsafe { libc::_exit(code) }
        }
        _ => {
            unsafe { libc::close(status[1]) };
            let mut report =
                unsafe { <std::fs::File as std::os::fd::FromRawFd>::from_raw_fd(status[0]) };
            let mut said = String::new();
            let _ = report.read_to_string(&mut said);
            if said == "ok" {
                Ok(())
            } else {
                Err(if said.is_empty() {
                    "the host did not start".into()
                } else {
                    said.into()
                })
            }
        }
    }
}

fn host(
    listener: UnixListener,
    path: PathBuf,
    command: &[std::ffi::OsString],
    report: &mut std::fs::File,
) -> Result<()> {
    unsafe { libc::setsid() };
    let signals = catch_signals()?;
    let size = packet::Size {
        cols: 80,
        rows: 24,
        xpixel: 0,
        ypixel: 0,
    };
    let (master, pid) = pty::spawn(command, size)?;
    let screen = Screen::new(size.cols, size.rows)?;
    // Nobody waits for the host's own output: a caller that reads it must not wait for the host's whole life.
    let null = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open("/dev/null")?;
    for fd in 0..3 {
        unsafe { libc::dup2(null.as_raw_fd(), fd) };
    }
    report.write_all(b"ok")?;
    drop(std::mem::replace(report, null));
    let mut server = Server::new(screen, master, pid, listener, path);
    serve(&mut server, &signals);
    Ok(())
}

/// Run a host until its program or a signal ends it.
pub fn serve(server: &mut Server, signals: &OwnedFd) {
    loop {
        match server.run(signals) {
            Ok(End::Replace) => {
                // Returns only when the binary could not be started: this host goes on.
                crate::replace::hand_over(server);
                server.views.retain(|v| !v.closed);
            }
            Ok(End::Program) | Ok(End::Terminated) => break,
            Err(_) => {
                server.remove_socket();
                unsafe { libc::killpg(server.pid, libc::SIGHUP) };
                break;
            }
        }
    }
}
