//! Replays event logs through the owner: `owner_replay HOME FILE…`. HOME is an empty folder with a database of version
//! 3 that Python made and `activity-owner` saying `core`.
//!
//! Each line is applied as `meridian hook` would send it, to the rows of the line before it. Where the log's own `before`
//! is another, those rows are written first, as another writer would. Reported are counts, and for a difference the
//! terminal, the event's name and the fields: no text of an event.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use meridian_core::Result;
use meridian_core::owner::{Answer, Owner};
use meridian_proto::{Line, Provider, Rows};
use meridian_state::compare;
use rusqlite::{Connection, params};

fn fields(one: &Rows, other: &Rows) -> Vec<&'static str> {
    let (one, other) = (compare::texts(one), compare::texts(other));
    (0..compare::FIELDS.len())
        .filter(|&field| !compare::same(&one[field], &other[field]))
        .map(|field| compare::FIELDS[field])
        .collect()
}

fn write(db: &mut Connection, line: &Line, rows: &Rows) -> Result<()> {
    let (key, change) = (&line.terminal, db.transaction()?);
    for table in ["activity", "activity_reasons"] {
        change.execute(&format!("DELETE FROM {table} WHERE id=?1"), [key])?;
    }
    change.execute("DELETE FROM manager_tools WHERE terminal=?1", [key])?;
    if let Some(row) = &rows.activity {
        change.execute(
            "INSERT INTO activity VALUES (?1,?2,?3,?4,?5)",
            params![
                key,
                row.session,
                row.state.word(),
                row.detail,
                row.transcript
            ],
        )?;
    }
    if let Some((detail, reason)) = &rows.reason {
        change.execute(
            "INSERT INTO activity_reasons VALUES (?1,?2,?3)",
            [key, detail, reason.word()],
        )?;
    }
    if let Some((session, phrase)) = &rows.tool {
        change.execute(
            "INSERT INTO manager_tools VALUES (?1,?2,?3,0)",
            [key, session, phrase],
        )?;
    }
    if let Some((session, agent)) = compare::subagent(line) {
        change.execute(
            "DELETE FROM agents WHERE stream=?1 AND session IS ?2 AND agent=?3",
            params![key, session, agent],
        )?;
        if let Some(row) = &rows.agent {
            change.execute(
                "INSERT INTO agents VALUES (?1,?2,?3,?4,?5,?6,?7)",
                params![
                    key,
                    session,
                    agent,
                    row.role,
                    row.state.word(),
                    row.path,
                    row.result
                ],
            )?;
        }
    }
    change.commit()?;
    Ok(())
}

fn main() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let home = args.next().ok_or("Use owner_replay HOME FILE….")?;
    let home = Path::new(&home);
    let mut core = Owner::open(home, 0.0)?;
    let mut db = Connection::open(home.join("activity.sqlite"))?;
    let mut counts = BTreeMap::<&str, usize>::new();
    let mut names = BTreeMap::<String, usize>::new();
    // When each terminal's newest turn began.
    let mut turns = BTreeMap::<String, f64>::new();
    let mut count = |what| *counts.entry(what).or_default() += 1;
    let mut number = 0;
    for file in args {
        for text in fs::read_to_string(file)?.lines() {
            number += 1;
            count("lines");
            let Ok(line) = Line::parse(text) else {
                count("not a line");
                continue;
            };
            *names
                .entry(format!("{:?} {}", line.provider, compare::name(&line)))
                .or_default() += 1;
            let (Some(before), Some(after)) = (&line.before, &line.after) else {
                count("refused by a gate, without rows");
                continue;
            };
            if line.failed.is_some() {
                count("failed in Python, not compared");
                continue;
            }
            let about = compare::subagent(&line);
            if !fields(&core.rows(&line.terminal, about.clone())?, before).is_empty() {
                count("another writer's rows came first");
                write(&mut db, &line, before)?;
            }
            // Twice, as from the socket and then from the spool.
            for spooled in [false, true] {
                let done = core.event(&number.to_string(), &line, spooled, line.time)?;
                assert_eq!(done, Answer::Done(serde_json::Value::Null));
            }
            let made = core.rows(&line.terminal, about)?;
            let late = line.provider != Provider::Meridian
                && turns
                    .get(&line.terminal)
                    .is_some_and(|&began| began > line.time);
            let differs = fields(&made, after);
            if differs.is_empty() {
                count(if late { "late, the same" } else { "the same" });
            } else if late {
                count("late, left alone by the core and written by Python");
            } else {
                count("different");
                let (terminal, name) = (compare::terminal(&line.terminal), compare::name(&line));
                println!("{number} {terminal} {name}: {}", differs.join(", "));
            }
            let starts = compare::name(&line) == "UserPromptSubmit"
                || compare::name(&line) == "PreInvocation"
                    && line.event.get("invocationNum") == Some(&0.into());
            let own = (after.activity.as_ref()).is_some_and(|row| row.session == line.session);
            if starts && own && compare::subagent(&line).is_none() {
                let began = turns.entry(line.terminal.clone()).or_default();
                *began = began.max(line.time);
            }
        }
    }
    println!("{counts:#?}\n{names:#?}");
    Ok(())
}
