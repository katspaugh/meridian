//! `meridian feed SCRIPT`: the app's sidebar feed. It runs the bridge's `watch` and passes its lines on, with what the
//! activity tables say put into each row anew (`meridian_feed`), and sends a row itself as soon as those tables change.
//! `watch` looks twice a second and then builds every row; this process looks every `LOOK` and touches only the rows of
//! the terminals that changed.
//!
//! The lines are those of `watch.py`. A snapshot of this process's own has the `built` of the last one from `watch`,
//! because everything but the tables' part is that old, and no Manager state.
//!
//! It shares stdin with `watch`, which reads it: what the app writes there asks for a build, and its end ends both. When
//! `watch` ends or says nothing for `SILENCE`, this process ends, and the app starts both again.

use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::process::parent_id;
use std::process::{Child, Command, Stdio, exit};
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use meridian_core::Result;
use meridian_feed::{Looker, Merger, tables::Look};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;

use crate::home;

/// Between two looks at the database, each of which takes some microseconds when nothing was written.
const LOOK: Duration = Duration::from_millis(50);
/// As `SnapshotFeed.silence`: the app hears this process also while `watch` is stuck.
const SILENCE: Duration = Duration::from_secs(30);
/// The version of the lines, `watch.VERSION`.
const VERSION: u32 = 1;
/// The interpreter the app runs the bridge with.
const PYTHON: &str = "/usr/bin/python3";

/// `watch`, for the signal handler.
static WATCH: AtomicI32 = AtomicI32::new(0);

#[derive(Deserialize)]
struct Kind<'a> {
    #[serde(rename = "type")]
    kind: &'a str,
    #[serde(default)]
    version: Option<u32>,
    #[serde(default)]
    source: Option<&'a str>,
}

#[derive(Deserialize)]
struct Snapshot {
    built: f64,
    order: Vec<String>,
    streams: Vec<Box<RawValue>>,
    #[serde(default)]
    manager: Option<Box<RawValue>>,
}

#[derive(Serialize)]
struct Sent<'a> {
    #[serde(rename = "type")]
    kind: &'static str,
    version: u32,
    built: f64,
    order: &'a [String],
    streams: Vec<Box<RawValue>>,
    manager: Option<Box<RawValue>>,
}

#[derive(Default)]
struct Feed {
    /// From the first rows on: the bridge makes the data folder when the app runs for the first time.
    parts: Option<(Merger, Looker)>,
    /// When `watch` built the last rows. `None` before the first, and after an error until the next: the app then
    /// shows the error, and rows from here would hide it.
    built: Option<f64>,
}

/// Until the app or `watch` ends.
fn run(script: &str) -> Result<()> {
    let app = parent_id();
    let mut watch = Command::new(PYTHON)
        .args([script, "watch"])
        .stdout(Stdio::piped())
        .spawn()?;
    WATCH.store(watch.id() as i32, Ordering::SeqCst);
    for signal in [libc::SIGTERM, libc::SIGINT, libc::SIGHUP] {
        // SAFETY: the handler only uses an atomic, kill and _exit, which a handler may.
        unsafe { libc::signal(signal, end as *const () as libc::sighandler_t) };
    }
    let done = pass(&lines(&mut watch)?, app);
    // It ends by itself when it is alone, but not when it is stuck.
    let _ = watch.kill();
    let _ = watch.wait();
    done
}

extern "C" fn end(_: libc::c_int) {
    // SAFETY: as above. The child was not waited for yet, so its number is still its own.
    unsafe {
        let watch = WATCH.load(Ordering::SeqCst);
        if watch > 0 {
            libc::kill(watch, libc::SIGTERM);
        }
        libc::_exit(0);
    }
}

/// The lines of `watch`, each with its end.
fn lines(watch: &mut Child) -> io::Result<Receiver<Vec<u8>>> {
    let output = watch.stdout.take().ok_or(io::ErrorKind::BrokenPipe)?;
    let (send, lines) = mpsc::channel();
    thread::Builder::new().spawn(move || {
        let mut output = BufReader::with_capacity(1 << 16, output);
        loop {
            let mut line = Vec::new();
            match output.read_until(b'\n', &mut line) {
                Ok(1..) if line.ends_with(b"\n") => {
                    if send.send(line).is_err() {
                        return;
                    }
                }
                _ => return, // What a killed one had begun is no line.
            }
        }
    })?;
    Ok(lines)
}

fn pass(lines: &Receiver<Vec<u8>>, app: u32) -> Result<()> {
    let mut feed = Feed::default();
    let mut heard = Instant::now();
    loop {
        match lines.recv_timeout(LOOK) {
            Ok(line) => {
                heard = Instant::now();
                feed.line(&line)?;
            }
            Err(RecvTimeoutError::Timeout) => feed.look()?,
            Err(RecvTimeoutError::Disconnected) => return Ok(()),
        }
        if parent_id() != app {
            return Ok(());
        }
        if heard.elapsed() >= SILENCE {
            return Err("The bridge's watch says nothing any more.".into());
        }
    }
}

impl Feed {
    fn line(&mut self, line: &[u8]) -> Result<()> {
        let kind: Option<Kind> = serde_json::from_slice(line).ok();
        match kind {
            Some(Kind {
                kind: "snapshot",
                version: Some(VERSION),
                ..
            }) => {
                let snapshot: Snapshot = serde_json::from_slice(line)?;
                if self.parts.is_none() {
                    let home = home::find().ok_or("Meridian's data folder is not there yet.")?;
                    self.parts = Some((Merger::new(&home), Looker::new(&home)));
                }
                if let Some((merger, looker)) = &mut self.parts {
                    merger.rows(snapshot.order, snapshot.streams)?;
                    // The tables as they are now, however long ago the bridge read them.
                    match looker.look() {
                        Look::New(tables) => merger.tables(tables),
                        Look::Same if looker.behind(snapshot.built) => merger.tables(None),
                        Look::Same => {}
                    }
                }
                self.built = Some(snapshot.built);
                self.send(snapshot.manager, true)
            }
            other => {
                if let Some(Kind {
                    kind: "error",
                    source: Some("streams"),
                    ..
                }) = other
                {
                    self.built = None;
                }
                say(line)
            }
        }
    }

    fn look(&mut self) -> Result<()> {
        if let Some((merger, looker)) = &mut self.parts
            && let Look::New(tables) = looker.look()
        {
            merger.tables(tables);
            self.send(None, false)?;
        }
        Ok(())
    }

    /// `always`: also when no row changed, because the app goes by the time of the last build.
    fn send(&mut self, manager: Option<Box<RawValue>>, always: bool) -> Result<()> {
        let (Some(built), Some((merger, _))) = (self.built, &mut self.parts) else {
            return Ok(());
        };
        let streams = merger.changed();
        if streams.is_empty() && !always {
            return Ok(());
        }
        let mut line = serde_json::to_vec(&Sent {
            kind: "snapshot",
            version: VERSION,
            built,
            order: merger.order(),
            streams,
            manager,
        })?;
        line.push(b'\n');
        say(&line)
    }
}

/// An error when the app is gone.
fn say(line: &[u8]) -> Result<()> {
    let mut out = io::stdout().lock();
    out.write_all(line)?;
    Ok(out.flush()?)
}

/// Runs in place of the program's other commands, because it ends with its process.
pub fn main(script: &str) -> ! {
    exit(match run(script) {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("{error}");
            1
        }
    })
}
