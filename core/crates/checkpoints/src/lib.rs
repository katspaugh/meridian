//! Turn checkpoints: snapshots of a workstream's files, rewind, and forks.
//!
//! A checkpoint is a Git tree kept by `refs/meridian/checkpoints/STREAM/SEQ`, with its details in `activity.sqlite`.
//! It is built in a temporary index, so the worktree's own index, branch and history never change. A rewind changes
//! files only, and first saves the current ones, so it can be rewound too.
//!
//! Killed at any point, a rewind loses nothing: until the files change nothing is lost, and from then on what they
//! were is a checkpoint in the list. The reference comes before the row, so a row never offers files that Git could
//! remove.

use std::fs::File;
use std::io::{ErrorKind, Read, Seek, SeekFrom};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::{Duration, SystemTime};

use meridian_common::{Result, database};
use rusqlite::{Connection, OptionalExtension, params};
use serde_json::{Map, Value, json};

mod git;

use git::Worktree;

const STEP_LIMIT: Duration = Duration::from_secs(90);
/// A prompt waits for its checkpoint, so a slow one is given up.
const PROMPT_LIMIT: Duration = Duration::from_secs(10);
/// How many the history shows.
const SHOWN: u32 = 50;
/// How much of the end of a transcript is read.
const TRANSCRIPT_END: u64 = 512 * 1024;

pub fn call(home: &Path, command: &str, input: Value) -> Option<Result<Value>> {
    Some(match command {
        "capture" => capture(home, &input),
        "history" => history(home, &input),
        "rewind" => rewind(home, &input),
        "fork" => fork(home, &input),
        "apply" => apply(home, &input),
        _ => return None,
    })
}

fn text<'a>(input: &'a Value, name: &str) -> &'a str {
    input[name].as_str().unwrap_or_default()
}

fn stream(input: &Value) -> Result<&str> {
    match text(input, "stream") {
        "" => Err("Expected a workstream.".into()),
        stream => Ok(stream),
    }
}

/// The workstream's own worktree.
fn worktree(root: &Value, limit: Duration) -> Result<Worktree<'_>> {
    let root = root
        .as_str()
        .filter(|root| !root.is_empty())
        .ok_or("Checkpoints need a workstream with its own Git worktree.")?;
    if !Path::new(root).is_dir() {
        return Err(format!("The worktree is missing: {root}").into());
    }
    Ok(Worktree {
        root: Path::new(root),
        limit,
    })
}

struct Checkpoint {
    seq: i64,
    tree: String,
    head: String,
    summary: String,
}

/// The checkpoint a command names by its number.
fn existing(db: &Connection, stream: &str, seq: &Value) -> Result<Checkpoint> {
    let number = seq.as_i64().or_else(|| seq.as_str()?.trim().parse().ok());
    let found = db
        .query_row(
            "SELECT seq,tree,head,summary FROM checkpoints WHERE stream=? AND seq=?",
            params![stream, number],
            |row| {
                Ok(Checkpoint {
                    seq: row.get(0)?,
                    tree: row.get(1)?,
                    head: row.get(2)?,
                    summary: row.get(3)?,
                })
            },
        )
        .optional()?;
    let named = seq.as_str().map_or_else(|| seq.to_string(), str::to_owned);
    found.ok_or_else(|| format!("This workstream has no checkpoint {named}.").into())
}

fn set_position(db: &Connection, stream: &str, seq: i64) -> Result<()> {
    db.execute(
        "INSERT OR REPLACE INTO checkpoint_positions VALUES (?,?)",
        params![stream, seq],
    )?;
    Ok(())
}

/// The first line of an agent's reply, without Markdown list or heading marks.
fn headline(summary: &str) -> String {
    const LONGEST: usize = 140;
    let space = |c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c);
    let ends = [
        '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
        '\u{2029}',
    ];
    let reply = summary.split("<!--").next().unwrap_or_default();
    let line = reply
        .split(ends)
        .map(|line| {
            let line = line.trim_matches(space);
            line.trim_start_matches(['#', '>', '-']).trim_matches(space)
        })
        .find(|line| !line.is_empty());
    let Some(line) = line else {
        return "Checkpoint".into();
    };
    if line.chars().count() <= LONGEST {
        return line.into();
    }
    let cut: String = line.chars().take(LONGEST - 1).collect();
    cut.trim_end_matches(space).to_owned() + "…"
}

/// Record `tree` unless the files already matched the checkpoint they were last at. Returns its number and whether it
/// is new. The caller holds the worktree's lock, which makes the next number its own.
fn save(
    home: &Path,
    worktree: &Worktree,
    stream: &str,
    tree: &str,
    kind: &str,
    summary: &str,
) -> Result<(i64, bool)> {
    let mut db = database(home)?;
    let at: Option<(i64, String)> = db
        .query_row(
            "SELECT c.seq,c.tree FROM checkpoint_positions p JOIN checkpoints c USING(stream,seq) WHERE p.stream=?",
            [stream],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?;
    if let Some((seq, _)) = at.filter(|(_, last)| last == tree) {
        return Ok((seq, false));
    }
    let seq: i64 = db.query_row(
        "SELECT COALESCE(MAX(seq),0)+1 FROM checkpoints WHERE stream=?",
        [stream],
        |row| row.get(0),
    )?;
    let head = worktree.git(&["rev-parse", "HEAD"]).text()?;
    // The reference comes first: it keeps the files from being pruned before a row can offer them.
    let name = format!("refs/meridian/checkpoints/{stream}/{seq}");
    worktree.git(&["update-ref", &name, tree]).bytes()?;
    let now = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();
    let write = db.transaction()?;
    write.execute(
        "INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?)",
        params![stream, seq, tree, head, kind, headline(summary), now],
    )?;
    set_position(&write, stream, seq)?;
    write.commit()?;
    Ok((seq, true))
}

/// `{stream, worktree, summary, kind, prompt, first}`. `prompt`: an agent's turn waits for it. `first`: only where the
/// workstream started, so null when it has a checkpoint.
fn capture(home: &Path, input: &Value) -> Result<Value> {
    let stream = stream(input)?;
    if input["first"] == true {
        let any = "SELECT EXISTS(SELECT 1 FROM checkpoints WHERE stream=?)";
        if database(home)?.query_row(any, [stream], |row| row.get(0))? {
            return Ok(Value::Null);
        }
    }
    let limit = match input["prompt"] == true {
        true => PROMPT_LIMIT,
        false => STEP_LIMIT,
    };
    let worktree = worktree(&input["worktree"], limit)?;
    let _lock = worktree.lock()?;
    let files = worktree.files()?;
    let kind = text(input, "kind");
    let slow = Worktree {
        limit: STEP_LIMIT,
        ..worktree
    };
    let (seq, created) = save(
        home,
        &slow,
        stream,
        &files.tree,
        kind,
        text(input, "summary"),
    )?;
    Ok(json!({"seq": seq, "created": created}))
}

/// `{stream}`: its last checkpoints, newest first.
fn history(home: &Path, input: &Value) -> Result<Value> {
    let db = database(home)?;
    let mut query = db.prepare(
        "SELECT seq,created,kind,summary FROM checkpoints WHERE stream=? ORDER BY seq DESC LIMIT ?",
    )?;
    let rows = query.query_map(params![stream(input)?, SHOWN], |row| {
        Ok(
            json!({"seq": row.get::<_, i64>(0)?, "time": row.get::<_, f64>(1)?,
                  "kind": row.get::<_, String>(2)?, "summary": row.get::<_, String>(3)?}),
        )
    })?;
    Ok(rows.collect::<rusqlite::Result<Vec<Value>>>()?.into())
}

/// Whether a Claude transcript ends with the owner's Esc, which no hook reports.
fn interrupted(transcript: &Path) -> Result<bool> {
    let mut file = File::open(transcript)?;
    let length = file.metadata()?.len();
    file.seek(SeekFrom::Start(length.saturating_sub(TRANSCRIPT_END)))?;
    let mut end = Vec::new();
    file.read_to_end(&mut end)?;
    let mut lines: Vec<&[u8]> = end.split(|&byte| byte == b'\n').collect();
    if length > TRANSCRIPT_END {
        lines.remove(0); // Its start is missing.
    }
    let turn = lines.into_iter().rev().find_map(|line| {
        let entry = entry(line)?;
        let said = matches!(entry["type"].as_str(), Some("user" | "assistant"));
        let main = matches!(entry["isSidechain"], Value::Null | Value::Bool(false));
        (said && main).then_some(entry)
    });
    Ok(turn.is_some_and(|entry| {
        entry["type"] == "user"
            && entry["message"]
                .to_string()
                .contains("[Request interrupted by user")
    }))
}

/// A line of a transcript. Claude can cut a text in the middle of a surrogate pair, which is no character.
fn entry(line: &[u8]) -> Option<Value> {
    serde_json::from_slice(line).ok().or_else(|| {
        let line = std::str::from_utf8(line).ok()?;
        let mut parts = line.split("\\u");
        let first = parts.next()?.to_owned();
        let whole = parts.fold(first, |text, part| {
            let half = matches!(
                part.as_bytes(),
                [
                    b'd' | b'D',
                    b'8' | b'9' | b'a'..=b'f' | b'A'..=b'F',
                    _,
                    _,
                    ..,
                ]
            );
            match half {
                true => format!("{text}\\ufffd{}", part.get(4..).unwrap_or_default()),
                false => format!("{text}\\u{part}"),
            }
        });
        serde_json::from_str(&whole).ok()
    })
}

/// Whether a daemon listens on a terminal's socket. A killed one leaves its socket behind.
fn live(socket: &Path) -> Result<bool> {
    match UnixStream::connect(socket) {
        Ok(_) => Ok(true),
        Err(error) => match error.kind() {
            ErrorKind::NotFound | ErrorKind::ConnectionRefused => Ok(false),
            _ => Err(format!("{}: {error}", socket.display()).into()),
        },
    }
}

/// Whether an agent works in the workstream now. `terminals`: the folder with the sockets of those that run.
fn working(home: &Path, stream: &str, terminals: &Path) -> Result<bool> {
    // Whoever starts a terminal holds this lock until its socket answers.
    let lock = File::options()
        .append(true)
        .create(true)
        .open(home.join("bridge.lock"))?;
    lock.lock()?;
    let db = database(home)?;
    let mut query = db.prepare(
        "SELECT t.id,t.provider,a.transcript FROM workstream_terminals t JOIN activity a ON a.id=t.id
         WHERE t.stream=? AND a.state='Working' AND t.id NOT LIKE 'review-%'",
    )?;
    let rows = query.query_map([stream], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, Option<String>>(2)?,
        ))
    })?;
    for row in rows {
        let (terminal, provider, transcript) = row?;
        let stopped = || {
            let transcript = transcript.as_deref().filter(|path| !path.is_empty());
            provider == "claude"
                && transcript.is_some_and(|path| interrupted(Path::new(path)).unwrap_or(false))
        };
        if live(&terminals.join(&terminal))? && !stopped() {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `{issue, seq, terminals}`: change the workstream's files back to a checkpoint.
fn rewind(home: &Path, input: &Value) -> Result<Value> {
    let issue = &input["issue"];
    let stream = text(issue, "id");
    if issue["status"] == "closed" {
        return Err("Reopen this workstream before rewinding it.".into());
    }
    let worktree = worktree(&issue["metadata"]["worktreeRoot"], STEP_LIMIT)?;
    let _lock = worktree.lock()?;
    let target = existing(&database(home)?, stream, &input["seq"])?;
    // Only now: an agent can have started while this waited for the worktree's lock.
    if working(home, stream, Path::new(text(input, "terminals")))? {
        return Err("An agent is still working in this workstream. Wait for it or interrupt it, then rewind.".into());
    }
    let mut files = worktree.files()?;
    files.include_ignored(&target.tree)?;
    let summary = format!("Before rewinding to checkpoint {}", target.seq);
    let (safety, _) = save(home, &worktree, stream, &files.tree, "safety", &summary)?;
    files.become_tree(&target.tree)?;
    set_position(&database(home)?, stream, target.seq)?;
    Ok(json!({"restored": target.seq, "safety": safety}))
}

/// `{issue, seq, agent}`: the arguments of `create_stream` for a workstream that starts from a checkpoint.
fn fork(home: &Path, input: &Value) -> Result<Value> {
    let issue = &input["issue"];
    let (stream, title, meta) = (text(issue, "id"), text(issue, "title"), &issue["metadata"]);
    let worktree = worktree(&meta["worktreeRoot"], STEP_LIMIT)?;
    let from = existing(&database(home)?, stream, &input["seq"])?;
    let commit = format!("{}^{{commit}}", from.head);
    let there = !from.head.is_empty() && worktree.git(&["cat-file", "-e", &commit]).bytes().is_ok();
    let head = match there {
        true => from.head,
        // Rewritten and pruned since the checkpoint.
        false => worktree.git(&["rev-parse", "HEAD"]).text()?,
    };
    // Changes and reviews of the fork count from where its source started.
    let mut metadata = Map::new();
    for name in ["worktreeBase", "worktreeBaseRef", "epicBranch"] {
        if !text(meta, name).is_empty() {
            metadata.insert(name.into(), meta[name].clone());
        }
    }
    metadata.insert("forkedFrom".into(), json!(format!("{stream}#{}", from.seq)));
    let mut brief = format!(
        "Forked from {stream} ({title}) at checkpoint {}: {}\n\
         Its files at that point are in this worktree. Uncommitted ones are still uncommitted.",
        from.seq, from.summary
    );
    if !text(meta, "epicBranch").is_empty() {
        brief += &format!("\nThe pull request base is {}.", text(meta, "epicBranch"));
    }
    let request = text(issue, "description").trim();
    if !request.is_empty() {
        brief += &format!("\n\nOriginal request:\n{request}");
    }
    let folder = match text(meta, "sourceFolder") {
        "" => text(meta, "repository"),
        folder => folder,
    };
    Ok(
        json!({"title": format!("{title} ({} fork)", text(input, "agent")), "folder": folder,
              "start_commit": head, "brief": brief, "extra_metadata": metadata}),
    )
}

/// `{stream, seq, worktree}`: give a new worktree the files of a checkpoint.
fn apply(home: &Path, input: &Value) -> Result<Value> {
    let target = existing(&database(home)?, stream(input)?, &input["seq"])?.tree;
    let mut files = worktree(&input["worktree"], STEP_LIMIT)?.files()?;
    files.include_ignored(&target)?;
    files.become_tree(&target)?;
    Ok(Value::Null)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_headline_is_the_first_line_with_words() {
        for (summary, expected) in [
            (
                "\n## Fixed **it**\n<!-- meridian-review\nRequest: x\n-->",
                "Fixed **it**",
            ),
            ("- > one\u{2028}two", "> one"),
            ("<!-- only a comment -->", "Checkpoint"),
            ("###\n \n--- Next", "Next"),
        ] {
            assert_eq!(headline(summary), expected);
        }
        assert_eq!(headline(&"é".repeat(140)), "é".repeat(140));
        assert_eq!(headline(&("é".repeat(138) + " éé")), "é".repeat(138) + "…");
    }

    #[test]
    fn a_line_with_half_a_character_is_read() {
        let line = br#"{"type":"user","message":"\ud83d [Request interrupted by user]"}"#;
        assert!(
            entry(line).unwrap()["message"]
                .to_string()
                .contains("[Request")
        );
        assert!(entry(b"not JSON").is_none());
    }
}
