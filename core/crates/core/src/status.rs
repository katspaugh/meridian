//! `meridian shadow-status`: what the shadow has found so far, read from its database without changing it, and
//! `meridian status`: the line about the core in the app's settings.

use std::fmt::Write;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};

use crate::Result;
use crate::owner::{self, Who};
use crate::server;
use crate::store::Gap;

/// Who writes what the agents are doing, and whether the core does.
pub fn line(home: &Path) -> Result<String> {
    if owner::current(home)? == Who::Python {
        return Ok("Off. Python writes it.\n".to_owned());
    }
    if server::answers(home) {
        return Ok("Running\n".to_owned());
    }
    let waiting = std::fs::read_dir(home.join("spool")).map_or(0, |files| {
        files
            .flatten()
            .filter(|file| file.path().extension().is_some_and(|end| end == "json"))
            .count()
    });
    Ok(match waiting {
        0 => "Not running\n".to_owned(),
        _ => format!("Not running, {waiting} waiting\n"),
    })
}

pub fn report(home: &Path) -> Result<String> {
    let running = UnixStream::connect(home.join("core.sock")).is_ok();
    let path = home.join("shadow.sqlite");
    if !path.exists() {
        return Ok("Not running\n".to_owned());
    }
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
    let db = Connection::open_with_flags(path, flags)?;
    db.busy_timeout(Duration::from_secs(2))?;
    let db = db.unchecked_transaction()?; // One state of the database for all of it.
    let number = |query: &str| db.query_row(query, [], |row| row.get::<_, i64>(0));
    let days = number("SELECT count(*) FROM days WHERE compared>0")?;
    let sum = |column: &str| number(&format!("SELECT coalesce(sum({column}),0) FROM days"));
    let differences = sum("differences")?;
    let mut out = String::new();
    let text = |query: &str| -> rusqlite::Result<String> {
        Ok(db
            .query_row(query, [], |row| row.get::<_, Option<String>>(0))?
            .unwrap_or_else(|| "no event yet".to_owned()))
    };
    let reducer = text("SELECT reducer FROM state")?;
    writeln!(out, "Running: {}", if running { "yes" } else { "no" })?;
    writeln!(out, "Reducer: {reducer}")?;
    let span = text("SELECT min(day)||' to '||max(day) FROM days WHERE compared>0")?;
    writeln!(out, "Days compared: {days} ({span})")?;
    writeln!(
        out,
        "Events: {}, of which {} compared, {} recorded changes, {} failed in Python, {} refused by a gate",
        sum("events")?,
        sum("compared")?,
        sum("recorded")?,
        sum("failed")?,
        sum("refused")?
    )?;
    writeln!(out, "Differences: {differences}")?;
    writeln!(out, "Unrecorded changes: {}", sum("unrecorded")?)?;
    let waiting = number("SELECT count(*) FROM events WHERE differs OR unrecorded")?;
    writeln!(out, "Waiting for an event that may explain them: {waiting}")?;
    let lost = format!("FROM gaps WHERE why!='{}'", Gap::Reducer.word());
    let gaps = number(&format!("SELECT count(*) {lost}"))?;
    write!(out, "Gaps in the log: {gaps}")?;
    if gaps > 0 {
        let when = "strftime('%Y-%m-%dT%H:%M:%SZ',";
        let last = text(&format!(
            "SELECT {when}start,'unixepoch')||' to '||coalesce({when}until,'unixepoch'),'now')||', '||why
             {lost} ORDER BY number DESC LIMIT 1"
        ))?;
        write!(out, " (the last: {last})")?;
    }
    writeln!(out)?;
    for (what, column) in [
        ("a difference", "since"),
        ("an unrecorded change", "recorded"),
    ] {
        let since = text(&format!(
            "SELECT strftime('%Y-%m-%dT%H:%M:%SZ',{column},'unixepoch') FROM state"
        ))?;
        writeln!(out, "Without {what} since: {since}")?;
    }
    Ok(out)
}
