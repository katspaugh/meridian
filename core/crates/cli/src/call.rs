//! `meridian call GROUP COMMAND`: the commands that moved out of Python. The arguments are a JSON object on stdin and
//! the answer is JSON on stdout. A failure is one line on stderr, for the owner, and exit status 1.

use std::io::{self, Read, Write};
use std::path::Path;

use meridian_common::Result;
use serde_json::{Value, json};

/// A group's commands. `None`: it has no such command.
type Group = fn(home: &Path, command: &str, input: Value) -> Option<Result<Value>>;

/// One line for each group, in alphabetical order.
fn group(name: &str) -> Option<Group> {
    Some(match name {
        "checkpoints" => meridian_checkpoints::call,
        "core" => core,
        "effects" => meridian_effects::call,
        "pipelines" => meridian_pipelines::call,
        "rules" => meridian_rules::call,
        "upkeep" => meridian_upkeep::call,
        "worktrees" => meridian_worktrees::call,
        _ => return None,
    })
}

pub fn run(home: &Path, name: &str, command: &str) -> Result<()> {
    let mut stdin = Vec::new();
    io::stdin().lock().read_to_end(&mut stdin)?;
    let input = serde_json::from_slice(&stdin)?;
    let answer = group(name)
        .and_then(|group| group(home, command, input))
        .ok_or_else(|| format!("meridian has no command {name} {command}."))??;
    let mut stdout = io::stdout().lock();
    serde_json::to_writer(&mut stdout, &answer)?;
    Ok(stdout.write_all(b"\n")?)
}

fn core(home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    match command {
        "version" => Some(Ok(json!({"call": 1}))),
        // One request of the socket's, for a caller that found nobody there.
        "request" => Some(
            meridian_core::server::once(home, &input.to_string()).and_then(|answer| {
                answer.ok_or_else(|| "a core already runs for this home".into())
            }),
        ),
        _ => None,
    }
}
