//! Every command writes and returns what Python's does: `commands.jsonl` holds what `scripts/probes/core_commands.py`
//! got from Python's.

mod common;

use common::*;
use meridian_core::owner::{Answer, Request};
use rusqlite::Connection;
use rusqlite::types::Value as Column;
use serde_json::{Map, Value, json};
use std::collections::BTreeSet;

/// The clock of the cases.
const NOW: f64 = 1000.0;

fn sorted(rows: &[Value]) -> Vec<Value> {
    let mut rows = rows.to_vec();
    rows.sort_by_cached_key(Value::to_string);
    rows
}

fn content(db: &Connection, tables: &[String]) -> Map<String, Value> {
    let rows = |table: &String| sorted(&all(db, &format!("SELECT * FROM {table}"))).into();
    tables
        .iter()
        .map(|table| (table.clone(), rows(table)))
        .collect()
}

fn fill(db: &mut Connection, tables: &[String], rows: &Value) {
    let change = db.transaction().unwrap();
    for table in tables {
        let sql = format!("DELETE FROM {table}");
        change.prepare_cached(&sql).unwrap().execute([]).unwrap();
    }
    for (table, rows) in rows.as_object().unwrap() {
        for row in rows.as_array().unwrap() {
            let row = row.as_array().unwrap();
            let values = row.iter().map(|value| match value {
                Value::Null => Column::Null,
                Value::String(text) => text.clone().into(),
                number if number.is_i64() => number.as_i64().unwrap().into(),
                number => number.as_f64().unwrap().into(),
            });
            let sql = format!(
                "INSERT INTO {table} VALUES ({})",
                vec!["?"; row.len()].join(",")
            );
            let mut insert = change.prepare_cached(&sql).unwrap();
            insert.execute(rusqlite::params_from_iter(values)).unwrap();
        }
    }
    change.commit().unwrap();
}

/// Run every fourth case. Returns how many runs that were.
fn check(part: usize) -> usize {
    let home = Home::new();
    let mut db = home.bridge();
    db.set_prepared_statement_cache_capacity(200);
    let tables = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'";
    let tables: Vec<String> = (all(&db, tables).iter())
        .map(|row| row[0].as_str().unwrap().to_owned())
        .collect();
    let mut core = home.owner();
    let (mut worlds, mut runs) = (Vec::new(), 0);
    for (place, line) in CASES.lines().enumerate().skip(1) {
        let mut line: Value = serde_json::from_str(line).unwrap();
        if line.get("world").is_some() {
            fill(&mut db, &tables, &line["rows"]);
            worlds.push((line["rows"].take(), content(&db, &tables)));
            continue;
        }
        if place % 4 != part {
            continue;
        }
        let outcomes = line["outcomes"].take();
        let request: Request = serde_json::from_value(line.clone()).unwrap();
        for outcome in outcomes.as_array().unwrap() {
            for number in outcome["worlds"].as_array().unwrap() {
                let (rows, before) = &worlds[number.as_u64().unwrap() as usize];
                fill(&mut db, &tables, rows);
                let done = core.request(&request, NOW).unwrap();
                assert_eq!(done, Answer::Done(outcome["result"].clone()), "{line}");
                let mut expected = before.clone();
                for (table, rows) in outcome["rows"].as_object().unwrap() {
                    expected[table] = sorted(rows.as_array().unwrap()).into();
                }
                let mut made = content(&db, &tables);
                // Like `core_turns`, Python writes it only once a core was here.
                (made["manager_settings"].as_array_mut().unwrap())
                    .retain(|row| !row[0].as_str().unwrap().starts_with("claude_turn:"));
                for table in &tables {
                    let what = format!("{table} of world {number} after {line}");
                    assert_eq!(made[table], expected[table], "{what}");
                }
                runs += 1;
            }
        }
    }
    runs
}

#[test]
fn every_command_does_what_pythons_does() {
    let runs: usize = std::thread::scope(|scope| {
        let parts = [0, 1, 2, 3].map(|part| scope.spawn(move || check(part)));
        parts.map(|part| part.join().unwrap()).iter().sum()
    });
    println!("{runs} runs");
    assert!(runs > 10_000, "{runs}");
}

/// Python's commands without a case stop `core_commands.py`; here are those that only the core has. `log_event` is one: it
/// changes none of Python's tables, and `Tests/test_core_log.py` compares what it writes.
#[test]
fn the_core_has_no_command_that_python_lacks() {
    let unknown = json!({"command": "?", "args": {}});
    let error = serde_json::from_value::<Request>(unknown).unwrap_err();
    // "unknown variant `?`, expected one of `register`, …"
    let error = error.to_string();
    let (_, names) = error.split_once("expected one of ").unwrap();
    let mine: BTreeSet<&str> = names
        .split(", ")
        .map(|name| name.trim_matches('`'))
        .collect();
    let cases: Vec<Value> = CASES
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    let pythons: BTreeSet<&str> = (cases.iter())
        .filter_map(|line| line["command"].as_str())
        .chain(["log_event"])
        .collect();
    assert_eq!(mine, pythons);
}

#[test]
fn a_command_that_is_not_known_or_not_whole_is_refused() {
    for request in [
        json!({"command": "forget", "args": {}}),
        json!({"command": "remove_terminal", "args": {}}),
        json!({"command": "remove_terminal", "args": {"key": "t-1", "bridge": null}}),
    ] {
        assert!(serde_json::from_value::<Request>(request).is_err());
    }
}
