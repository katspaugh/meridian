//! Once per session: the table `scoped_rule_uses`, which Python creates. `text` holds a rule that matched where the
//! hook cannot add context, until a hook that can delivers it.

use std::path::Path;
use std::time::SystemTime;

use meridian_common::{Result, database};
use rusqlite::{Connection, TransactionBehavior, params};

use crate::rule::{LIMIT, Rule, message};

/// An agent's session in a terminal. A subagent has its own.
pub struct Session<'a> {
    pub terminal: &'a str,
    pub id: &'a str,
}

/// The rules this session has not had, marked as given. Hooks of parallel tool calls never both get one. What does not
/// fit in one message stays unclaimed for the next match; a rule too long for any goes whole, on its own.
pub fn claim(
    db: &mut Connection,
    session: &Session,
    rules: &[&Rule],
    queue: bool,
) -> Result<Vec<String>> {
    if rules.is_empty() {
        return Ok(Vec::new());
    }
    let now = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();
    let write = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (mut given, mut size) = (Vec::new(), 0);
    for rule in rules {
        let text = rule.render();
        let length = text.chars().count();
        if !given.is_empty() && size + length > LIMIT {
            continue;
        }
        let new = write.execute(
            "INSERT OR IGNORE INTO scoped_rule_uses VALUES (?,?,?,?,?)",
            params![
                session.terminal,
                session.id,
                rule.digest(),
                queue.then_some(&text),
                now
            ],
        )?;
        if new > 0 {
            given.push(text);
            size += length;
        }
    }
    write.commit()?;
    Ok(given)
}

/// The session's context was compacted or cleared, and its rules and those of its subagents with it.
pub fn forget(home: &Path, session: &Session) -> Result<()> {
    let own = format!("{}:", session.id);
    database(home)?.execute(
        "DELETE FROM scoped_rule_uses WHERE terminal=? AND (session=? OR substr(session,1,?)=?)",
        params![
            session.terminal,
            session.id,
            own.chars().count() as i64,
            own
        ],
    )?;
    Ok(())
}

/// The text of the rules a session still waits for, or "".
pub fn waiting(db: &Connection, session: &Session, lead: &str) -> Result<String> {
    let mut query = db.prepare(
        "SELECT text FROM scoped_rule_uses WHERE terminal=? AND session=? AND text IS NOT NULL ORDER BY rowid",
    )?;
    let rows = query.query_map([session.terminal, session.id], |row| row.get(0))?;
    let texts = rows.collect::<rusqlite::Result<Vec<String>>>()?;
    Ok(message(lead, texts.iter().map(String::as_str)))
}

pub fn delivered(db: &Connection, session: &Session) -> Result<()> {
    db.execute(
        "UPDATE scoped_rule_uses SET text=NULL WHERE terminal=? AND session=?",
        [session.terminal, session.id],
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use serde_json::json;

    use super::*;

    fn rule(text: &str) -> Rule {
        Rule::read(&json!({"text": text, "phase": "tool"})).unwrap()
    }

    /// A data folder that goes when the test ends.
    struct Home(PathBuf);

    impl Drop for Home {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn home(name: &str) -> Home {
        let folder = format!("meridian-rules-{}-{name}", std::process::id());
        let home = Home(std::env::temp_dir().join(folder));
        std::fs::create_dir(&home.0).unwrap();
        let db = Connection::open(home.0.join("activity.sqlite")).unwrap();
        db.execute_batch(
            "PRAGMA journal_mode=WAL;
             CREATE TABLE scoped_rule_uses (terminal TEXT, session TEXT, rule TEXT, text TEXT, time REAL,
                                            PRIMARY KEY(terminal,session,rule))",
        )
        .unwrap();
        home
    }

    fn given(home: &Path, terminal: &str, id: &str, texts: &[&str]) -> Vec<String> {
        let rules: Vec<Rule> = texts.iter().map(|text| rule(text)).collect();
        let rules: Vec<&Rule> = rules.iter().collect();
        let session = Session { terminal, id };
        let given = claim(&mut database(home).unwrap(), &session, &rules, false).unwrap();
        let text = |given: String| given.trim().rsplit("\n\n").next().unwrap().to_owned();
        given.into_iter().map(text).collect()
    }

    #[test]
    fn each_rule_is_claimed_once_per_session() {
        let home = home("once");
        let home = &home.0;
        assert_eq!(given(home, "t", "s", &["A", "B"]), ["A", "B"]);
        assert_eq!(given(home, "t", "s", &["A", "C"]), ["C"]);
        assert_eq!(given(home, "t", "other", &["A"]), ["A"]);
        assert_eq!(given(home, "t2", "s", &["A"]), ["A"]);
        assert_eq!(given(home, "t", "s", &["A edited"]), ["A edited"]);
    }

    #[test]
    fn hooks_of_parallel_calls_never_both_get_a_rule() {
        let home = home("parallel");
        let home = &home.0;
        let texts: Vec<String> = (0..20).map(|number| format!("Rule {number}")).collect();
        let texts: Vec<&str> = texts.iter().map(String::as_str).collect();
        let mut all: Vec<String> = std::thread::scope(|scope| {
            let hooks: Vec<_> = (0..8)
                .map(|_| scope.spawn(|| given(home, "t", "s", &texts)))
                .collect();
            hooks
                .into_iter()
                .flat_map(|hook| hook.join().unwrap())
                .collect()
        });
        all.sort_unstable();
        let mut wanted = texts.clone();
        wanted.sort_unstable();
        assert_eq!(all, wanted);
    }

    #[test]
    fn forgetting_a_session_covers_its_subagents_only() {
        let home = home("forget");
        let home = &home.0;
        for id in ["s", "s:agent", "s2"] {
            given(home, "t", id, &["A"]);
        }
        forget(
            home,
            &Session {
                terminal: "t",
                id: "s",
            },
        )
        .unwrap();
        let again = ["s", "s:agent", "s2"].map(|id| given(home, "t", id, &["A"]).len());
        assert_eq!(again, [1, 1, 0]);
    }

    #[test]
    fn rules_beyond_one_message_wait_for_the_next_match() {
        let home = home("long");
        let (a, b) = ("a".repeat(5000), "b".repeat(5000));
        let next = || given(&home.0, "t", "s", &[&a, &b]);
        assert_eq!(next(), [a.as_str()]);
        assert_eq!(next(), [b.as_str()]);
        assert!(next().is_empty());
    }
}
