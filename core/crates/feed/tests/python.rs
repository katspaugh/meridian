//! The feed makes the rows that the Python bridge builds, for every workstream in `cases.jsonl`.
//! `scripts/probes/feed_cases.py` writes that file by running the bridge, and CI fails when it is out of date.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::time::{Duration, UNIX_EPOCH};

use meridian_feed::{Merger, tables};
use rusqlite::{Connection, params_from_iter, types};
use serde_json::value::to_raw_value;
use serde_json::{Value, json};

const CASES: &str = include_str!("cases.jsonl");

struct Home(PathBuf);

impl Home {
    fn new(name: &str) -> Home {
        let path =
            std::env::temp_dir().join(format!("meridian-feed-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        Home(path.canonicalize().unwrap())
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn database(schema: &Value, tables: &Value) -> Connection {
    let db = Connection::open_in_memory().unwrap();
    db.pragma_update(None, "user_version", 4).unwrap();
    for table in schema.as_array().unwrap() {
        db.execute(table.as_str().unwrap(), []).unwrap();
    }
    for (table, rows) in tables.as_object().unwrap() {
        for row in rows.as_array().unwrap() {
            let values: Vec<types::Value> = (row.as_array().unwrap().iter())
                .map(|value| match value {
                    Value::Null => types::Value::Null,
                    Value::String(text) => text.clone().into(),
                    number => number.as_f64().unwrap().into(),
                })
                .collect();
            let marks = vec!["?"; values.len()].join(",");
            let sql = format!("INSERT INTO {table} VALUES ({marks})");
            db.execute(&sql, params_from_iter(values)).unwrap();
        }
    }
    db
}

fn id(row: &Value) -> String {
    row["id"].as_str().unwrap().to_owned()
}

/// Rows as a bridge sends them.
fn send(merger: &mut Merger, rows: &Value) {
    let rows = rows.as_array().unwrap();
    let text = rows.iter().map(|row| to_raw_value(row).unwrap());
    merger
        .rows(rows.iter().map(id).collect(), text.collect())
        .unwrap();
}

/// What the app has after the rows that changed.
fn take(merger: &mut Merger, app: &mut BTreeMap<String, Value>) -> usize {
    let changed = merger.changed();
    for row in &changed {
        let mut row: Value = serde_json::from_str(row.get()).unwrap();
        tidy(&mut row);
        app.insert(id(&row), row);
    }
    changed.len()
}

/// Subagents in the order of the cases, and without a path that says nothing.
fn tidy(row: &mut Value) {
    let sort = |agents: &mut Value| {
        let agents = agents.as_array_mut().unwrap();
        for agent in agents.iter_mut() {
            if agent.get("path") == Some(&Value::Null) {
                agent.as_object_mut().unwrap().remove("path");
            }
        }
        agents.sort_by_key(|agent| (agent["terminalID"].to_string(), agent["id"].to_string()));
    };
    sort(&mut row["agents"]);
    for terminal in row["terminals"].as_array_mut().unwrap() {
        sort(&mut terminal["agents"]);
    }
}

fn compare(
    when: &str,
    app: &BTreeMap<String, Value>,
    rows: &Value,
    tables: &Value,
    differences: &mut Vec<String>,
) {
    for python in rows.as_array().unwrap() {
        let mut python = python.clone();
        tidy(&mut python);
        let ours = &app[&id(&python)];
        if *ours != python {
            let terminals = python["terminals"].as_array().unwrap();
            let said: Vec<String> = (tables.as_object().unwrap().iter())
                .flat_map(|(table, rows)| {
                    rows.as_array().unwrap().iter().map(move |row| (table, row))
                })
                .filter(|(_, row)| terminals.iter().any(|terminal| terminal["id"] == row[0]))
                .map(|(table, row)| format!("{table} {row}"))
                .collect();
            differences.push(format!(
                "{when}\n  tables {}\n  python {python}\n  ours   {ours}",
                said.join(", ")
            ));
        }
    }
}

#[test]
fn the_same_rows_as_python() {
    let (mut differences, mut compared) = (Vec::new(), 0);
    for text in CASES.lines() {
        let name = id(&json!({"id": serde_json::from_str::<Value>(text).unwrap()["group"]}));
        let home = Home::new(&name);
        let case: Value =
            serde_json::from_str(&text.replace("$HOME", home.0.to_str().unwrap())).unwrap();
        let written = UNIX_EPOCH + Duration::from_secs(case["written"].as_u64().unwrap());
        for (path, content) in case["files"].as_object().unwrap() {
            let path = home.0.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, content.as_str().unwrap()).unwrap();
            let file = File::options().write(true).open(&path).unwrap();
            file.set_modified(written).unwrap();
        }
        let [before, after] = [0, 1].map(|turn| &case["turns"][turn]);
        let read =
            |turn: &Value| tables::read(&database(&case["schema"], &turn["tables"])).unwrap();
        let (mut merger, mut app) = (Merger::new(&home.0), BTreeMap::new());

        // The bridge's rows as they are: nothing may change in them.
        merger.tables(read(before));
        send(&mut merger, &before["rows"]);
        take(&mut merger, &mut app);
        compare(
            "the same tables",
            &app,
            &before["rows"],
            &before["tables"],
            &mut differences,
        );

        // The tables change, and the bridge has not looked yet.
        merger.tables(read(after));
        take(&mut merger, &mut app);
        compare(
            "the tables changed",
            &app,
            &after["rows"],
            &after["tables"],
            &mut differences,
        );

        // Then come rows that it built before the change: the app gets nothing old, and nothing twice.
        send(&mut merger, &before["rows"]);
        assert_eq!(take(&mut merger, &mut app), 0, "{name}: a late row");
        send(&mut merger, &after["rows"]);
        assert_eq!(
            take(&mut merger, &mut app),
            0,
            "{name}: the bridge's new row"
        );

        // A database of another version: the bridge's rows, unchanged.
        merger.tables(None);
        send(&mut merger, &before["rows"]);
        take(&mut merger, &mut app);
        compare(
            "no tables",
            &app,
            &before["rows"],
            &before["tables"],
            &mut differences,
        );
        compared += app.len();
    }
    assert!(compared > 500, "only {compared} workstreams");
    assert!(
        differences.is_empty(),
        "{} differences, such as\n{}",
        differences.len(),
        differences[..differences.len().min(4)].join("\n")
    );
}

/// The bridge's other fields come through as they were written, and a row that is not as expected as a whole.
#[test]
fn everything_else_stays_as_it_was_written() {
    let home = Home::new("other");
    let mut merger = Merger::new(&home.0);
    let row = r#"{"id":"a","state":"Ready","detail":"","terminals":[],"agents":[],"big":1.10,"half":"\ud83d"}"#;
    let odd = r#"{"id":"b","terminals":"none"}"#;
    let raw = |text: &str| serde_json::from_str(text).unwrap();
    merger
        .rows(vec!["a".into(), "b".into()], vec![raw(row), raw(odd)])
        .unwrap();
    merger.tables(Some(tables::Tables::new()));
    let sent: Vec<String> = merger
        .changed()
        .iter()
        .map(|row| row.get().to_owned())
        .collect();
    assert!(sent[0].contains(r#""big":1.10,"#) && sent[0].contains(r#""half":"\ud83d""#));
    assert!(sent[0].contains("Add a terminal to continue this workstream."));
    assert_eq!(sent[1], odd);
    // A row that the bridge no longer lists is forgotten, and comes back as a new one.
    merger.rows(vec!["b".into()], Vec::new()).unwrap();
    assert!(merger.changed().is_empty());
    merger
        .rows(vec!["a".into(), "b".into()], vec![raw(row)])
        .unwrap();
    assert_eq!(merger.changed().len(), 1);
}

/// It never writes, sees a write by its next look, keeps no transaction open, and knows no other version's tables.
#[test]
fn a_look_only_reads() {
    use tables::{Look, Looker};
    let home = Home::new("look");
    let path = home.0.join("activity.sqlite");
    let case: Value = serde_json::from_str(CASES.lines().next().unwrap()).unwrap();
    let mut looker = Looker::new(&home.0);
    assert!(matches!(looker.look(), Look::Same)); // Nothing there yet, and nothing made.
    assert!(!Path::exists(&path));
    let mut db = Connection::open(&path).unwrap();
    db.pragma_update(None, "journal_mode", "WAL").unwrap();
    for table in case["schema"].as_array().unwrap() {
        db.execute(table.as_str().unwrap(), []).unwrap();
    }
    db.pragma_update(None, "user_version", 3).unwrap();
    let state = |looker: &mut Looker| match looker.look() {
        Look::New(Some(tables)) => tables
            .get("t")
            .and_then(|facts| Some(facts.activity.as_ref()?.state.clone())),
        Look::New(None) => Some("unknown".into()),
        Look::Same => Some("same".into()),
    };
    assert_eq!(state(&mut looker), None);
    assert_eq!(state(&mut looker).unwrap(), "same");
    db.execute(
        "INSERT INTO activity VALUES ('t','s','Working','',NULL)",
        [],
    )
    .unwrap();
    assert_eq!(state(&mut looker).unwrap(), "Working");
    // What is not committed is not seen, and holds up nobody.
    let change = db.transaction().unwrap();
    change
        .execute("UPDATE activity SET state='Ready'", [])
        .unwrap();
    assert_eq!(state(&mut looker).unwrap(), "same");
    change.commit().unwrap();
    assert_eq!(state(&mut looker).unwrap(), "Ready");
    // With a reader in it, the log could not be emptied.
    let busy: i64 = db
        .query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |row| row.get(0))
        .unwrap();
    assert_eq!(busy, 0);
    db.pragma_update(None, "user_version", 5).unwrap();
    assert_eq!(state(&mut looker).unwrap(), "unknown");
}
