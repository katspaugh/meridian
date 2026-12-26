//! Project rules that apply to some tool calls or files only.
//!
//! An agent gets each rule once per session, when a tool call triggers it or when it hands its work off. The caller
//! gives the text of the rules file, so that a project without scoped rules needs no call.

use std::path::Path;

use meridian_common::{Error, Result, database};
use serde_json::{Value, json};

mod matching;
pub mod paths;
mod re;
mod rule;
pub mod unicode;
mod uses;

use rule::{Phase, Rule};
use uses::Session;

const TOUCHED: &str =
    "Project standing rules saved by the owner that apply to what you are doing now:\n";
const HANDOFF: &str = "Before this handoff, check the owner's project standing rules for finished work. Do what is \
     missing, then send your complete final reply again, with its meridian-review comment:\n";

pub fn call(home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    Some(match command {
        "normalize" => Rule::read(&input["rule"]).map(|rule| rule.json()),
        "join" => Rule::read(&input["rule"]).map(|rule| json!(rule.join())),
        "split" => text(&input, "section").map(|section| Rule::split(section).json()),
        "parse" => {
            text(&input, "text").map(|text| rule::parse(text).iter().map(Rule::json).collect())
        }
        "document" => {
            text(&input, "text").map(|text| json!(rule::document(text, input["scoped"] == true)))
        }
        "matches" => matches(&input),
        "tool" => tool(home, &input),
        "handoff" => handoff(home, &input),
        "queued" => queued(home, &input),
        "delivered" => session(&input).and_then(|session| {
            uses::delivered(&database(home)?, &session)?;
            Ok(Value::Null)
        }),
        "forget" => session(&input).and_then(|session| {
            uses::forget(home, &session)?;
            Ok(Value::Null)
        }),
        _ => return None,
    })
}

fn text<'a>(input: &'a Value, name: &str) -> Result<&'a str> {
    input[name]
        .as_str()
        .ok_or_else(|| Error::from(format!("Expected {name} as text.")))
}

fn session(input: &Value) -> Result<Session<'_>> {
    Ok(Session {
        terminal: text(input, "terminal")?,
        id: text(input, "session")?,
    })
}

/// Python's `not value`.
fn falsy(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::Bool(flag) => !flag,
        Value::Number(number) => number.as_f64() == Some(0.0),
        Value::String(text) => text.is_empty(),
        Value::Array(items) => items.is_empty(),
        Value::Object(fields) => fields.is_empty(),
    }
}

fn folders(input: &Value) -> Vec<String> {
    let folders = input["folders"].as_array().into_iter().flatten();
    folders
        .filter_map(Value::as_str)
        .filter(|folder| !folder.is_empty())
        .map(str::to_owned)
        .collect()
}

fn matches(input: &Value) -> Result<Value> {
    let rule = Rule::read(&input["rule"])?;
    Ok(json!(matching::matches(
        &rule,
        &input["input"],
        &folders(input)
    )))
}

/// The text of the rules a tool call triggers for the first time in a session, or "".
fn tool(home: &Path, input: &Value) -> Result<Value> {
    let session = session(input)?;
    let rules = rule::parse(text(input, "text")?);
    let found = matching::triggered(&rules, &input["input"], &folders(input));
    if found.is_empty() {
        return Ok(json!(""));
    }
    let given = uses::claim(
        &mut database(home)?,
        &session,
        &found,
        input["queue"] == true,
    )?;
    Ok(json!(rule::message(
        TOUCHED,
        given.iter().map(String::as_str)
    )))
}

/// The text of the handoff rules a session has not had, or "". Queued ones come back with every handoff until they are
/// `delivered`.
fn handoff(home: &Path, input: &Value) -> Result<Value> {
    let session = session(input)?;
    let rules = rule::parse(text(input, "text")?);
    let waits = |rule: &&Rule| {
        rule.scope
            .as_ref()
            .is_some_and(|scope| scope.phase == Phase::Handoff)
    };
    let found: Vec<&Rule> = rules.iter().filter(waits).collect();
    let queue = input["queue"] == true;
    let mut db = database(home)?;
    let given = uses::claim(&mut db, &session, &found, queue)?;
    Ok(json!(match queue {
        true => uses::waiting(&db, &session, HANDOFF)?,
        false => rule::message(HANDOFF, given.iter().map(String::as_str)),
    }))
}

/// The text of the rules that matched since the last call, for agents whose tool hooks cannot add context.
fn queued(home: &Path, input: &Value) -> Result<Value> {
    let session = session(input)?;
    let mut db = database(home)?;
    let read = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    let text = uses::waiting(&read, &session, TOUCHED)?;
    uses::delivered(&read, &session)?;
    read.commit()?;
    Ok(json!(text))
}
