//! `meridian serve --shadow`: one process per home, which follows the event log and serves its rows on `core.sock`.
//!
//! The conversation is JSON lines, each side starting with `{"hello":1}`:
//!
//! ```text
//! client: {"follow":true}
//! core:   {"snapshot":[<Changed>, …]}    every terminal's rows, once
//!         {"changed":[<Changed>, …]}     then those that changed
//! client: {"id":…, "hook":<Line>}
//! core:   {"python":true}                a shadow answers no hook
//! ```
//!
//! Another version is refused with `{"error":"…"}`.

use std::fs::{File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::fd::AsFd;
use std::os::unix::fs::FileTypeExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, SyncSender, channel, sync_channel};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use std::{fs, process, thread};

use serde_json::{Value, json};

use crate::Result;
use crate::shadow::Shadow;
use crate::store::HOLD;

/// How often the log is looked at.
const POLL: Duration = Duration::from_secs(1);
/// How long a client may take to say what it wants, and to take a message.
const PATIENCE: Duration = Duration::from_secs(10);
const REQUEST_LIMIT: u64 = 16 * 1024 * 1024;
/// Messages a follower may be behind before it is dropped. It can connect again.
const BEHIND: usize = 256;

type Follower = SyncSender<String>;

/// Run until the process is ended. When stdin is a pipe, its end is the end of the app that started this.
pub fn shadow(home: &Path) -> Result<()> {
    // SAFETY: umask only sets a number of this process, which has one thread so far.
    unsafe { libc::umask(0o177) };
    let lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(home.join("core.lock"))?;
    if lock.try_lock().is_err() {
        return Err("a core already runs for this home".into());
    }
    let mut shadow = Shadow::open(home, meridian_state::VERSION)?;
    let socket = home.join("core.sock");
    match fs::remove_file(&socket) {
        Err(error) if error.kind() != io::ErrorKind::NotFound => return Err(error.into()),
        _ => {}
    }
    let listener = UnixListener::bind(&socket)?;
    let stdin = File::from(io::stdin().as_fd().try_clone_to_owned()?);
    if stdin.metadata()?.file_type().is_fifo() {
        thread::Builder::new().spawn(move || {
            let _ = io::copy(&mut &stdin, &mut io::sink());
            process::exit(0);
        })?;
    }
    let (send, followers) = channel();
    thread::Builder::new().spawn(move || accept(&listener, &send))?;
    follow(&mut shadow, &followers)
}

/// The time by which the shadow counts what was not explained. While the Mac slept, no event could end: for HOLD after
/// that it stays the time at which the sleep began.
#[derive(Default)]
struct Clock {
    last: Option<f64>,
    slept: Option<(f64, f64)>,
}

impl Clock {
    fn at(&mut self, now: f64) -> f64 {
        if let Some(last) = self.last.replace(now)
            && now - last > 60.0
        {
            self.slept = Some((self.slept.map_or(last, |(began, _)| began), now));
        }
        self.slept = self.slept.filter(|(_, ended)| now - ended < HOLD);
        self.slept.map_or(now, |(began, _)| began)
    }
}

fn follow(shadow: &mut Shadow, arriving: &Receiver<Follower>) -> Result<()> {
    let (mut followers, mut next) = (Vec::<Follower>::new(), Instant::now());
    let mut clock = Clock::default();
    loop {
        match arriving.recv_timeout(next.saturating_duration_since(Instant::now())) {
            Ok(follower) => {
                let snapshot = json!({"snapshot": shadow.store.snapshot()?}).to_string();
                if follower.try_send(snapshot).is_ok() {
                    followers.push(follower);
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return Err("the socket is closed".into()),
        }
        if Instant::now() < next {
            continue;
        }
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64();
        let poll = shadow.poll(clock.at(now))?;
        if !poll.changed.is_empty() && !followers.is_empty() {
            let message = json!({"changed": poll.changed}).to_string();
            followers.retain(|follower| follower.try_send(message.clone()).is_ok());
        }
        next = Instant::now() + if poll.more { Duration::ZERO } else { POLL };
    }
}

fn accept(listener: &UnixListener, followers: &Sender<Follower>) {
    loop {
        match listener.accept() {
            Ok((stream, _)) => {
                let followers = followers.clone();
                // Each client has its own thread, so a slow one keeps nobody waiting. It ends with its connection.
                let _ = thread::Builder::new().spawn(move || talk(stream, &followers));
            }
            // Such as too many open files.
            Err(_) => thread::sleep(POLL),
        }
    }
}

fn talk(stream: UnixStream, followers: &Sender<Follower>) -> io::Result<()> {
    stream.set_read_timeout(Some(PATIENCE))?;
    stream.set_write_timeout(Some(PATIENCE))?;
    let mut requests = BufReader::new((&stream).take(REQUEST_LIMIT));
    let hello = read(&mut requests)?;
    let write = |line: &str| (&stream).write_all(format!("{line}\n").as_bytes());
    if hello.get("hello") != Some(&json!(1)) {
        return write(&json!({"error": "This core speaks version 1."}).to_string());
    }
    write(r#"{"hello":1}"#)?;
    let request = read(&mut requests)?;
    if request.get("hook").is_some() {
        return write(r#"{"python":true}"#);
    }
    if request.get("follow") != Some(&json!(true)) {
        return write(&json!({"error": "This core does not know the request."}).to_string());
    }
    let (send, messages) = sync_channel(BEHIND);
    if followers.send(send).is_ok() {
        for message in messages {
            write(&message)?;
        }
    }
    Ok(())
}

fn read(lines: &mut impl BufRead) -> io::Result<Value> {
    let mut line = Vec::new();
    lines.read_until(b'\n', &mut line)?;
    if line.pop() != Some(b'\n') {
        return Err(io::ErrorKind::UnexpectedEof.into());
    }
    Ok(serde_json::from_slice(&line)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sleep_does_not_use_up_the_time_to_explain_a_value() {
        let mut clock = Clock::default();
        assert_eq!([100.0, 101.0].map(|now| clock.at(now)), [100.0, 101.0]);
        // Asleep for an hour, awake for ten seconds, and asleep again.
        let woken = [3701.0, 3711.0, 7311.0, 7312.0].map(|now| clock.at(now));
        assert_eq!(woken, [101.0; 4]);
        for now in (7313..8211).map(f64::from) {
            assert_eq!(clock.at(now), 101.0);
        }
        assert_eq!(clock.at(8211.0), 8211.0);
    }
}
