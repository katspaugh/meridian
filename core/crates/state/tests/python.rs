//! The reducer gives the rows the Python bridge gives, for every case in `cases.jsonl`.
//! `scripts/probes/core_cases.py` writes that file by running the bridge, and CI fails when it is out of date.

use meridian_proto::{Line, Provider, Rows};
use meridian_state::reduce;
use serde_json::{Value, json};
use std::collections::BTreeMap;

const CASES: &str = include_str!("cases.jsonl");

/// "0-2,5" as 0, 1, 2, 5.
fn numbers(ranges: &str) -> impl Iterator<Item = usize> {
    ranges.split(',').flat_map(|range| {
        let (first, last) = range.split_once('-').unwrap_or((range, range));
        first.parse().unwrap()..=last.parse::<usize>().unwrap()
    })
}

#[test]
fn the_same_rows_as_python() {
    let (mut starts, mut differences) = (Vec::<Value>::new(), Vec::new());
    let (mut compared, mut refused) = (BTreeMap::<(String, String), usize>::new(), 0);
    for (number, text) in CASES.lines().enumerate() {
        let case: Value = serde_json::from_str(text).unwrap();
        if let Some(start) = case.get("start") {
            assert_eq!(start.as_u64(), Some(starts.len() as u64));
            starts.push(case["rows"].clone());
            continue;
        }
        let line = Line::parse(&case["line"].to_string()).unwrap();
        let name = ["hook_event_name", "hookEventName", "state"]
            .iter()
            .find_map(|key| line.event[key].as_str());
        let outcomes = case["outcomes"].as_array().unwrap();
        if outcomes.is_empty() {
            // A gate refused the call and nothing was read.
            assert!(
                line.decision
                    .as_ref()
                    .is_some_and(|decision| decision.output.is_some()),
                "line {}",
                number + 1
            );
            refused += 1;
        }
        for outcome in outcomes {
            for start in numbers(outcome["starts"].as_str().unwrap()) {
                let mut after = starts[start].clone();
                for (row, value) in outcome["changed"].as_object().unwrap() {
                    after[row] = value.clone();
                }
                let before: Rows = serde_json::from_value(starts[start].clone()).unwrap();
                let after: Rows = serde_json::from_value(after).unwrap();
                let ours = reduce(&before, &line);
                if ours != after {
                    differences.push(format!(
                        "cases.jsonl:{}, start {start}\n  event  {}\n  before {}\n  python {}\n  ours   {}",
                        number + 1, json!(line), json!(before), json!(after), json!(ours)
                    ));
                }
                *compared
                    .entry((format!("{:?}", line.provider), name.unwrap().to_owned()))
                    .or_default() += 1;
            }
        }
    }
    let shown: Vec<&str> = differences.iter().take(5).map(String::as_str).collect();
    assert!(
        differences.is_empty(),
        "{} differences, such as\n{}",
        differences.len(),
        shown.join("\n")
    );
    println!(
        "{} comparisons, {refused} refused calls: {compared:?}",
        compared.values().sum::<usize>()
    );
    // The file is not empty for any of them.
    let claude = [
        "SessionStart",
        "UserPromptSubmit",
        "PermissionRequest",
        "PermissionDenied",
        "PreToolUse",
        "Notification",
        "PostToolUse",
        "PostToolUseFailure",
        "Stop",
        "StopFailure",
        "SubagentStart",
        "SubagentStop",
        "Interrupt",
        "PreCompact",
    ];
    let agy = [
        "SessionStart",
        "PreInvocation",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "Other",
    ];
    let opencode = ["Working", "Needs you", "Ready", "Review", "Offline"];
    let expected = claude
        .map(|name| (Provider::Claude, name))
        .into_iter()
        .chain(agy.map(|name| (Provider::Agy, name)))
        .chain(opencode.map(|name| (Provider::OpenCode, name)));
    for (provider, name) in expected {
        let count = compared
            .get(&(format!("{provider:?}"), name.to_owned()))
            .copied()
            .unwrap_or(0);
        assert!(
            count >= 100,
            "only {count} comparisons for {provider:?} {name}"
        );
    }
    assert!(refused > 0);
}
