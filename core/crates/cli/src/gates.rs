//! The owner's two gates on a Claude tool call, judged before and without the core: a question workstream only reads,
//! and a command that uses Meridian's own Linear key waits for the owner.
//!
//! A port of `question_gate`, `question_tool_decision` and `read_only_command` in `Sources/streams.py` and of
//! `key_access` in `Sources/manager.py`, rule by rule and in their order. `Tests/test_core_hook.py` feeds the same
//! calls to both: a change to one side without the other fails there. Where Python's answer depends on a rare Unicode
//! table, this side is the stricter one; a value Python would have to print first is left to Python itself.

use meridian_proto::{Decision, State};
use serde_json::{Map, Value, json};

const READ_ONLY_DENIED: &str = "This is a read-only question workstream. Meridian denies edits, writes, builds and \
     tests here. Answer from what you can read.";
const GATE_FAILED: &str = "Meridian could not check this tool call against its read-only and Linear key guards, so it \
     waits for you.";
const KEY_HELD: &str = "This command uses Meridian's own Linear key, from the Keychain or through the app's posting \
     commands. Agents never hold that key, so Meridian holds the command for you.";
const KEY_DETAIL: &str = "Approve or reject the agent's command that uses Meridian's Linear key.";

/// What the gates say about an event.
#[derive(Debug, PartialEq)]
pub enum Verdict {
    /// No gate applies: the event goes on to the core.
    Open,
    /// Goes on, but only the owner may approve it: neither the Manager nor the core does.
    Owner,
    /// A question's call that is not a read. The output is the whole answer.
    Refuse(Value),
    /// The call waits for the owner, whatever happens to the event afterwards.
    Hold(Decision),
    /// Only Python can judge it exactly as today: a value it would print first, or a database it must create.
    Python,
}

/// Why it is unknown whether a terminal belongs to a question.
#[derive(Debug, PartialEq)]
pub enum Unknown {
    /// The database is not there yet or older than its tables. Python creates or upgrades it.
    NotReady,
    Failed,
}

fn pre_tool(decision: &str, reason: &str) -> Value {
    json!({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                  "permissionDecisionReason": reason}})
}

/// A tool call that could not be judged waits for the owner.
pub fn unjudged() -> Decision {
    Decision {
        output: Some(pre_tool("ask", GATE_FAILED)),
        ..Decision::default()
    }
}

/// `marked`: Claude was started for a question. `question`: whether the terminal belongs to one, asked only if needed.
pub fn judge(
    event: &Map<String, Value>,
    marked: bool,
    question: impl FnOnce() -> Result<bool, Unknown>,
) -> Verdict {
    let name = text(event.get("hook_event_name"));
    if !matches!(
        name,
        Some("PreToolUse" | "PermissionRequest" | "PermissionDenied")
    ) {
        return Verdict::Open;
    }
    let call = name == Some("PreToolUse");
    match if marked { Ok(true) } else { question() } {
        Ok(false) => key_access(event, call),
        // The owner answers permission prompts; nobody else approves in a question.
        Ok(true) if !call || question_allows(event) => Verdict::Owner,
        Ok(true) => Verdict::Refuse(pre_tool("deny", READ_ONLY_DENIED)),
        Err(Unknown::Failed) if call => Verdict::Hold(unjudged()),
        // Python goes on to the Manager here, which asks the database again before it approves anything.
        Err(_) => Verdict::Python,
    }
}

fn text(value: Option<&Value>) -> Option<&str> {
    value.and_then(Value::as_str)
}

/// Python's `not value`.
fn falsy(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::Bool(flag) => !flag,
        Value::Number(number) => number.as_f64() == Some(0.0),
        Value::String(text) => text.is_empty(),
        Value::Array(items) => items.is_empty(),
        Value::Object(fields) => fields.is_empty(),
    }
}

/// Python's `str.isspace` for one character, which is also `\s` in its expressions.
fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

// The Linear key.

/// Agents never use Meridian's own Linear key: its Keychain item, or the bridge's posting commands.
const LINEAR_KEY: [&str; 3] = ["local.meridian.linear", "linear-ask", "linear-share"];

fn key_access(event: &Map<String, Value>, call: bool) -> Verdict {
    if text(event.get("tool_name")) != Some("Bash") {
        return Verdict::Open;
    }
    let command = match event.get("tool_input") {
        Some(Value::Object(input)) => input.get("command"),
        other => other,
    };
    let named = match command {
        None => false,
        Some(value) if falsy(value) => false,
        Some(Value::String(command)) => names_the_key(command),
        Some(_) => return Verdict::Python,
    };
    match (named, call) {
        (false, _) => Verdict::Open,
        (true, false) => Verdict::Owner,
        (true, true) => Verdict::Hold(Decision {
            state: Some(State::NeedsYou),
            detail: Some(KEY_DETAIL.into()),
            output: Some(pre_tool("ask", KEY_HELD)),
        }),
    }
}

/// Whether the command names the key once quotes, spaces and line continuations are gone.
fn names_the_key(command: &str) -> bool {
    let bare: String = command
        .chars()
        .filter(|&c| !(matches!(c, '\\' | '\'' | '"' | '`') || space(c)))
        .map(|c| match c {
            // What re.IGNORECASE also takes for these letters.
            '\u{130}' | '\u{131}' => 'i',
            '\u{17f}' => 's',
            '\u{212a}' => 'k',
            _ => c.to_ascii_lowercase(),
        })
        .collect();
    LINEAR_KEY.iter().any(|name| bare.contains(name))
}

// A question's reads.

const READ_ONLY_TOOLS: &[&str] = &[
    "Read",
    "Grep",
    "Glob",
    "LS",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "Task",
    "Agent",
    "AskUserQuestion",
    "BashOutput",
    "TaskOutput",
    "KillShell",
    "ToolSearch",
    "LSP",
    "ListMcpResourcesTool",
    "ReadMcpResourceTool",
    "EnterPlanMode",
    "Skill",
];
const MCP_READS: &[&str] = &[
    "get_", "list_", "search_", "read_", "find_", "fetch_", "extract_", "whoami",
];
const GIT_COMMANDS: &[&str] = &[
    "log",
    "show",
    "diff",
    "status",
    "grep",
    "blame",
    "ls-files",
    "ls-tree",
    "rev-parse",
    "cat-file",
    "describe",
    "shortlog",
    "rev-list",
    "merge-base",
    "name-rev",
    "show-ref",
];
const BD_COMMANDS: &[&str] = &["show", "list", "children"];
const GRAPH_COMMANDS: &[&str] = &[
    "status",
    "map",
    "outline",
    "search",
    "symbol",
    "callers",
    "callees",
    "imports",
    "importers",
    "impact",
];
const GIT_OPTIONS: &[&str] = &[
    "--no-pager",
    "-P",
    "--no-optional-locks",
    "--literal-pathspecs",
    "--no-replace-objects",
];
/// Programs without an option that runs or writes, so a file named like an option cannot turn a glob into one.
const GLOB_SAFE: &[&str] = &[
    "cat", "ls", "head", "tail", "wc", "grep", "egrep", "fgrep", "diff", "cmp", "comm", "nl",
    "stat", "du", "cut", "tr", "echo", "basename", "dirname", "realpath", "readlink", "cd",
];
/// The other programs a question may run, beside `git`, `bd` and `meridian-graph`.
const OTHER_PROGRAMS: &[&str] = &["rg", "find", "pwd", "sed", "sort", "jq", "which"];

fn denied_arguments(program: &str) -> &'static [&'static str] {
    match program {
        "find" => &[
            "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf",
            "-fls",
        ],
        "rg" => &["--pre", "--hostname-bin"],
        "sort" => &["--output", "--compress-program", "-o"],
        "git" => &["--output", "--open-files-in-pager", "-O"],
        "meridian-graph" => &["--output", "-o"],
        _ => &[],
    }
}

fn question_allows(event: &Map<String, Value>) -> bool {
    let Some(tool) = text(event.get("tool_name")) else {
        return false;
    };
    if tool == "Bash" {
        let command = event
            .get("tool_input")
            .and_then(|input| input.get("command"));
        return text(command).is_some_and(read_only_command);
    }
    if READ_ONLY_TOOLS.contains(&tool) {
        return true;
    }
    let parts: Vec<&str> = tool.split("__").collect();
    let last = parts[parts.len() - 1].to_lowercase();
    parts.len() >= 3 && parts[0] == "mcp" && MCP_READS.iter().any(|read| last.starts_with(read))
}

/// Matches options as the programs parse them: abbreviated long options and clustered short flags too.
fn denied_argument(arg: &str, denied: &[&str]) -> bool {
    let name = arg.split('=').next().unwrap_or(arg);
    denied.iter().any(|option| {
        arg.starts_with(option)
            || option.starts_with("--")
                && name.starts_with("--")
                && name.len() > 2
                && option.starts_with(name)
            || option.len() == 2
                && name.starts_with('-')
                && !name.starts_with("--")
                && name[1..].contains(&option[1..])
    })
}

fn read_only_program(words: &[String]) -> bool {
    let program = words[0].as_str();
    let mut rest = &words[1..];
    let subcommands = match program {
        "git" => Some(GIT_COMMANDS),
        "bd" => Some(BD_COMMANDS),
        "meridian-graph" => Some(GRAPH_COMMANDS),
        _ if GLOB_SAFE.contains(&program) || OTHER_PROGRAMS.contains(&program) => None,
        _ => return false,
    };
    if program == "git" {
        while let Some(option) = rest.first().filter(|word| word.starts_with('-')) {
            rest = &rest[1..];
            if option == "-C" && !rest.is_empty() {
                rest = &rest[1..];
            } else if !GIT_OPTIONS.contains(&option.as_str()) {
                return false;
            }
        }
    }
    if let Some(allowed) = subcommands
        && !rest
            .first()
            .is_some_and(|word| allowed.contains(&word.as_str()))
    {
        return false;
    }
    if rest
        .iter()
        .any(|arg| denied_argument(arg, denied_arguments(program)))
    {
        return false;
    }
    if program == "sed" {
        // Only printing scripts, such as sed -n '1,20p' FILE: sed can also write and execute.
        let (flags, scripts): (Vec<&String>, Vec<&String>) =
            rest.iter().partition(|arg| arg.starts_with('-'));
        return scripts.first().is_some_and(|script| sed_prints(script))
            && flags
                .iter()
                .all(|flag| matches!(flag.as_str(), "-n" | "--quiet" | "--silent" | "-E" | "-r"));
    }
    true
}

/// `[address[,address]]p` or `q`, where an address is a number, `$` or `/text/`.
fn sed_prints(script: &str) -> bool {
    fn address(script: &str) -> Option<&str> {
        if let Some(rest) = script.strip_prefix('$') {
            return Some(rest);
        }
        if let Some(rest) = script.strip_prefix('/') {
            // After a backslash the slash belongs to the text, and what follows would be a command.
            let end = rest.find('/')?;
            return (!rest[..end].ends_with('\\')).then(|| &rest[end + 1..]);
        }
        let rest = script.trim_start_matches(|c: char| c.is_ascii_digit());
        (rest.len() < script.len()).then_some(rest)
    }
    let mut rest = script;
    if let Some(after) = address(rest) {
        rest = after;
        if let Some(second) = rest.strip_prefix(',') {
            match address(second) {
                Some(after) => rest = after,
                None => return false,
            }
        }
    }
    matches!(rest, "p" | "q")
}

struct Expansions {
    parameter: bool,
    glob: bool,
    braces: bool,
}

/// Whether the shell would expand a `$` form, a `*`, `?` or `[` pattern, or a brace list.
///
/// Braces are not paired: any unquoted `{` followed anywhere by `,` or `..` counts, so escaped, quoted or nested
/// braces such as `{a\},-delete}` cannot hide a list.
fn shell_expansions(command: &[char]) -> Expansions {
    let (mut parameter, mut glob, mut brace) = (false, false, None);
    let (mut quote, mut escaped) = (None, false);
    for (index, &c) in command.iter().enumerate() {
        let opens = command.get(index + 1).is_some_and(|&next| {
            // $X and ${X:-…} expand in and out of double quotes; $'…' and $"…" only outside them.
            // $=X, $~X, $^X and $+X are zsh's: $=X even splits the value into words.
            next.is_alphanumeric()
                || "_{(@*#?$!-=~^+[".contains(next)
                || quote.is_none() && matches!(next, '\'' | '"')
        });
        if escaped {
            escaped = false;
        } else if c == '\\' && quote != Some('\'') {
            escaped = true;
        } else if quote == Some('\'') {
            if c == '\'' {
                quote = None;
            }
        } else if c == '$' && opens {
            parameter = true;
        } else if quote.is_some() {
            if quote == Some(c) {
                quote = None;
            }
        } else if matches!(c, '\'' | '"') {
            quote = Some(c);
        } else if matches!(c, '*' | '?' | '[') {
            glob = true;
        } else if c == '{' && brace.is_none() {
            brace = Some(index);
        }
    }
    let braces = brace.is_some_and(|start| {
        command[start..].contains(&',')
            || command[start..].windows(2).any(|pair| pair == ['.', '.'])
    });
    Expansions {
        parameter,
        glob,
        braces,
    }
}

#[derive(Debug, PartialEq)]
enum Token {
    Word(String),
    Operator(String),
}

fn operator(c: char) -> bool {
    "();<>|&".contains(c)
}

/// The command's words and operators as the shell splits them. Only unquoted, unescaped operator characters form
/// operators, so `'<'` or `\;` stay arguments. None: an unterminated quote or a trailing backslash.
fn shell_tokens(command: &[char]) -> Option<Vec<Token>> {
    let mut tokens = Vec::new();
    let mut word: Option<String> = None;
    let mut quote = None;
    let mut index = 0;
    while index < command.len() {
        let c = command[index];
        if quote == Some(c) {
            quote = None;
        } else if quote == Some('\'') {
            word.get_or_insert_default().push(c);
        } else if quote.is_some() {
            let next = command.get(index + 1);
            if c == '\\' && next.is_some_and(|next| matches!(next, '"' | '\\' | '$' | '`')) {
                index += 1;
            }
            word.get_or_insert_default().push(command[index]);
        } else if c == '\\' {
            index += 1;
            word.get_or_insert_default().push(*command.get(index)?);
        } else if matches!(c, '\'' | '"') {
            quote = Some(c);
            word.get_or_insert_default();
        } else if matches!(c, ' ' | '\t') || operator(c) {
            tokens.extend(word.take().map(Token::Word));
            if operator(c) {
                let length = command[index..]
                    .iter()
                    .take_while(|&&c| operator(c))
                    .count();
                tokens.push(Token::Operator(
                    command[index..index + length].iter().collect(),
                ));
                index += length;
                continue;
            }
        } else {
            word.get_or_insert_default().push(c);
        }
        index += 1;
    }
    tokens.extend(word.map(Token::Word));
    quote.is_none().then_some(tokens)
}

/// True for a Bash command made only of allowlisted programs, with no writing redirection or substitution.
fn read_only_command(command: &str) -> bool {
    // The shell splits words only on space and tab, and a newline ends a command (a backslash-newline joins words):
    // deny every other whitespace or control character, so this never splits differently.
    if command
        .chars()
        .any(|c| c == '\u{7f}' || c != '\t' && c != ' ' && (c < ' ' || space(c)))
    {
        return false;
    }
    let characters: Vec<char> = command.chars().collect();
    let expansions = shell_expansions(&characters);
    if command.contains('`') || command.contains("$(") || expansions.parameter || expansions.braces
    {
        return false;
    }
    let Some(tokens) = shell_tokens(&characters) else {
        return false;
    };
    let mut commands: Vec<Vec<String>> = vec![Vec::new()];
    let mut target: Option<String> = None;
    for token in tokens {
        match (target.take(), token) {
            // Output may only be discarded or merged into another stream; input may come from any file.
            (Some(_), Token::Operator(_)) => return false,
            (Some(into), Token::Word(word)) => {
                let harmless = into == "<"
                    || into == ">&" && matches!(word.as_str(), "1" | "2")
                    || word == "/dev/null";
                if !harmless {
                    return false;
                }
            }
            (None, Token::Operator(text)) => match text.as_str() {
                "|" | "||" | "&&" | ";" | "&" | "|&" => commands.push(Vec::new()),
                ">" | ">>" | "&>" | "&>>" | ">|" | ">&" | "<" => target = Some(text),
                _ => return false,
            },
            (None, Token::Word(word)) => {
                if let Some(words) = commands.last_mut() {
                    words.push(word);
                }
            }
        }
    }
    commands.retain(|words| !words.is_empty());
    let globs = |words: &Vec<String>| !expansions.glob || GLOB_SAFE.contains(&words[0].as_str());
    target.is_none()
        && !commands.is_empty()
        && commands
            .iter()
            .all(|words| globs(words) && read_only_program(words))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn event(value: Value) -> Map<String, Value> {
        value.as_object().expect("an object").clone()
    }

    fn bash(name: &str, command: &str) -> Map<String, Value> {
        event(
            json!({"hook_event_name": name, "tool_name": "Bash", "tool_input": {"command": command}}),
        )
    }

    fn permission(verdict: &Verdict) -> &str {
        let output = match verdict {
            Verdict::Refuse(output) => output,
            Verdict::Hold(decision) => decision.output.as_ref().expect("an output"),
            _ => return "",
        };
        output["hookSpecificOutput"]["permissionDecision"]
            .as_str()
            .unwrap_or("")
    }

    #[test]
    fn a_question_reads_and_nothing_else() {
        for command in [
            "git log -5 | head",
            "sed -n '1,/end/p' f",
            "ls 2>/dev/null",
            "cat *.md",
        ] {
            assert_eq!(
                judge(&bash("PreToolUse", command), true, || Ok(false)),
                Verdict::Owner,
                "{command}"
            );
        }
        for command in [
            "",
            "make",
            "echo a>f",
            "rg --pr=x y",
            "find * -name x",
            "ls \\\nrm",
            "sort -uo f a",
            "sed -n 1w f",
        ] {
            let verdict = judge(&bash("PreToolUse", command), true, || Ok(false));
            assert_eq!(permission(&verdict), "deny", "{command}");
        }
    }

    #[test]
    fn a_question_known_only_to_the_database_counts() {
        let write = event(json!({"hook_event_name": "PreToolUse", "tool_name": "Write"}));
        assert_eq!(permission(&judge(&write, false, || Ok(true))), "deny");
        assert_eq!(judge(&write, false, || Ok(false)), Verdict::Open);
    }

    #[test]
    fn a_mark_needs_no_database() {
        let write = event(json!({"hook_event_name": "PreToolUse", "tool_name": "Write"}));
        let verdict = judge(&write, true, || panic!("asked the database"));
        assert_eq!(permission(&verdict), "deny");
    }

    #[test]
    fn a_failed_lookup_holds_a_call_and_leaves_a_prompt_to_python() {
        assert_eq!(
            permission(&judge(&bash("PreToolUse", "ls"), false, || Err(
                Unknown::Failed
            ))),
            "ask"
        );
        let prompt = bash("PermissionRequest", "ls");
        assert_eq!(
            judge(&prompt, false, || Err(Unknown::Failed)),
            Verdict::Python
        );
        assert_eq!(
            judge(&bash("PreToolUse", "ls"), false, || Err(Unknown::NotReady)),
            Verdict::Python
        );
    }

    #[test]
    fn the_linear_key_waits_for_the_owner() {
        for command in [
            "security -s LOCAL.meri''dian.linear",
            "x linear-\\\n ask",
            "x l\u{131}near-\u{17f}hare",
        ] {
            assert_eq!(
                permission(&judge(&bash("PreToolUse", command), false, || Ok(false))),
                "ask",
                "{command}"
            );
            assert_eq!(
                judge(&bash("PermissionRequest", command), false, || Ok(false)),
                Verdict::Owner
            );
        }
        assert_eq!(
            judge(&bash("PreToolUse", "curl api.linear.app"), false, || Ok(
                false
            )),
            Verdict::Open
        );
    }

    #[test]
    fn a_command_that_is_not_text_is_left_to_python() {
        let list = event(json!({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                "tool_input": {"command": ["local.meridian.linear"]}}));
        assert_eq!(judge(&list, false, || Ok(false)), Verdict::Python);
    }

    #[test]
    fn other_events_pass_without_a_lookup() {
        let stop = event(json!({"hook_event_name": "Stop"}));
        assert_eq!(
            judge(&stop, false, || panic!("asked the database")),
            Verdict::Open
        );
    }
}
