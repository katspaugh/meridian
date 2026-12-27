//! What each workstream's pipeline has done, and the scores made from it.
//!
//! Tables: `pipeline_runs`, `pipeline_docs`, `pipeline_scans`, `pipeline_closed` and `pr_merges`, which nothing else
//! writes, and the settings `github_login` and `github_login_time`. Python still creates the tables.

use std::path::Path;

use meridian_common::{Error, Result, database};
use rusqlite::Connection;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};

mod model;
mod run;
mod scores;
mod text;
mod tracker;
mod view;

pub use text::timestamp;

pub fn call(home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    let with = |run: &dyn Fn(&Connection) -> Result<Value>| database(home).and_then(|db| run(&db));
    let input = &input;
    Some(match command {
        // The rules alone, which need no data folder.
        "model" => model::call(input),
        "timestamps" => read(&input["texts"]).map(|texts: Vec<Value>| {
            let time = |text: &Value| text::timestamp(text.as_str().unwrap_or_default());
            texts.iter().map(time).collect()
        }),
        "outcomes" => read(&input["rounds"]).map(|rounds: Vec<Vec<String>>| {
            rounds
                .iter()
                .map(|round| json!(scores::outcome(round)))
                .collect()
        }),
        "references" => Ok(json!(scores::references(&input["issues"]))),
        "load" => with(&|db| Ok(json!(tracker::load(db, text(input, "stream")?)?))),
        "reset" => with(&|db| Ok(json!(tracker::reset(db, text(input, "stream")?)?))),
        "tool" => with(&|db| Ok(json!(tracker::tool(db, input)?))),
        "command" => with(&|db| {
            let (command, output) = (text(input, "command")?, text(input, "output")?);
            Ok(json!(tracker::command(
                db,
                text(input, "key")?,
                command,
                output,
                now(input)?
            )?))
        }),
        "poll" => with(&|db| tracker::poll_all(db, input)),
        "snapshots" => with(&|db| tracker::snapshots(db, input)),
        "login-is-due" => with(&|db| Ok(json!(scores::login_is_due(db, now(input)?)?))),
        "record" => with(&|db| Ok(json!(scores::record(db, input, now(input)?)?))),
        "merge" => with(&|db| {
            let (stream, url, author) = (
                text(input, "stream")?,
                text(input, "url")?,
                text(input, "author")?,
            );
            let merged_at = read(&input["merged_at"])?;
            Ok(json!(scores::record_merge(
                db, stream, url, author, merged_at
            )?))
        }),
        "merged" => with(&|db| {
            let (since, exclude) = (read(&input["since"])?, read(&input["exclude"])?);
            Ok(json!(scores::merged_streams(
                db,
                since,
                text(input, "viewer")?,
                &exclude
            )?))
        }),
        "summary" => with(&|db| scores::summary(db, input, now(input)?)),
        _ => return None,
    })
}

fn text<'a>(input: &'a Value, name: &str) -> Result<&'a str> {
    let text = input[name].as_str();
    text.ok_or_else(|| Error::from(format!("Expected {name} as text.")))
}

/// The caller's clock, in epoch seconds.
fn now(input: &Value) -> Result<f64> {
    read(&input["now"])
}

fn read<T: DeserializeOwned>(value: &Value) -> Result<T> {
    Ok(T::deserialize(value)?)
}
