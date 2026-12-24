//! A line of the event log is read whole, and written as Python writes it.

use meridian_proto::{Line, Provider, Reason, Skipped, State};

const LINE: &str = r#"{"version":2,"time":1.5,"seconds":0.02,"provider":"opencode","terminal":"t-1","session":"s","event":{"state":"Needs you"},"decision":{"state":"Working","detail":"Go on.","output":{"decision":"block"}},"handoff":{"state":null,"detail":null,"output":null},"skipped":"turn","untrusted":true,"before":{"activity":null,"reason":null,"tool":null},"after":{"activity":["s","Needs you","Which?",null],"reason":["Which?","question"],"tool":["s","Reading a.md"],"agent":[null,"Working",null,"Found."]},"failed":"KeyError"}"#;

#[test]
fn a_line_survives_a_round_trip() {
    let line = Line::parse(LINE).unwrap();
    assert_eq!(serde_json::to_string(&line).unwrap(), LINE);
    assert_eq!(
        (line.provider, line.skipped),
        (Provider::OpenCode, Some(Skipped::Turn))
    );
    let after = line.after.unwrap();
    assert_eq!(after.activity.unwrap().state, State::NeedsYou);
    assert_eq!(after.reason, Some(("Which?".into(), Reason::Question)));
}

#[test]
fn only_what_a_line_must_have_is_required() {
    let line = Line::parse(r#"{"version":1,"time":0,"provider":"claude","terminal":"t","session":null,"event":{},"later":1}"#).unwrap();
    assert!(!line.untrusted && line.before.is_none() && line.skipped.is_none());
}

#[test]
fn half_a_surrogate_pair_is_read_as_a_replacement_character() {
    let read = |text: &str| {
        let line = LINE.replace("Go on.", text);
        Line::parse(&line)
            .unwrap()
            .decision
            .unwrap()
            .detail
            .unwrap()
    };
    assert_eq!(read(r"a \ud83d\ude42 b"), "a 🙂 b");
    assert_eq!(read(r"cut \ud83d"), "cut \u{fffd}");
    assert_eq!(read(r"\ude42\ud83d\ud83d\ude42 é"), "\u{fffd}\u{fffd}🙂 é");
    assert_eq!(read(r"\\ud83d \ud83d"), "\\ud83d \u{fffd}");
    assert!(Line::parse(r#"{"version":"\ud83d"#).is_err());
}
