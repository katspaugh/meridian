//! What the shadow makes of an event log: which values it explains, what it counts, and what it does when lines are
//! missing.

mod common;

use common::*;
use meridian_core::shadow::Shadow;
use meridian_core::store::{Gap, HOLD};
use meridian_proto::{Activity, Agent, Line, Provider, Reason, Rows, State};
use meridian_state::reduce;
use serde_json::{Value, json};
use std::fs;

#[test]
fn the_same_rows_are_no_difference() {
    let home = judged(&[prompt(1.0), tool(5.0, "a.md", None, "a.md")]);
    let status = home.status();
    assert!(
        status.contains("Days compared: 1 (2026-01-02 to 2026-01-02)\n")
            && status.contains("Events: 2, of which 2 compared, 0 recorded")
            && status.contains("Gaps in the log: 0\n")
            && status.contains("Without a difference since: 2026-01-02T00:00:01Z\n"),
        "{status}"
    );
    assert_eq!((home.found(), home.log()), ([0, 0, 0], String::new()));
}

#[test]
fn a_mistake_goes_on_until_an_event_writes_the_value() {
    // Python's row says Review after a prompt. The tool call does not write the state, so the shadow still has Working.
    let review = shown(("Review", "Other."));
    let mut first = prompt(1.0);
    first["after"]["activity"] = review.clone();
    let mut second = tool(5.0, "a.md", None, "a.md");
    for side in ["before", "after"] {
        second[side]["activity"] = review.clone();
    }
    let mut third = prompt(9.0);
    third["before"] = second["after"].clone();
    let last = tool(20.0, "b.md", None, "b.md");
    let home = judged(&[first, second, third, last]);
    assert_eq!(home.found(), [2, 0, 0], "{}", home.log());
    assert_eq!(
        home.log(),
        "2026-01-02T00:00:02.000Z t-1 UserPromptSubmit: state, detail\n\
         2026-01-02T00:00:06.000Z t-1 PreToolUse: state, detail\n"
    );
    assert!(
        home.status()
            .contains("Without a difference since: 2026-01-02T00:00:06Z\n")
    );
}

#[test]
fn a_change_that_left_no_line_is_counted_apart_and_once() {
    let gone = shown(("Offline", WORKING.1));
    let moved = |mut line: Value| {
        for side in ["before", "after"] {
            line[side]["activity"] = gone.clone();
        }
        line
    };
    let lines = [
        prompt(1.0),
        moved(tool(5.0, "a.md", None, "a.md")),
        moved(tool(9.0, "b.md", Some("a.md"), "b.md")),
    ];
    let home = judged(&lines);
    assert_eq!(home.found(), [0, 1, 0]);
    assert_eq!(
        home.log(),
        "2026-01-02T00:00:06.000Z t-1 PreToolUse: unrecorded state\n"
    );
    let status = home.status();
    assert!(
        status.contains("Without a difference since: 2026-01-02T00:00:01Z\n")
            && status.contains("Without an unrecorded change since: 2026-01-02T00:00:06Z\n"),
        "{status}"
    );
}

#[test]
fn a_recorded_change_is_taken_and_what_it_found_is_compared() {
    let gone = rows(shown(("Offline", "Ended.")), json!(null));
    let mut next = tool(9.0, "a.md", None, "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = gone["activity"].clone();
    }
    let known = rows(shown(WORKING), json!(null));
    let home = judged(&[
        prompt(1.0),
        change(5.0, known.clone(), gone.clone()),
        next.clone(),
    ]);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    assert!(home.status().contains("2 compared, 1 recorded changes"));
    // The tool's line changed before it, and it does not write that.
    let with_tool = |rows: &Value| {
        let mut rows = rows.clone();
        rows["tool"] = json!(["s", "Reading z.md"]);
        rows
    };
    next["before"]["tool"] = json!(["s", "Reading z.md"]);
    let home = judged(&[
        prompt(1.0),
        change(5.0, with_tool(&known), with_tool(&gone)),
        next,
    ]);
    assert_eq!(home.found(), [0, 1, 0]);
    assert!(home.log().ends_with("open-terminal: unrecorded tool\n"));
}

#[test]
fn a_change_beside_a_hook_explains_what_it_changed() {
    // The Manager starts a review while a tool call's hook runs, from 5 to 8.
    let review = shown(("Review", "The Manager is reviewing."));
    let busy = |tool: Value| rows(shown(WORKING), tool);
    let done = |tool: Value| rows(review.clone(), tool);
    let phrase = json!(["s", "Reading a.md"]);
    let hook = |before: &Value, after: &Value| {
        let mut line = tool(5.0, "a.md", None, "a.md");
        (line["seconds"], line["before"]) = (json!(3.0), before.clone());
        line["after"] = after.clone();
        line
    };
    let change = |at: f64, before: &Value, after: &Value| {
        let mut line = change(at, before.clone(), after.clone());
        line["seconds"] = json!(0.5);
        line
    };
    let nothing = json!(null);
    for (case, hook, change) in [
        (
            "the change was first",
            hook(&busy(nothing.clone()), &done(phrase.clone())),
            change(6.0, &busy(nothing.clone()), &done(nothing.clone())),
        ),
        (
            "the hook was first",
            hook(&busy(nothing.clone()), &done(phrase.clone())),
            change(6.0, &busy(phrase.clone()), &done(phrase.clone())),
        ),
        (
            "the hook began with the change",
            hook(&done(nothing.clone()), &done(phrase.clone())),
            change(5.0, &busy(nothing.clone()), &done(nothing.clone())),
        ),
        (
            "the hook ended before the change was written",
            hook(&busy(nothing.clone()), &busy(phrase.clone())),
            change(7.8, &busy(phrase.clone()), &done(phrase.clone())),
        ),
        (
            "the hook wrote and ended after the change was written",
            hook(&done(nothing.clone()), &done(phrase.clone())),
            change(7.8, &busy(nothing.clone()), &done(nothing.clone())),
        ),
    ] {
        let mut next = tool(3_000.0, "b.md", Some("a.md"), "b.md");
        for side in ["before", "after"] {
            next[side]["activity"] = review.clone();
        }
        for lines in [[&hook, &change], [&change, &hook]] {
            let home = Home::new();
            let mut shadow = home.open();
            home.add(DAY, &text(&[prompt(1.0), lines[0].clone()]));
            read(&mut shadow, START + 8.0);
            home.add(DAY, &text(&[lines[1].clone()]));
            read(&mut shadow, START + 9.0);
            assert_eq!(home.found(), [0, 0, 0], "{case}: {}", home.log());
            read(&mut shadow, START + 2_900.0);
            home.add(DAY, &text(std::slice::from_ref(&next)));
            read(&mut shadow, START + 9_000.0);
            assert_eq!(home.found(), [0, 0, 0], "{case}: {}", home.log());
        }
    }
    // Over before the hook began, it explains nothing.
    let early = change(3.0, &busy(nothing.clone()), &done(nothing.clone()));
    let wrong = hook(&busy(nothing.clone()), &done(phrase.clone()));
    let home = judged(&[prompt(1.0), early, wrong]);
    assert_eq!(home.found(), [1, 1, 0], "{}", home.log());
}

#[test]
fn the_time_of_changes_gives_their_order() {
    // Three processes change the terminal one after the other. Each writes its line when it comes to it.
    let state = |name: &str| rows(shown((name, "Changed.")), json!(null));
    let change = |at: f64, seconds: f64, before: &str, after: &str| {
        let mut line = change(at, state(before), state(after));
        line["seconds"] = json!(seconds);
        line
    };
    let start = change(1.0, 0.1, "Working", "Working");
    let one = change(5.0, 0.5, "Working", "Review");
    let two = change(5.1, 0.1, "Review", "Offline");
    let three = change(5.15, 0.2, "Offline", "Ready");
    let mut next = tool(3_000.0, "a.md", None, "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = shown(("Ready", "Changed."));
    }
    for order in [
        [&one, &two, &three],
        [&two, &one, &three],
        [&three, &two, &one],
        [&two, &three, &one],
    ] {
        let home = Home::new();
        let mut shadow = home.open();
        home.add(
            DAY,
            &text(&[&start, order[0], order[1], order[2]].map(Value::clone)),
        );
        read(&mut shadow, START + 8.0);
        assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
        let snapshot = shadow.store.snapshot().unwrap();
        assert_eq!(
            snapshot[0].rows.activity.as_ref().unwrap().state,
            State::Ready
        );
        read(&mut shadow, START + 2_900.0);
        home.add(DAY, &text(std::slice::from_ref(&next)));
        read(&mut shadow, START + 9_000.0);
        assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    }
    // A change cannot have found what a later one wrote.
    let odd = change(5.0, 0.5, "Offline", "Review");
    let last = change(5.1, 0.1, "Review", "Offline");
    let home = judged(&[start, odd, last]);
    assert_eq!(home.found(), [0, 1, 0], "{}", home.log());
}

#[test]
fn a_change_beside_a_wrong_hook_does_not_hide_it() {
    let shown_by = |state: &Value, tool: Value| rows(state.clone(), tool);
    let (busy, odd) = (shown(WORKING), shown(("Ready", "Wrong.")));
    let phrase = json!(["s", "Reading a.md"]);
    // The hook leaves a wrong state. The change clears the tool's line, before or after that.
    let mut hook = tool(5.0, "a.md", Some("z.md"), "a.md");
    hook["seconds"] = json!(3.0);
    let old = json!(["s", "Reading z.md"]);
    let first = change(
        6.0,
        shown_by(&busy, old.clone()),
        shown_by(&busy, json!(null)),
    );
    let last = change(
        6.0,
        shown_by(&odd, phrase.clone()),
        shown_by(&odd, json!(null)),
    );
    let mut before = tool(2.0, "z.md", None, "z.md");
    before["seconds"] = json!(0.5);
    for (change, tool) in [(first, phrase), (last, json!(null))] {
        hook["after"] = shown_by(&odd, tool);
        for lines in [[&hook, &change], [&change, &hook]] {
            let lines = [&prompt(1.0), &before, lines[0], lines[1]].map(Value::clone);
            let home = judged(&lines);
            assert_eq!(home.found(), [1, 0, 0], "{}", home.log());
            assert!(home.log().ends_with("PreToolUse: state, detail\n"));
        }
    }
}

#[test]
fn a_recorded_change_ends_a_mistake() {
    let review = shown(("Review", "Other."));
    let mut first = prompt(1.0);
    first["after"]["activity"] = review.clone();
    let with = |tool: Value| rows(review.clone(), tool);
    let recorded = change(5.0, with(json!(null)), with(json!(["s", "Reading z.md"])));
    let mut next = tool(9.0, "a.md", Some("z.md"), "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = review.clone();
    }
    // The prompt's own and what the change found of it, but not the call after that.
    let home = judged(&[first, recorded, next]);
    assert_eq!(home.found(), [2, 0, 0], "{}", home.log());
}

#[test]
fn events_at_the_same_time_explain_each_other() {
    // As in the log: by their ends. The long one read the rows first and ended last.
    let long = |file: &str, after: &str| {
        let mut line = tool(5.0, file, None, after);
        line["seconds"] = json!(300.0);
        line
    };
    let short = tool(6.0, "b.md", Some("a.md"), "b.md");
    let home = judged(&[prompt(1.0), short.clone(), long("a.md", "b.md")]);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    // A value that neither wrote.
    let home = judged(&[prompt(1.0), short, long("a.md", "c.md")]);
    assert_eq!(home.found(), [1, 0, 0], "{}", home.log());
    // One after the other, nothing explains it.
    let home = judged(&[
        prompt(1.0),
        tool(5.0, "a.md", None, "b.md"),
        tool(9.0, "b.md", Some("b.md"), "b.md"),
    ]);
    assert_eq!(home.found(), [1, 0, 0], "{}", home.log());
}

#[test]
fn two_wrong_events_do_not_explain_each_other() {
    let home = judged(&[
        prompt(1.0),
        tool(5.0, "a.md", None, "c.md"),
        tool(5.5, "b.md", None, "c.md"),
    ]);
    assert_eq!(home.found()[0], 2, "{}", home.log());
}

#[test]
fn a_value_waits_for_the_event_that_explains_it() {
    let home = Home::new();
    let mut shadow = home.open();
    let mut long = tool(5.0, "a.md", None, "b.md");
    long["seconds"] = json!(600.0);
    home.add(
        DAY,
        &text(&[prompt(1.0), tool(6.0, "b.md", Some("a.md"), "b.md")]),
    );
    read(&mut shadow, START + 500.0);
    assert_eq!(home.found(), [0, 0, 1]);
    home.add(DAY, &text(&[long]));
    read(&mut shadow, START + 620.0);
    assert_eq!(home.found(), [0, 0, 0]);
    // Nothing came for this one.
    home.add(DAY, &text(&[tool(700.0, "d.md", Some("x.md"), "d.md")]));
    read(&mut shadow, START + 710.0);
    assert_eq!((home.found(), home.log()), ([0, 0, 1], String::new()));
    read(&mut shadow, START + 710.0 + HOLD);
    assert_eq!(home.found(), [0, 1, 0]);
}

#[test]
fn a_line_that_was_written_late_is_put_in_its_place() {
    // The first tool call ended before the second began, but its line came after.
    let lines = [
        prompt(1.0),
        tool(9.0, "b.md", Some("a.md"), "b.md"),
        tool(5.0, "a.md", None, "a.md"),
        tool(12.0, "c.md", Some("b.md"), "c.md"),
    ];
    let home = judged(&lines);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    // A late one that Python and the reducer see differently. The call after it was right without it.
    let known = rows(shown(WORKING), json!(null));
    let start = json!({"hook_event_name": "SessionStart"});
    let home = judged(&[
        prompt(1.0),
        tool(9.0, "a.md", None, "a.md"),
        line(5.0, start, known.clone(), known),
    ]);
    assert_eq!(home.found(), [2, 0, 0], "{}", home.log());
}

#[test]
fn an_event_is_applied_once() {
    let home = Home::new();
    let mut shadow = home.open();
    let event = |line: Value| Line::parse(&line.to_string()).unwrap();
    let id = "1767312005.000001-77";
    assert_eq!(
        shadow.store.apply(id, &event(prompt(1.0)), None).unwrap()[0].terminal,
        "t-1"
    );
    // The same id with another event: only the id counts.
    let again = event(tool(5.0, "a.md", None, "a.md"));
    assert!(shadow.store.apply(id, &again, None).unwrap().is_empty());
    assert!(home.status().contains("Events: 1, "));
    let snapshot = shadow.store.snapshot().unwrap();
    assert_eq!((snapshot.len(), &snapshot[0].rows.tool), (1, &None));
}

#[test]
fn half_a_line_is_a_gap_and_no_difference() {
    let home = Home::new();
    let cut = |line: Value| line.to_string()[..100].to_owned();
    // A write that broke off, and the next line behind it: both are lost.
    home.add(DAY, &text(&[prompt(1.0)]));
    home.add(DAY, &cut(tool(5.0, "a.md", None, "a.md")));
    let mut shadow = home.open();
    read(&mut shadow, START + 6.0);
    assert!(home.status().contains("Gaps in the log: 0\n")); // The rest may still come.
    home.add(
        DAY,
        &text(&[
            tool(7.0, "b.md", Some("a.md"), "b.md"),
            tool(9.0, "c.md", Some("b.md"), "c.md"),
            tool(20.0, "d.md", Some("c.md"), "d.md"),
        ]),
    );
    // At the end of a file whose day is over.
    home.add(DAY, &cut(tool(25.0, "e.md", None, "e.md")));
    home.add(
        "2026-01-03",
        &text(&[tool(86_401.0, "f.md", Some("e.md"), "f.md")]),
    );
    read(&mut shadow, START + 90_000.0);
    assert!(home.status().contains("Gaps in the log: 1 "));
    let old = fs::File::options()
        .write(true)
        .open(home.file(DAY))
        .unwrap();
    old.set_modified(std::time::SystemTime::now() - std::time::Duration::from_secs(90))
        .unwrap();
    // A gap found late still forgives what waits for it.
    read(&mut shadow, START + 86_410.0);
    let status = home.status();
    assert!(
        status.contains("Gaps in the log: 2 (the last: ")
            && status.contains("a line could not be read)"),
        "{status}"
    );
}

#[test]
fn what_missing_lines_may_explain_is_no_difference() {
    let home = Home::new();
    let mut shadow = home.open();
    let strange = tool(5.0, "a.md", Some("x.md"), "a.md");
    home.add(DAY, &text(&[prompt(1.0), strange]));
    read(&mut shadow, START + 6.0);
    assert_eq!(home.found(), [0, 0, 1]);
    let end = fs::metadata(home.file(DAY)).unwrap().len();
    shadow.store.skip(DAY, end, Gap::Unreadable).unwrap();
    assert_eq!(home.found(), [0, 0, 0]);
    // The gap is long over when this terminal has its next event, but it may have had some in the gap.
    let mut other = prompt(10.0);
    other["terminal"] = json!("t-2");
    let next = tool(5000.0, "b.md", Some("y.md"), "b.md");
    home.add(DAY, &text(&[other, next]));
    read(&mut shadow, START + 9000.0);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
}

#[test]
fn a_gap_forgives_only_what_it_may_explain() {
    // All in one reading: the wrong prompt was over long before the line was lost.
    let mut wrong = prompt(1.0);
    wrong["after"]["activity"] = shown(("Review", "Other."));
    let mut next = prompt(5_000.0);
    next["terminal"] = json!("t-2");
    let home = Home::new();
    home.add(DAY, &text(&[wrong, next]));
    home.add(DAY, "no event\n");
    home.read(START + 80_000.0);
    assert_eq!(home.found(), [1, 0, 0], "{}", home.log());
}

#[test]
fn a_full_file_is_a_gap_and_no_difference() {
    let home = Home::new();
    let mut first = vec![prompt(1.0), tool(5.0, "a.md", None, "a.md")];
    first.resize(9, tool(7.0, "a.md", Some("a.md"), "a.md"));
    let first = text(&first);
    home.add(DAY, &first);
    // From here on Python left out what did not fit, such as the calls that read b.md and d.md.
    home.add(DAY, &text(&[tool(9.0, "c.md", Some("b.md"), "c.md")]));
    home.add(DAY, &text(&[tool(20.0, "e.md", Some("d.md"), "e.md")]));
    let next = [
        tool(86_401.0, "g.md", Some("f.md"), "g.md"),
        tool(86_410.0, "h.md", Some("g.md"), "h.md"),
        // This one is not explained by the full file.
        tool(86_420.0, "j.md", Some("i.md"), "j.md"),
    ];
    home.add("2026-01-03", &text(&next));
    let mut shadow = home.open();
    shadow.full = first.len() as u64 - 10;
    read(&mut shadow, START + 90_000.0);
    assert_eq!(home.found(), [0, 1, 0], "{}", home.log());
    let status = home.status();
    assert!(
        status.contains(
            "Gaps in the log: 1 (the last: 2026-01-02T00:00:07Z to 2026-01-03T00:00:03Z, the day's file was full)"
        ),
        "{status}"
    );
}

#[test]
fn files_that_expired_unread_are_a_gap_and_no_difference() {
    let home = Home::new();
    home.add(DAY, &text(&[prompt(1.0)]));
    let mut shadow = home.open();
    read(&mut shadow, START + 60.0);
    // Read to its end, and there were others after it.
    home.add("2026-01-03", &text(&[tool(86_400.0, "a.md", None, "a.md")]));
    read(&mut shadow, START + 86_410.0);
    fs::remove_file(home.file(DAY)).unwrap();
    read(&mut shadow, START + 86_420.0);
    assert!(home.status().contains("Gaps in the log: 0\n"));
    // Weeks without the app.
    drop(shadow);
    fs::remove_file(home.file("2026-01-03")).unwrap();
    let week = 20.0 * 86_400.0;
    let mut line = tool(week, "z.md", Some("y.md"), "z.md");
    line["before"]["activity"] = shown(("Working", "Busy."));
    line["after"]["activity"] = shown(("Working", "Busy."));
    home.add("2026-01-22", &text(&[line]));
    home.read(START + week + 5_000.0);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    assert!(
        home.status()
            .contains("a file was deleted before it was read")
    );
}

#[test]
fn another_reducer_starts_the_run_again() {
    let mut wrong = prompt(1.0);
    wrong["after"]["activity"] = shown(("Review", "Other."));
    let mut next = tool(4_000.0, "a.md", None, "a.md");
    for side in ["before", "after"] {
        next[side]["activity"] = shown(("Review", "Other."));
    }
    let home = judged(&[wrong]);
    home.add(DAY, &text(&[next]));
    let mut shadow = Shadow::open(&home.0, 2).unwrap();
    read(&mut shadow, START + 80_000.0);
    // The old one's mistake does not go on.
    assert_eq!(home.found(), [1, 0, 0]);
    let status = home.status();
    assert!(
        status.contains("Without a difference since: 2026-01-02T01:06:40Z\n")
            && status.contains("Gaps in the log: 0\n"),
        "{status}"
    );
    // Its own mistakes count from the first hook on: no line is missing.
    let home = judged(&[prompt(1.0)]);
    let mut wrong = prompt(4_000.0);
    wrong["after"]["activity"] = shown(("Review", "Other."));
    home.add(DAY, &text(std::slice::from_ref(&wrong)));
    let mut shadow = Shadow::open(&home.0, 2).unwrap();
    read(&mut shadow, START + 80_000.0);
    assert_eq!(home.found(), [1, 0, 0], "{}", home.log());
    // A line that is lost right after the change is a gap of its own.
    let home = judged(&[prompt(1.0)]);
    let mut shadow = Shadow::open(&home.0, 2).unwrap();
    home.add(DAY, "no event\n");
    home.add(DAY, &text(&[wrong]));
    read(&mut shadow, START + 80_000.0);
    assert!(home.status().contains("Gaps in the log: 1 "));
}

#[test]
fn a_refused_call_and_a_failed_event_are_counted_only() {
    let mut refused = prompt(5.0);
    refused["before"] = json!(null);
    refused["after"] = json!(null);
    refused["decision"] = json!({"state": null, "detail": null, "output": {"decision": "deny"}});
    let mut failed = prompt(9.0);
    failed["before"] = rows(shown(WORKING), json!(null));
    failed["after"] = rows(shown(READY), json!(null));
    failed["failed"] = json!("OperationalError");
    let mut next = prompt(12.0);
    next["before"] = failed["after"].clone();
    let home = judged(&[prompt(1.0), refused, failed, next]);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    assert!(home.status().contains(
        "Events: 4, of which 2 compared, 0 recorded changes, 1 failed in Python, 1 refused by a gate"
    ));
    // What it left explains what an event at the same time found and left.
    let mut failed = tool(5.0, "a.md", None, "x.md");
    failed["failed"] = json!("OperationalError");
    let late = tool(5.5, "b.md", Some("x.md"), "x.md");
    let home = judged(&[prompt(1.0), failed, late]);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
}

#[test]
fn no_text_reaches_the_log_or_the_status() {
    let secret = "s3cret text";
    let mut line = line(
        1.0,
        json!({"hook_event_name": secret, "message": secret, "tool_name": secret}),
        json!({"activity": ["s", "Ready", secret, secret], "reason": [secret, "question"], "tool": [secret, secret]}),
        json!({"activity": [secret, "Review", secret, null], "reason": null, "tool": ["s", secret]}),
    );
    let mut next = line.clone();
    next["time"] = json!(START + 9.0);
    line["terminal"] = json!(secret);
    let mut change = change(20.0, rows(shown(READY), json!(null)), next["after"].clone());
    change["source"] = json!(secret);
    let home = judged(&[line, next, change]);
    let (log, status) = (home.log(), home.status());
    assert!(
        log.contains(" ? ?: session, state, transcript, reason, tool\n"),
        "{log}"
    );
    assert!(log.contains("t-1 ?: unrecorded "), "{log}");
    assert!(
        !format!("{log}{status}").contains("s3cret"),
        "{log}{status}"
    );
}

#[test]
fn a_subagent_has_its_own_rows() {
    let event = |at: f64, name: &str, agent: &str, before: Value, after: Value| {
        let mut line = line(
            at,
            json!({"hook_event_name": name, "agent_id": agent}),
            rows(shown(WORKING), json!(null)),
            rows(shown(WORKING), json!(null)),
        );
        (line["before"]["agent"], line["after"]["agent"]) = (before, after);
        line
    };
    let (working, done) = (
        json!([null, "Working", null, null]),
        json!([null, "Finished", null, null]),
    );
    let lines = [
        prompt(1.0),
        event(5.0, "SubagentStart", "a", json!(null), working.clone()),
        event(9.0, "SubagentStart", "b", json!(null), working.clone()),
        event(12.0, "SubagentStop", "a", working.clone(), done.clone()),
        event(3_000.0, "SubagentStop", "b", working, done.clone()),
    ];
    let home = judged(&lines);
    assert_eq!(home.found(), [0, 0, 0], "{}", home.log());
    let rows = home.open().store.snapshot().unwrap();
    let named: Vec<_> = rows
        .iter()
        .map(|row| (row.subagent.as_deref(), row.rows.agent.is_some()))
        .collect();
    assert_eq!(named, [(None, false), (Some("a"), true), (Some("b"), true)]);
    // Its row changed without a line.
    let mut lines = lines.to_vec();
    lines[3]["before"]["agent"] = json!(["Explore", "Working", null, null]);
    lines[3]["after"]["agent"] = json!(["Explore", "Finished", null, null]);
    assert!(
        judged(&lines)
            .log()
            .ends_with("SubagentStop: unrecorded subagent role\n")
    );
}

/// Hooks as Python runs them: each reads the rows, writes at some point, and reads them again. `numbers` gives when.
/// Between them Meridian changes rows itself: it has the lock from its time on and reads both sides as it writes, but
/// its line comes later.
fn hooks(count: usize, mut numbers: impl FnMut(u32) -> u32) -> Vec<Value> {
    let mut runs = Vec::new();
    let mut at = 1.0;
    for number in 0..count {
        at += f64::from(numbers(30)) / 10.0 + 0.0007; // No two at once.
        let long = if numbers(12) == 0 { 600 } else { 25 };
        let end = at + 0.1 + f64::from(numbers(long)) / 10.0;
        let recorded = numbers(5) == 0;
        let write = if recorded {
            at + 0.0003
        } else {
            at + (end - at) * f64::from(numbers(100)) / 100.0
        };
        let terminal = format!("t-{}", numbers(2));
        let subagent = (numbers(4) == 0).then(|| format!("a{}", numbers(2)));
        let mut event = match numbers(6) {
            _ if recorded => json!({}),
            0 => json!({"hook_event_name": "UserPromptSubmit"}),
            1 => json!({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}),
            2 => json!({"hook_event_name": "PostToolUse", "tool_name": "Bash"}),
            3 => {
                json!({"hook_event_name": "SubagentStop", "last_assistant_message": format!("Text {number}.")})
            }
            4 => json!({"hook_event_name": "SubagentStart", "agent_type": "Explore"}),
            _ => json!({"hook_event_name": "PreToolUse", "tool_name": "Read",
                        "tool_input": {"file_path": format!("{number}.md")}}),
        };
        if let Some(subagent) = subagent.filter(|_| !recorded) {
            event["agent_id"] = json!(subagent);
        }
        let mut line = json!({"version": 2, "time": START + at, "seconds": end - at, "provider": "claude",
                          "terminal": terminal, "session": "s", "event": event});
        if recorded {
            (line["provider"], line["source"]) = (json!("meridian"), json!("manager"));
        }
        runs.push((at, write, end, Line::parse(&line.to_string()).unwrap()));
    }
    let mut steps: Vec<(f64, u8, usize)> = Vec::new();
    for (number, (at, write, end, _)) in runs.iter().enumerate() {
        steps.extend([(*at, 0, number), (*write, 1, number), (*end, 2, number)]);
    }
    steps.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let mut terminals = std::collections::HashMap::<String, Rows>::new();
    let mut agents = std::collections::HashMap::<String, Option<Agent>>::new();
    let mut lines = Vec::new();
    for (_, step, number) in steps {
        let line = &mut runs[number].3;
        let agent = line.event.get("agent_id").map(Value::to_string);
        let rows = terminals
            .entry(line.terminal.clone())
            .or_insert_with(|| Rows {
                activity: Some(Activity {
                    session: Some("s".into()),
                    state: State::NeedsYou,
                    detail: Some("Which?".into()),
                    transcript: None,
                }),
                reason: Some(("Which?".into(), Reason::Question)),
                ..Rows::default()
            });
        let key = format!("{} {agent:?}", line.terminal);
        let mut now = rows.clone();
        now.agent = agent.and_then(|_| agents.get(&key).cloned().flatten());
        let recorded = line.provider == Provider::Meridian;
        match step {
            1 if recorded => {
                match number % 3 {
                    0 => rows.tool = None,
                    1 => rows.reason = None,
                    _ => {
                        let row = rows.activity.as_mut().unwrap();
                        (row.state, row.detail) =
                            (State::Review, Some(format!("Review {number}.")));
                    }
                }
                (line.before, line.after) = (Some(now), Some(rows.clone()));
            }
            _ if recorded => {
                if step == 2 && line.before != line.after {
                    lines.push(serde_json::to_value(&*line).unwrap());
                }
            }
            0 => line.before = Some(now),
            1 => {
                let mut made = reduce(&now, line);
                agents.insert(key, made.agent.take());
                *rows = made;
            }
            _ => {
                line.after = Some(now);
                lines.push(serde_json::to_value(&*line).unwrap());
            }
        }
    }
    lines
}

/// A small generator, so that a failure can be repeated.
fn numbers(mut seed: u64) -> impl FnMut(u32) -> u32 {
    move |below| {
        seed = seed
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        ((seed >> 33) % u64::from(below)) as u32
    }
}

#[test]
fn hooks_that_run_at_the_same_time_are_no_difference() {
    let logs = std::env::var("MERIDIAN_LOGS").map_or(12, |logs| logs.parse().unwrap());
    for seed in 100..100 + logs {
        let home = judged(&hooks(150, numbers(seed)));
        assert_eq!(home.found(), [0, 0, 0], "seed {seed}\n{}", home.log());
    }
}

#[test]
fn it_does_not_matter_how_the_log_is_read() {
    for seed in 1..=4 {
        let mut lines = hooks(100, numbers(seed));
        // A few wrong values and changes without a line.
        for at in [20, 50, 80] {
            let hook = |line: &Value| line["provider"] == "claude";
            let at = at + lines[at..].iter().position(hook).unwrap();
            lines[at]["after"]["tool"] = json!(["s", "Reading nothing."]);
        }
        let end = START + 80_000.0;
        let whole = judged(&lines);
        assert!(whole.found()[0] >= 3, "{}", whole.status());
        let home = Home::new();
        let mut shadow = home.open();
        for line in &lines {
            let now = line["time"].as_f64().unwrap() + line["seconds"].as_f64().unwrap();
            home.add(DAY, &text(std::slice::from_ref(line)));
            if seed % 2 == 0 {
                shadow = home.open(); // It starts again for every line.
            }
            read(&mut shadow, now);
        }
        read(&mut shadow, end);
        assert_eq!(whole.status(), home.status(), "seed {seed}");
        assert_eq!(whole.log(), home.log(), "seed {seed}");
    }
}
