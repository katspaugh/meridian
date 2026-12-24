//! Follows the event log, `events/<day>.jsonl`, which it only reads. Python writes a line with one append when an event
//! ends, starts a file for each UTC day, stops at a size limit and deletes files after 14 days.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, ErrorKind, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use meridian_proto::Line;

use crate::Result;
use crate::judge::end;
use crate::store::{Changed, Gap, HOLD, Place, Store};

/// `event_log.DAY_LIMIT` is 50 MB: a line that would make a file larger is left out. No line has more than the rest, for
/// each of its texts is cut at 4,000 characters.
const FULL: u64 = 49_000_000;
/// How long a line of an ended day may still be missing its end.
const LATE: Duration = Duration::from_secs(60);
/// Lines read before `poll` returns, so that a long log does not keep others waiting.
const BATCH: usize = 1000;

pub struct Shadow {
    pub store: Store,
    /// The size from which a file may lack a line.
    pub full: u64,
    events: PathBuf,
    log: PathBuf,
    /// Whether an event may still wait for an explanation.
    waiting: bool,
    settled: f64,
}

#[derive(Default)]
pub struct Poll {
    pub changed: Vec<Changed>,
    /// There may be more lines than one call reads.
    pub more: bool,
    lines: usize,
    /// When the last event ended.
    end: Option<f64>,
}

impl Shadow {
    pub fn open(home: &Path, reducer: u64) -> Result<Shadow> {
        Ok(Shadow {
            store: Store::open(&home.join("shadow.sqlite"), reducer)?,
            full: FULL,
            events: home.join("events"),
            log: home.join("shadow.log"),
            waiting: true,
            settled: 0.0,
        })
    }

    /// Read what is new in the log. `now` is in Unix seconds.
    pub fn poll(&mut self, now: f64) -> Result<Poll> {
        let mut poll = Poll::default();
        let days = self.days()?;
        let mut read = self.store.files()?.into_iter().collect::<BTreeMap<_, _>>();
        let last = read.keys().next_back().cloned();
        for day in read.keys().filter(|day| !days.contains_key(*day)) {
            // Files go oldest first. Once the last one that was read is gone, others may have come and gone as well.
            self.store.forget(day, Some(day) == last.as_ref())?;
        }
        for (day, path) in &days {
            let position = read.remove(day).unwrap_or(0);
            let ended = days.keys().next_back() != Some(day);
            self.file(day, path, position, ended, &mut poll)?;
        }
        poll.more = poll.lines == BATCH;
        self.waiting |= poll.end.is_some();
        // While it catches up, time is what the log says.
        let now = poll.end.filter(|_| poll.more).unwrap_or(now);
        if self.waiting && (poll.more || (now - self.settled).abs() >= 60.0) {
            self.waiting = self.store.settle(now - HOLD)?;
            self.settled = now;
            self.store.log(&self.log)?;
        }
        Ok(poll)
    }

    /// The log's files by day.
    fn days(&self) -> Result<BTreeMap<String, PathBuf>> {
        let entries = match fs::read_dir(&self.events) {
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(BTreeMap::new()),
            entries => entries?,
        };
        let mut days = BTreeMap::new();
        for entry in entries {
            let path = entry?.path();
            let day = path.file_name().and_then(|name| name.to_str());
            if let Some(day) = day.and_then(|name| name.strip_suffix(".jsonl"))
                && day.len() == 10
                && day.bytes().all(|b| b.is_ascii_digit() || b == b'-')
            {
                days.insert(day.to_owned(), path);
            }
        }
        Ok(days)
    }

    fn file(
        &mut self,
        day: &str,
        path: &Path,
        mut position: u64,
        ended: bool,
        poll: &mut Poll,
    ) -> Result<()> {
        let file = match File::open(path) {
            // Python has just deleted it. The next call finds it gone.
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
            file => file?,
        };
        let about = file.metadata()?;
        if about.len() < position {
            return self.store.skip(day, about.len(), Gap::Unreadable);
        }
        if about.len() == position {
            return Ok(());
        }
        let mut file = BufReader::with_capacity(1 << 16, file);
        file.seek(SeekFrom::Start(position))?;
        let mut text = Vec::new();
        while poll.lines < BATCH {
            text.clear();
            let length = file.read_until(b'\n', &mut text)? as u64;
            if length == 0 {
                break;
            }
            position += length;
            if text.last() != Some(&b'\n') {
                // Half a line. Its rest may be on its way, but not once the day is over.
                let age = SystemTime::now().duration_since(about.modified()?);
                if ended && age.is_ok_and(|age| age > LATE) {
                    self.store.skip(day, position, Gap::Unreadable)?;
                }
                break;
            }
            poll.lines += 1;
            match Line::parse(&String::from_utf8_lossy(&text)) {
                Ok(line) if whole(&line) => {
                    let place = Place {
                        day,
                        position,
                        full: position > self.full,
                    };
                    let id = format!("{day}:{position}");
                    poll.changed
                        .extend(self.store.apply(&id, &line, Some(&place))?);
                    poll.end = Some(end(&line));
                }
                _ => self.store.skip(day, position, Gap::Unreadable)?,
            }
        }
        Ok(())
    }
}

/// Whether a line has its rows, or needs none because a gate refused the call.
fn whole(line: &Line) -> bool {
    match (&line.before, &line.after) {
        (Some(_), Some(_)) => true,
        (None, None) => line
            .decision
            .as_ref()
            .is_some_and(|decision| decision.output.is_some()),
        _ => false,
    }
}
