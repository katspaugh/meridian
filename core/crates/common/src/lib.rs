//! What every group of commands that moves out of Python needs: Meridian's database, and other programs run with a
//! time limit.

use std::io::{self, Read, Write};
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Command, ExitStatus, Stdio};
use std::sync::mpsc::{Receiver, channel};
use std::thread;
use std::time::{Duration, Instant};

use rusqlite::{Connection, OpenFlags};

pub type Error = Box<dyn std::error::Error + Send + Sync>;
pub type Result<T> = std::result::Result<T, Error>;

/// As long as the bridge waits for a lock.
const LOCK_WAIT: Duration = Duration::from_secs(10);
const POLL: Duration = Duration::from_millis(5);

/// Open `activity.sqlite`. Python creates it and owns its schema number, so a missing file is an error.
pub fn database(home: &Path) -> Result<Connection> {
    let flags = OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(home.join("activity.sqlite"), flags)?;
    db.busy_timeout(LOCK_WAIT)?;
    Ok(db)
}

#[derive(Debug)]
pub struct Output {
    pub status: ExitStatus,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

/// Run a program to its end with `stdin`. After `limit` it is killed with everything it started, and that is an error
/// of kind `TimedOut`: what it did until then is unknown.
pub fn run(command: &mut Command, stdin: &[u8], limit: Duration) -> io::Result<Output> {
    let deadline = Instant::now() + limit;
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0)
        .spawn()?;
    let group = child.id() as libc::pid_t;
    let (mut input, text) = (child.stdin.take().expect("piped"), stdin.to_vec());
    // A program may end without reading its input.
    thread::spawn(move || input.write_all(&text));
    let stdout = collect(child.stdout.take().expect("piped"));
    let stderr = collect(child.stderr.take().expect("piped"));
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if Instant::now() >= deadline {
            kill(group);
            child.wait()?;
            return Err(late(command, limit));
        }
        thread::sleep(POLL);
    };
    // A program left behind can hold the output open after its parent has ended.
    let rest = |output: Receiver<Vec<u8>>| {
        let left = deadline.saturating_duration_since(Instant::now());
        output.recv_timeout(left).map_err(|_| {
            kill(group);
            late(command, limit)
        })
    };
    Ok(Output {
        status,
        stdout: rest(stdout)?,
        stderr: rest(stderr)?,
    })
}

fn collect(mut pipe: impl Read + Send + 'static) -> Receiver<Vec<u8>> {
    let (send, receive) = channel();
    thread::spawn(move || {
        let mut bytes = Vec::new();
        let _ = pipe.read_to_end(&mut bytes);
        let _ = send.send(bytes);
    });
    receive
}

fn kill(group: libc::pid_t) {
    // SAFETY: a plain system call; the group is the one the child was started in.
    unsafe { libc::killpg(group, libc::SIGKILL) };
}

fn late(command: &Command, limit: Duration) -> io::Error {
    let program = command.get_program().to_string_lossy();
    io::Error::new(
        io::ErrorKind::TimedOut,
        format!("{program} did not end within {} s.", limit.as_secs_f64()),
    )
}
