//! Whether a tool call triggers a rule: the files and commands it names, and the rule's patterns.

use std::collections::BTreeSet;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::paths;
use crate::re::{Late, Regex};
use crate::rule::{Phase, Rule, Scope};
use crate::unicode::{self, space, strip};

/// A rule that takes longer to match, such as a pattern that backtracks, counts as no match.
const MATCH_TIME: Duration = Duration::from_millis(500);
/// For all of a project's rules, so a tool call never waits long for its hook.
const TOTAL_TIME: Duration = Duration::from_secs(2);
/// Of the alternatives in braces: a few groups can multiply into millions.
const MOST_ALTERNATIVES: usize = 50;
const MOST_WORDS: usize = 500;

/// The rules a tool call triggers. `folders` are the ones the agent works in.
pub fn triggered<'a>(rules: &'a [Rule], input: &Value, folders: &[String]) -> Vec<&'a Rule> {
    let end = Instant::now() + TOTAL_TIME;
    let matches = |rule: &&Rule| Instant::now() < end && matches(rule, input, folders);
    rules.iter().filter(matches).collect()
}

pub fn matches(rule: &Rule, input: &Value, folders: &[String]) -> bool {
    let Some(scope) = rule
        .scope
        .as_ref()
        .filter(|scope| scope.phase == Phase::Tool)
    else {
        return false;
    };
    let end = Instant::now() + MATCH_TIME;
    holds(|| applies(scope, input, folders, end))
}

/// One rule that takes too long or breaks something never costs the others.
fn holds(found: impl FnOnce() -> Result<bool, Late>) -> bool {
    matches!(catch_unwind(AssertUnwindSafe(found)), Ok(Ok(true)))
}

fn applies(scope: &Scope, input: &Value, folders: &[String], end: Instant) -> Result<bool, Late> {
    if scope.paths.is_empty() && scope.commands.is_empty() {
        return Ok(true);
    }
    let called = targets(input);
    let lines: Vec<Vec<char>> = called
        .commands
        .iter()
        .map(|line| line.chars().collect())
        .collect();
    for pattern in &scope.commands {
        let Ok(regex) = Regex::new(pattern) else {
            return Ok(false);
        };
        for line in &lines {
            if regex.search(line, end)? {
                return Ok(true);
            }
        }
    }
    if scope.paths.is_empty() {
        return Ok(false);
    }
    let words = lines.iter().flat_map(|line| command_words(line));
    let mut names = BTreeSet::new();
    for name in called.paths.into_iter().chain(words) {
        candidates(&name, folders, &mut names);
        if Instant::now() >= end {
            return Err(Late);
        }
    }
    let names: Vec<Vec<char>> = names.iter().map(|name| name.chars().collect()).collect();
    for glob in &scope.paths {
        if path_match(glob, &names, end)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[derive(Default)]
struct Targets {
    paths: Vec<String>,
    commands: Vec<String>,
}

/// The paths and command lines in a tool call's arguments, for every agent's argument names.
fn targets(input: &Value) -> Targets {
    let mut found = Targets::default();
    visit(input, &mut found);
    found
}

fn visit(value: &Value, found: &mut Targets) {
    let fields = match value {
        Value::Array(items) => return items.iter().for_each(|item| visit(item, found)),
        Value::Object(fields) => fields,
        _ => return,
    };
    for (key, item) in fields {
        let name: String = key
            .to_lowercase()
            .chars()
            .filter(char::is_ascii_lowercase)
            .collect();
        let ends = |ends: &[&str]| ends.iter().any(|end| name.ends_with(end));
        match item {
            Value::String(text) if strip(text).is_empty() => {}
            Value::String(text) => match name.as_str() {
                "command" | "commandline" | "cmd" => found.commands.push(text.clone()),
                _ if ends(&["path", "file", "filename", "uri"]) => {
                    found.paths.push(strip(text).to_owned());
                }
                "patch" | "patchtext" | "input" => found.paths.extend(patched(text)),
                _ => {}
            },
            Value::Array(items)
                if ends(&["paths", "files"]) && items.iter().all(Value::is_string) =>
            {
                found
                    .paths
                    .extend(items.iter().filter_map(Value::as_str).map(str::to_owned));
            }
            _ => visit(item, found),
        }
    }
}

/// The files a patch in Codex's form names.
fn patched(patch: &str) -> impl Iterator<Item = String> {
    const CHANGES: [&str; 4] = ["Add File: ", "Update File: ", "Delete File: ", "Move to: "];
    patch.split('\n').filter_map(|line| {
        let change = line.strip_prefix("*** ")?;
        let name = CHANGES
            .iter()
            .find_map(|start| change.strip_prefix(start))?;
        (!name.is_empty()).then(|| strip(name).to_owned())
    })
}

fn operator(c: char) -> bool {
    ";<>|&()\n".contains(c)
}

/// The words and operators of a command line, as Python's `shlex` splits them. None: a quote without its pair, or
/// nothing after a backslash.
fn split(line: &[char]) -> Option<Vec<String>> {
    let (mut words, mut at) = (Vec::new(), 0);
    while let Some(&c) = line.get(at) {
        let start = at;
        if matches!(c, ' ' | '\t' | '\r') {
            at += 1;
            continue;
        }
        if operator(c) {
            at += line[at..].iter().take_while(|&&c| operator(c)).count();
            words.push(line[start..at].iter().collect());
            continue;
        }
        let (mut word, mut quote) = (String::new(), None);
        loop {
            let Some(&c) = line.get(at) else {
                if quote.is_some() {
                    return None;
                }
                break;
            };
            match quote {
                None if operator(c) || matches!(c, ' ' | '\t' | '\r') => break,
                None if matches!(c, '\'' | '"') => quote = Some(c),
                Some(open) if c == open => quote = None,
                None | Some('"') if c == '\\' => {
                    at += 1;
                    let next = *line.get(at)?;
                    // Between quotes a backslash stands for itself before anything else.
                    if quote.is_some() && !matches!(next, '"' | '\\') {
                        word.push(c);
                    }
                    word.push(next);
                }
                _ => word.push(c),
            }
            at += 1;
        }
        words.push(word);
    }
    Some(words)
}

/// The same without quotes, for a line whose quotes are not paired, as in many heredocs.
fn split_roughly(line: &[char]) -> Vec<String> {
    let between = |c: char| space(c) || matches!(c, '\'' | '"' | '`');
    line.chunk_by(|&a, &b| operator(a) == operator(b) && (operator(a) || between(a) == between(b)))
        .filter(|chunk| operator(chunk[0]) || !between(chunk[0]))
        .map(|chunk| chunk.iter().collect())
        .collect()
}

/// The words of a shell command line that can name a file it touches: every argument, except those of commands that
/// only print them, and every redirection. Words after a `cd` are read from that folder.
fn command_words(line: &[char]) -> Vec<String> {
    let tokens = split(line).unwrap_or_else(|| split_roughly(line));
    let (mut found, mut folder) = (Vec::new(), String::new());
    let (mut program, mut redirected): (Option<String>, bool) = (None, false);
    for token in &tokens {
        if !token.is_empty() && token.chars().all(operator) {
            redirected = token.contains(['<', '>']);
            if !redirected {
                program = None;
            }
            continue;
        }
        if !redirected {
            match program.as_deref() {
                None => {
                    let name = token.trim_start_matches(unicode::word);
                    if name.len() < token.len() && name.starts_with('=') {
                        continue; // A variable set for the command.
                    }
                    program = Some(paths::split(token).1.to_owned());
                }
                Some("echo" | "printf") => continue,
                Some("cd") => {
                    if !token.starts_with('-') && !token.contains('$') {
                        folder = paths::join(&folder, &paths::expand_user(token));
                    }
                    continue;
                }
                Some(_) => {}
            }
        }
        redirected = false;
        let word = match token.split_once('=') {
            Some((_, value)) if token.starts_with('-') => value,
            _ => token,
        };
        let names = word.contains(|c| c == '.' || unicode::word(c));
        if names && !word.starts_with('-') && !word.contains("://") {
            found.push(paths::join(&folder, &paths::expand_user(word)));
        }
    }
    found.truncate(MOST_WORDS);
    found
}

/// An absolute path and its spellings relative to each folder's checkout, through symbolic links too.
fn candidates(name: &str, folders: &[String], names: &mut BTreeSet<String>) {
    let name = paths::expand_user(name.strip_prefix("file://").unwrap_or(name));
    for folder in folders {
        let path = paths::normal(&paths::join(folder, &name));
        let root = paths::repository(folder);
        // Only the file's folder is resolved: a linked file is touched under its own name.
        let (parent, last) = paths::split(&path);
        let real = paths::join(&paths::real(parent), last);
        for (spelling, base) in [(path.clone(), root.clone()), (real, paths::real(&root))] {
            let inside = spelling
                .strip_prefix(base.trim_end_matches('/'))
                .and_then(|rest| rest.strip_prefix('/'));
            names.extend(inside.map(str::to_owned));
            names.insert(spelling);
        }
    }
}

/// `*.{py,swift}` as its alternatives.
fn braces(glob: &str, found: &mut Vec<String>) {
    if found.len() >= MOST_ALTERNATIVES {
        return;
    }
    // The first group with a comma and without a group in it.
    let mut open = None;
    for (at, c) in glob.char_indices() {
        match (c, open) {
            ('{', _) => open = Some(at),
            ('}', Some(start)) if glob[start..at].contains(',') => {
                for part in glob[start + 1..at].split(',') {
                    braces(
                        &format!("{}{part}{}", &glob[..start], &glob[at + 1..]),
                        found,
                    );
                }
                return;
            }
            ('}', _) => open = None,
            _ => {}
        }
    }
    found.push(glob.to_owned());
}

/// Like .gitignore: `*` stays inside a folder, `**` crosses them, and a pattern without `/` matches at any depth.
fn glob_regex(glob: &str) -> String {
    let mut glob = glob.strip_prefix("./").unwrap_or(glob).to_owned();
    if glob.ends_with('/') {
        glob += "**";
    }
    if !glob.contains('/') {
        glob.insert_str(0, "**/");
    }
    let (mut regex, mut rest) = (String::new(), glob.as_str());
    while let Some(c) = rest.chars().next() {
        let mut length = c.len_utf8();
        if rest.starts_with("**/") {
            (length, regex) = (3, regex + "(?:.*/)?");
        } else if rest.starts_with("**") {
            (length, regex) = (2, regex + ".*");
        } else if c == '*' {
            regex += "[^/]*";
        } else if c == '?' {
            regex += "[^/]";
        } else if let Some(end) = set_end(rest) {
            let body = rest[1..end].replace('\\', "\\\\");
            regex += &match body.strip_prefix('!') {
                Some(body) => format!("[^{body}]"),
                None => format!("[{body}]"),
            };
            length = end + 1;
        } else {
            if "()[]{}?*+-|^$\\.&~# \t\n\r\u{b}\u{c}".contains(c) {
                regex.push('\\');
            }
            regex.push(c);
        }
        rest = &rest[length..];
    }
    regex
}

/// Where the set of characters that a glob starts with ends: `[]a]` holds a bracket, and `[]` is no set.
fn set_end(glob: &str) -> Option<usize> {
    let body = glob.strip_prefix('[')?;
    let first = usize::from(body.starts_with('!'));
    let after = first + usize::from(body[first..].starts_with(']'));
    let end = body[after..].find(']').map(|at| at + after);
    let end = end.or_else(|| (after > first).then_some(first))?;
    (end > 0).then_some(end + 1)
}

fn path_match(glob: &str, names: &[Vec<char>], end: Instant) -> Result<bool, Late> {
    let mut alternatives = Vec::new();
    braces(&paths::expand_user(glob), &mut alternatives);
    for glob in alternatives {
        let Ok(regex) = Regex::dot_all(&glob_regex(&glob)) else {
            continue;
        };
        for name in names {
            if regex.matches_all(name, end)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_rule_that_fails_never_hides_the_others() {
        let rule = |text: &str, command: &str| {
            Rule::read(&json!({"text": text, "commands": [command], "phase": "tool"})).unwrap()
        };
        let rules = [rule("runs away", "(a|a)*b"), rule("matches", "a+$")];
        let input = json!({"command": "a".repeat(60)});
        let found: Vec<_> = triggered(&rules, &input, &[])
            .iter()
            .map(|rule| rule.text.clone())
            .collect();
        assert_eq!(found, ["matches"]);
        assert!(holds(|| Ok(true)));
        assert!(!holds(|| panic!("a defect in the matcher")));
    }
}
