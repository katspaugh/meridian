//! Answers many calls in one process, for `scripts/probes/rules_compare.py`: one JSON object a line with `command` and
//! `input`, answered by one line with `answer` or `error`.

use std::io::{self, BufRead, BufWriter, Write};
use std::path::Path;

use serde_json::{Value, json};

fn main() -> io::Result<()> {
    let mut out = BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let mut case: Value = serde_json::from_str(&line?)?;
        let input = case["input"].take();
        let command = case["command"].as_str().unwrap_or_default();
        let answer = match meridian_rules::call(Path::new("."), command, input) {
            Some(Ok(answer)) => json!({ "answer": answer }),
            Some(Err(error)) => json!({ "error": error.to_string() }),
            None => return Err(io::ErrorKind::InvalidData.into()),
        };
        writeln!(out, "{answer}")?;
    }
    out.flush()
}
