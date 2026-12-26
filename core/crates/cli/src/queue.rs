//! What Claude's transcript says about the prompts that came while its turn ran: `claude_queue.read`, whose text tells why
//! and how. The core decides by it (`owner::Turns`).

use std::fs::OpenOptions;
use std::io::{BufRead, BufReader};
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::time::{Duration, Instant};

use meridian_pipelines::timestamp;
use serde_json::{Value, json};

/// As in Python: the whole file is read, but only as far as an Interrupt's hook can wait.
const TIME: Duration = Duration::from_millis(250);
const LIMIT: u64 = 256_000_000;

/// Whether Claude's own message about a background task came as a prompt. Its event comes when Claude takes it.
pub fn notice(text: Option<&Value>) -> bool {
    text.and_then(Value::as_str)
        .is_some_and(|text| text.starts_with("<task-notification>"))
}

/// The queue up to the Interrupt at `until`. None when the transcript leaves any doubt.
pub fn read(path: &Path, since: f64, until: f64) -> Option<Value> {
    within(path, since, until, TIME, LIMIT)
}

fn within(path: &Path, since: f64, until: f64, time: Duration, limit: u64) -> Option<Value> {
    let started = Instant::now();
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let found = file.metadata().ok()?;
    if !found.is_file() || found.len() > limit {
        return None;
    }
    let mark = memchr::memmem::Finder::new(b"\"queue-operation\"");
    let (mut file, mut line) = (BufReader::with_capacity(1 << 16, file), Vec::new());
    let (mut entered, mut last, mut waiting, mut left) = (0, None, 0, None);
    loop {
        line.clear();
        if file.read_until(b'\n', &mut line).ok()? == 0 {
            break;
        }
        if started.elapsed() > time || line.last() != Some(&b'\n') {
            return None;
        }
        if mark.find(&line).is_none() {
            continue;
        }
        let entry: Value = serde_json::from_slice(&line).ok()?;
        if entry.get("type")?.as_str() != Some("queue-operation") {
            continue;
        }
        let at = timestamp(entry.get("timestamp")?.as_str()?);
        if at <= 0.0 {
            return None; // Not a time.
        }
        if at > until {
            continue;
        }
        let operation = entry.get("operation")?.as_str()?;
        match operation {
            "enqueue" => {
                waiting += 1;
                if at >= since && !notice(entry.get("content")) {
                    entered += 1;
                    last = Some(at);
                }
            }
            "remove" | "dequeue" | "popAll" => waiting -= 1,
            _ => return None,
        }
        if waiting < 0 {
            return None; // One that has entered was not seen, so 0 would not mean that none waits.
        }
        left = (operation == "dequeue").then_some(at);
    }
    Some(
        json!({"since": since, "entered": entered, "last": last, "waiting": waiting, "left": left}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn a_transcript_says_what_python_reads_in_it() {
        let path = std::env::temp_dir().join(format!("meridian-queue-{}", std::process::id()));
        for line in include_str!("../tests/queue.jsonl").lines() {
            let case: Value = serde_json::from_str(line).unwrap();
            fs::write(&path, case["text"].as_str().unwrap()).unwrap();
            let found = read(&path, 11.0, 20.0).unwrap_or(Value::Null);
            assert_eq!(found, case["queue"], "{}", case["case"]);
        }
        fs::write(&path, "{}\n".repeat(9)).unwrap();
        assert!(within(&path, 11.0, 20.0, TIME, 27).is_some());
        assert_eq!(within(&path, 11.0, 20.0, TIME, 26), None);
        assert_eq!(within(&path, 11.0, 20.0, Duration::ZERO, LIMIT), None);
        fs::remove_file(&path).unwrap();
        assert_eq!(read(&path, 11.0, 20.0), None);
        assert_eq!(read(&std::env::temp_dir(), 11.0, 20.0), None);
        assert_eq!(read(Path::new("/dev/zero"), 11.0, 20.0), None);
    }
}
