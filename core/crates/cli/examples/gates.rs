//! Judges many tool calls in one process, for `Tests/test_core_hook.py`: one JSON object a line with `event`, `marked`
//! and `question` (null: the lookup fails), answered by one word a line.

use std::io::{self, BufRead, BufWriter, Write};

use meridian_cli::gates::{Unknown, Verdict, judge};
use serde_json::Value;

fn main() -> io::Result<()> {
    let mut out = BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let case: Value = serde_json::from_str(&line?)?;
        let event = case["event"]
            .as_object()
            .ok_or(io::ErrorKind::InvalidData)?;
        let verdict = judge(event, case["marked"] == true, || {
            case["question"].as_bool().ok_or(Unknown::Failed)
        });
        let word = match verdict {
            Verdict::Open => "open",
            Verdict::Owner => "owner",
            Verdict::Refuse(_) => "refuse",
            Verdict::Hold(_) => "hold",
            Verdict::Python => "python",
        };
        writeln!(out, "{word}")?;
    }
    out.flush()
}
