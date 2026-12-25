//! A rule, its section in a project's rules file and its words for an agent.
//!
//! A rule is a plain text, which always applies, or has a scope: paths, commands and a phase. In the file the scope is
//! one comment line above the rule's text, so older files need no change and a file stays editable by hand.

use meridian_common::Result;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::re::Regex;
use crate::unicode::{strip, strip_end};

/// The most characters of rules in one message.
pub const LIMIT: usize = 8000;
const HEADING: &str = "\n## Standing rule\n\n";
const SCOPE: &str = "<!-- meridian-scope: ";
const MAX_TRIGGERS: usize = 50;
const MAX_TRIGGER: usize = 500;
/// Characters of each trigger list in words, so a long list never crowds out the rule itself.
const MAX_DESCRIPTION: usize = 1000;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Phase {
    /// Waits for a tool call that touches a matching path or runs a matching command; any call if it names neither.
    Tool,
    /// Waits for the agent to hand its work off.
    Handoff,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Scope {
    pub paths: Vec<String>,
    pub commands: Vec<String>,
    pub phase: Phase,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Rule {
    pub text: String,
    /// None: it always applies.
    pub scope: Option<Scope>,
}

fn triggers(value: Option<&Value>, name: &str) -> Result<Vec<String>> {
    let items = match value {
        None | Some(Value::Null) => return Ok(Vec::new()),
        Some(Value::Array(items)) => items.iter().map(Value::as_str).collect(),
        Some(_) => None,
    };
    let items: Vec<&str> = items.ok_or_else(|| format!("Expected a list of {name}."))?;
    let mut found: Vec<String> = Vec::new();
    for item in items.into_iter().map(strip) {
        if !item.is_empty() && !found.iter().any(|other| other == item) {
            found.push(item.to_owned());
        }
    }
    let unfit =
        |item: &String| item.chars().count() > MAX_TRIGGER || item.contains(['\0', '\r', '\n']);
    if found.len() > MAX_TRIGGERS || found.iter().any(unfit) {
        return Err(format!(
            "Use at most {MAX_TRIGGERS} {name}, each on one line of up to {MAX_TRIGGER} characters."
        )
        .into());
    }
    Ok(found)
}

impl Rule {
    /// Check a rule and bring it into its stored form.
    pub fn read(value: &Value) -> Result<Rule> {
        let none = Map::new();
        let (text, scope) = match value {
            Value::String(text) => (Some(text), &none),
            Value::Object(fields) => match fields.get("text") {
                Some(Value::String(text)) => (Some(text), fields),
                _ => (None, fields),
            },
            _ => (None, &none),
        };
        let text = text
            .filter(|text| !text.contains('\0'))
            .ok_or("Expected a list of rule texts.")?;
        Rule::new(text, scope)
    }

    fn new(text: &str, scope: &Map<String, Value>) -> Result<Rule> {
        let paths = triggers(scope.get("paths"), "path patterns")?;
        let commands = triggers(scope.get("commands"), "command patterns")?;
        let waits = !paths.is_empty() || !commands.is_empty();
        let phase = match scope.get("phase") {
            Some(Value::String(phase)) if phase == "always" => None,
            Some(Value::String(phase)) if phase == "tool" => Some(Phase::Tool),
            Some(Value::String(phase)) if phase == "handoff" => Some(Phase::Handoff),
            None => waits.then_some(Phase::Tool),
            Some(empty) if crate::falsy(empty) => waits.then_some(Phase::Tool),
            Some(_) => return Err("Choose when the rule applies: always, tool or handoff.".into()),
        };
        for pattern in &commands {
            if let Err(error) = Regex::new(pattern) {
                return Err(format!(
                    "The command pattern {pattern} is not a valid regular expression: {error}."
                )
                .into());
            }
        }
        if phase == Some(Phase::Handoff) && waits {
            return Err(
                "A handoff rule applies to every handoff. Remove its paths and commands.".into(),
            );
        }
        Ok(Rule {
            text: strip(text).to_owned(),
            scope: phase.map(|phase| Scope {
                paths,
                commands,
                phase,
            }),
        })
    }

    pub fn json(&self) -> Value {
        match &self.scope {
            None => json!(self.text),
            Some(scope) => {
                json!({"text": self.text, "paths": scope.paths, "commands": scope.commands,
                                  "phase": scope.phase.name()})
            }
        }
    }

    /// The rule in its section of the file. One whose scope cannot be read always applies, scope line and all, so that
    /// a slip in a hand edit never makes it disappear.
    pub fn split(section: &str) -> Rule {
        let scoped = || {
            let (scope, text) = header(section)?;
            let rule = match serde_json::from_str(scope).ok()? {
                Value::Object(scope) => Rule::new(text, &scope).ok()?,
                _ => return None,
            };
            (!rule.text.is_empty() && !rule.text.contains('\0')).then_some(rule)
        };
        scoped().unwrap_or_else(|| Rule {
            text: section.to_owned(),
            scope: None,
        })
    }

    /// The section of the file that holds the rule.
    pub fn join(&self) -> String {
        let Some(scope) = &self.scope else {
            return self.text.clone();
        };
        let list = |name: &str, items: &[String]| {
            let items: Vec<String> = items.iter().map(|item| json!(item).to_string()).collect();
            (!items.is_empty()).then(|| format!("\"{name}\": [{}]", items.join(", ")))
        };
        let phase = format!("\"phase\": \"{}\"", scope.phase.name());
        let fields = [
            list("paths", &scope.paths),
            list("commands", &scope.commands),
            Some(phase),
        ];
        let fields: Vec<String> = fields.into_iter().flatten().collect();
        format!("{SCOPE}{{{}}} -->\n\n{}", fields.join(", "), self.text)
    }

    /// The scope in words and the text.
    fn words(&self) -> String {
        let Some(scope) = &self.scope else {
            return self.text.clone();
        };
        let when = match scope.phase {
            Phase::Handoff => "when handing off finished work".to_owned(),
            Phase::Tool => {
                let named = |words: &str, items: &[String]| {
                    (!items.is_empty()).then(|| format!("{words} {}", shorten(items)))
                };
                let when: Vec<String> = [
                    named("touching files matching", &scope.paths),
                    named("running commands matching", &scope.commands),
                ]
                .into_iter()
                .flatten()
                .collect();
                match when.is_empty() {
                    true => "when using a tool".to_owned(),
                    false => format!("when {}", when.join(" or ")),
                }
            }
        };
        format!("Applies only {when}.\n\n{}", self.text)
    }

    /// The rule as an agent reads it.
    pub fn render(&self) -> String {
        format!("{HEADING}{}\n", self.words())
    }

    /// Names the rule in the database, as every version before did: the hash of Python's `json.dumps`.
    pub fn digest(&self) -> String {
        let text = ascii(&self.text);
        let json = match &self.scope {
            None => text,
            Some(scope) => {
                let list = |items: &[String]| {
                    let items: Vec<String> = items.iter().map(|item| ascii(item)).collect();
                    items.join(", ")
                };
                format!(
                    "{{\"commands\": [{}], \"paths\": [{}], \"phase\": \"{}\", \"text\": {text}}}",
                    list(&scope.commands),
                    list(&scope.paths),
                    scope.phase.name()
                )
            }
        };
        let hash = Sha256::digest(json.as_bytes());
        hash.iter().map(|byte| format!("{byte:02x}")).collect()
    }
}

impl Phase {
    fn name(self) -> &'static str {
        match self {
            Phase::Tool => "tool",
            Phase::Handoff => "handoff",
        }
    }
}

/// The scope line's JSON and what follows the line.
fn header(section: &str) -> Option<(&str, &str)> {
    let rest = section.strip_prefix(SCOPE)?;
    let (line, after) = match rest.split_once('\n') {
        Some((line, after)) => (line, after),
        None => (rest, ""),
    };
    // A trigger may hold the end of a comment too: the last one counts.
    let scope = line.trim_end_matches([' ', '\t']).strip_suffix(" -->")?;
    Some((scope, after))
}

/// A JSON string with only ASCII characters, as Python writes it.
fn ascii(text: &str) -> String {
    let mut out = String::new();
    for c in json!(text).to_string().chars() {
        if (' '..='~').contains(&c) {
            out.push(c);
            continue;
        }
        for unit in c.encode_utf16(&mut [0; 2]) {
            out += &format!("\\u{unit:04x}");
        }
    }
    out
}

/// The items as a list in words, naming as many as fit.
fn shorten(items: &[String]) -> String {
    let mut shown = items.len();
    while shown > 1 && items[..shown].join(", ").chars().count() > MAX_DESCRIPTION {
        shown -= 1;
    }
    let words = items[..shown].join(", ");
    match items.len() - shown {
        0 => words,
        left => format!("{words} and {left} more"),
    }
}

/// The text before the first rule of a rules file, and the section of each rule.
fn sections(text: &str) -> (String, Vec<&str>) {
    let heading = |line: &str| {
        line.strip_prefix("## Standing rule")
            .is_some_and(|rest| rest.trim_matches([' ', '\t', '\n']).is_empty())
    };
    let (mut parts, mut start, mut at) = (Vec::new(), 0, 0);
    for line in text.split_inclusive('\n') {
        if heading(line) {
            parts.push(&text[start..at]);
            start = at + line.len();
        }
        at += line.len();
    }
    parts.push(&text[start..]);
    let first = parts.remove(0);
    let preamble = match parts.is_empty() {
        true => first,
        false => first.strip_suffix('\n').unwrap_or(first),
    };
    let sections = parts.into_iter().map(strip).filter(|part| !part.is_empty());
    (preamble.to_owned(), sections.collect())
}

/// The rules in a rules file.
pub fn parse(text: &str) -> Vec<Rule> {
    sections(text).1.into_iter().map(Rule::split).collect()
}

/// A rules file as an agent reads it, with or without its scoped rules. A file without any is left as it is.
pub fn document(text: &str, scoped: bool) -> String {
    let (preamble, sections) = sections(text);
    let rules: Vec<Rule> = sections.into_iter().map(Rule::split).collect();
    if rules.iter().all(|rule| rule.scope.is_none()) {
        return text.to_owned();
    }
    let shown = rules.iter().filter(|rule| scoped || rule.scope.is_none());
    preamble + &shown.map(Rule::render).collect::<String>()
}

/// The rules under a sentence that says why they come now, or nothing.
pub fn message<'a>(lead: &str, rules: impl Iterator<Item = &'a str>) -> String {
    let rules: String = rules.collect();
    match rules.is_empty() {
        true => rules,
        false => strip_end(&format!("{lead}{rules}")).to_owned(),
    }
}
