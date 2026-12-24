"""Standing rules with an optional scope: when a rule applies, and injecting it only then.

A rule is a plain string, which always applies and is stored exactly as before, or a dict of text, paths, commands
and phase. In a project's rules file the scope is one comment line above the rule's text, so older files need no
change and a file stays editable by hand.

Phases: "tool" rules wait for a tool call that touches a matching path or runs a matching command (any tool call
when the rule names neither); "handoff" rules wait for the agent to hand its work off. An agent gets each rule once
per session. Agents without tool hooks, reviewers and bots read every rule at once, with its scope in words.
"""
import contextlib
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import signal
import threading
import time

from generated_states import State
import manager_store as store
import workstream_log as trace

PHASES = ("always", "tool", "handoff")
HEADER = re.compile(r"<!-- meridian-scope: (.*) -->[ \t]*(?:\n|$)")
# Agents whose hooks can add a rule in the middle of a session.
HOOKED = ("claude", "agy", "opencode")
MAX_TRIGGERS = 50
MAX_TRIGGER = 500
MAX_DESCRIPTION = 1000  # Characters of each trigger list in words, so a long list never crowds out the rule itself.
MATCH_SECONDS = 0.5  # A rule that takes longer to match, such as a regex that backtracks, counts as no match.
TOTAL_SECONDS = 2  # For all of a project's rules, so a tool call never waits long for its hook.

TOUCHED = "Project standing rules saved by the owner that apply to what you are doing now:\n"
HANDOFF = ("Before this handoff, check the owner's project standing rules for finished work. Do what is missing, then "
           "send your complete final reply again, with its meridian-review comment:\n")


# MARK: Rules and their file

def triggers(value, name):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Expected a list of {name}.")
    found = list(dict.fromkeys(item.strip() for item in value if item.strip()))
    if len(found) > MAX_TRIGGERS or any(len(item) > MAX_TRIGGER or re.search(r"[\0\r\n]", item) for item in found):
        raise ValueError(f"Use at most {MAX_TRIGGERS} {name}, each on one line of up to {MAX_TRIGGER} characters.")
    return found


def normalize(rule):
    """The stored form of a rule: a string when it always applies, or a dict with every field. Raises ValueError."""
    if isinstance(rule, str):
        rule = dict(text=rule)
    if not isinstance(rule, dict) or not isinstance(rule.get("text"), str) or "\0" in rule["text"]:
        raise ValueError("Expected a list of rule texts.")
    paths, commands = triggers(rule.get("paths"), "path patterns"), triggers(rule.get("commands"), "command patterns")
    phase = rule.get("phase") or ("tool" if paths or commands else "always")
    if phase not in PHASES:
        raise ValueError("Choose when the rule applies: always, tool or handoff.")
    for pattern in commands:
        try:
            re.compile(pattern)
        except re.error as error:
            raise ValueError(f"The command pattern {pattern} is not a valid regular expression: {error}.") from None
    text = rule["text"].strip()
    if phase == "always":
        return text
    if phase == "handoff" and (paths or commands):
        raise ValueError("A handoff rule applies to every handoff. Remove its paths and commands.")
    return dict(text=text, paths=paths, commands=commands, phase=phase)


def text_of(rule):
    return rule if isinstance(rule, str) else rule["text"]


def split(block):
    """A rule read from its section of the file. One whose scope cannot be read always applies, scope line and all."""
    found = HEADER.match(block)
    if found:
        try:
            scope = json.loads(found[1])
            if isinstance(scope, dict):
                rule = normalize(dict(scope, text=block[found.end():]))
                if text_of(rule):
                    return rule
        except ValueError:
            pass
    return block


def join(rule):
    """The section of the file that holds a normalized rule."""
    if isinstance(rule, str):
        return rule
    scope = {key: rule[key] for key in ("paths", "commands", "phase") if rule[key]}
    return f"<!-- meridian-scope: {json.dumps(scope, ensure_ascii=False)} -->\n\n{rule['text']}"


def parse(text):
    """The rules in a rules file."""
    return [split(block) for block in store.parse_rules(text)[1]]


def shorten(items):
    """The items as a list in words, naming as many as fit."""
    shown = list(items)
    while len(", ".join(shown)) > MAX_DESCRIPTION and len(shown) > 1:
        shown.pop()
    return ", ".join(shown) + (f" and {len(items) - len(shown)} more" if len(shown) < len(items) else "")


def describe(rule):
    if rule["phase"] == "handoff":
        return "Applies only when handing off finished work."
    when = [f"{words} {shorten(rule[key])}" for key, words in
            (("paths", "touching files matching"), ("commands", "running commands matching")) if rule[key]]
    return f"Applies only when {' or '.join(when) or 'using a tool'}."


def render(rules):
    """Rules as an agent reads them, each scope in words."""
    return "".join(store.RULE_HEADING + (rule if isinstance(rule, str) else describe(rule) + "\n\n" + rule["text"]) + "\n"
                   for rule in rules)


def document(text, scoped=True):
    """A rules file as an agent reads it, with or without its scoped rules. A file without any is left as it is."""
    rules = parse(text)
    if all(isinstance(rule, str) for rule in rules):
        return text
    return store.parse_rules(text)[0] + render([r for r in rules if scoped or isinstance(r, str)])


def session_rules(root, project, provider):
    """The rules a session starts with. Scoped ones wait for their trigger where the agent's hooks can add them."""
    return document(store.rules_text(root, project), provider not in HOOKED)[:store.RULES_LIMIT]


# MARK: Matching

def braces(glob):
    """`*.{py,swift}` as its alternatives, one at a time: a few groups can multiply into millions."""
    found = re.search(r"\{([^{}]*,[^{}]*)\}", glob)
    if not found:
        yield glob
        return
    for part in found[1].split(","):
        yield from braces(glob[:found.start()] + part + glob[found.end():])


def glob_regex(glob):
    """Like .gitignore: `*` stays inside a folder, `**` crosses them, and a pattern without `/` matches at any depth."""
    glob = glob[2:] if glob.startswith("./") else glob
    if glob.endswith("/"):
        glob += "**"
    if "/" not in glob:
        glob = "**/" + glob
    regex = ""
    for token in re.findall(r"\*\*/|\*\*|\*|\?|\[!?\]?[^\]]*\]|.", glob, re.S):
        if len(token) > 2 and token[0] == "[":
            body = token[1:-1].replace("\\", "\\\\")
            regex += "[" + ("^" + body[1:] if body[0] == "!" else body) + "]"
        else:
            regex += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(token) or re.escape(token)
    return regex


def path_match(glob, names):
    for item in itertools.islice(braces(os.path.expanduser(glob)), MAX_TRIGGERS):
        try:
            if any(re.fullmatch(glob_regex(item), name, re.S) for name in names):
                return True
        except re.error:
            continue
    return False


def repository(folder):
    """The checkout that holds a folder, or the folder itself outside Git."""
    path = Path(folder)
    return next((str(p) for p in (path, *path.parents) if (p / ".git").exists()), str(path))


def candidates(name, folders):
    """An absolute path and its spellings relative to each folder's checkout, through symbolic links too."""
    if name.startswith("file://"):
        name = name[7:]
    name, names = os.path.expanduser(name), set()
    for folder in folders:
        path = os.path.normpath(os.path.join(folder, name))
        root = repository(folder)
        # Only the file's folder is resolved: a linked file is touched under its own name.
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        for spelling, base in ((path, root), (real, os.path.realpath(root))):
            names.add(spelling)
            if spelling.startswith(base.rstrip("/") + "/"):
                names.add(spelling[len(base.rstrip("/")) + 1:])
    return names


PATCHED = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$", re.M)


OPERATOR = r"[;<>|&()\n]+"


def command_words(command):
    """The words of a shell command line that can name a file it touches: every argument, except those of commands that
    only print them, and every redirection. Words after a `cd` are read from that folder."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";<>|&()\n")
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        tokens = list(lexer)
    except ValueError:  # An unpaired quote, as in many heredocs.
        tokens = re.findall(OPERATOR + r"|[^\s'\"`;|&<>()]+", command)
    found, folder, program, redirected = [], "", None, False
    for token in tokens:
        if re.fullmatch(OPERATOR, token):
            redirected = "<" in token or ">" in token
            program = program if redirected else None
            continue
        if not redirected:
            if program is None:
                if re.match(r"\w+=", token):
                    continue  # A variable set for the command.
                program = os.path.basename(token)
            elif program in ("echo", "printf"):
                continue
            elif program == "cd":
                if not token.startswith("-") and "$" not in token:
                    folder = os.path.join(folder, os.path.expanduser(token))
                continue
        redirected = False
        if token.startswith("-") and "=" in token:
            token = token.split("=", 1)[1]
        if re.search(r"[\w.]", token) and not token.startswith("-") and "://" not in token:
            found.append(os.path.join(folder, os.path.expanduser(token)))
    return found[:500]


def targets(tool_input):
    """The paths and command lines in a tool call's arguments, for every agent's argument names."""
    paths, commands = [], []

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        if not isinstance(value, dict):
            return
        for key, item in value.items():
            name = re.sub(r"[^a-z]", "", str(key).lower())
            if isinstance(item, str) and item.strip():
                if name in ("command", "commandline", "cmd"):
                    commands.append(item)
                elif name.endswith(("path", "file", "filename", "uri")):
                    paths.append(item.strip())
                elif name in ("patch", "patchtext", "input"):
                    paths.extend(found.strip() for found in PATCHED.findall(item))
            elif isinstance(item, list) and name.endswith(("paths", "files")) and all(isinstance(i, str) for i in item):
                paths.extend(item)
            else:
                visit(item)
    visit(tool_input)
    return paths, commands


@contextlib.contextmanager
def time_limit(seconds):
    """Interrupt matching that takes too long. Python checks for signals while matching, on the main thread only."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def expired(signum, frame):
        raise TimeoutError
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def matches(rule, tool_input, folders):
    """Whether a tool call triggers a rule. `folders` are the ones the agent works in."""
    if isinstance(rule, str) or rule["phase"] != "tool":
        return False
    try:
        with time_limit(MATCH_SECONDS):
            return triggered(rule, tool_input, folders)
    except Exception:  # Too slow, or a pattern nothing foresaw: the other rules still apply.
        return False


def triggered(rule, tool_input, folders):
    if not rule["paths"] and not rule["commands"]:
        return True
    paths, commands = targets(tool_input)
    if any(re.search(pattern, command) for pattern in rule["commands"] for command in commands):
        return True
    if not rule["paths"]:
        return False
    names = set()
    for name in paths + [word for command in commands for word in command_words(command)]:
        names |= candidates(name, folders)
    return any(path_match(glob, names) for glob in rule["paths"])


# MARK: Once per session

def initialize(db):
    # `text` holds a rule that matched where the hook cannot add context, until a hook that can delivers it.
    db.execute("""CREATE TABLE IF NOT EXISTS scoped_rule_uses (terminal TEXT, session TEXT, rule TEXT, text TEXT,
        time REAL, PRIMARY KEY(terminal,session,rule))""")


def claim(db, terminal, session, rules, queue=False):
    """The rules this session has not had, marked as given. Hooks of parallel tool calls never both get one. What
    does not fit in one message stays unclaimed for the next match; a rule too long for any goes whole, on its own."""
    given, size = [], 0
    for rule in rules:
        text = render([rule])
        if given and size + len(text) > store.RULES_LIMIT:
            continue
        digest = hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()
        if db.execute("INSERT OR IGNORE INTO scoped_rule_uses VALUES (?,?,?,?,?)",
                      (terminal, session, digest, text if queue else None, time.time())).rowcount:
            given.append(rule)
            size += len(text)
    return given


def forget(db, terminal, session):
    """The session's context was compacted or cleared, and its rules with it."""
    db.execute("DELETE FROM scoped_rule_uses WHERE terminal=? AND (session=? OR substr(session,1,?)=?)",
               (terminal, session, len(session) + 1, session + ":"))


def project_rules(root, db, terminal):
    """The rules of a terminal's project."""
    row = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
    return parse(store.rules_text(root, store.setting(db, "project:" + (row[0] if row else terminal), "")))


def message(lead, rules):
    return (lead + render(rules)).rstrip() if rules else ""


def tool_rules(root, db, terminal, session, tool_input, folders, queue=False):
    """The text of the rules a tool call triggers for the first time in a session, or ""."""
    folders = [folder for folder in folders if folder]
    end = time.monotonic() + TOTAL_SECONDS
    found = [rule for rule in project_rules(root, db, terminal)
             if time.monotonic() < end and matches(rule, tool_input, folders)]
    return message(TOUCHED, claim(db, terminal, session, found, queue))


def queued(db, terminal, session, lead):
    """The text of the queued rules a session still waits for, or ""."""
    rows = db.execute("SELECT text FROM scoped_rule_uses WHERE terminal=? AND session=? AND text IS NOT NULL "
                      "ORDER BY rowid", (terminal, session)).fetchall()
    return (lead + "".join(text for text, in rows)).rstrip() if rows else ""


def delivered(db, terminal, session):
    db.execute("UPDATE scoped_rule_uses SET text=NULL WHERE terminal=? AND session=?", (terminal, session))


def queued_rules(db, terminal, session):
    """The text of the rules that matched since the last call, for agents whose tool hooks cannot add context."""
    text = queued(db, terminal, session, TOUCHED)
    delivered(db, terminal, session)
    return text


def handoff_rules(root, db, terminal, session, reply, queue=False):
    """The text of the handoff rules a session has not had, when its final reply hands work off; else "". Queued ones
    come back with every handoff until `delivered` is called."""
    import workstream_review
    if not workstream_review.split_handoff(str(reply or "")):
        return ""
    row = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
    if store.is_question(db, row[0] if row else terminal):
        return ""  # Questions are never reviewed.
    found = [r for r in project_rules(root, db, terminal) if not isinstance(r, str) and r["phase"] == "handoff"]
    given = claim(db, terminal, session, found, queue)
    return queued(db, terminal, session, HANDOFF) if queue else message(HANDOFF, given)


# MARK: Claude Code hooks

def claude_stop(bridge, key, sid, event):
    """Send a handoff back once with its rules, as an Outcome; None leaves the stop to the other checks."""
    if event.get("hook_event_name") != "Stop" or event.get("agent_id"):
        return None
    try:
        with bridge.database() as db:
            text = handoff_rules(bridge.ROOT, db, key, sid, event.get("last_assistant_message"))
    except Exception as error:
        trace.record(f"handoff rules failed type={type(error).__name__}")
        return None
    return bridge.manager.Outcome({"decision": "block", "reason": text}, State.WORKING,
                                  "Checking the project's handoff rules.") if text else None


def claude_output(bridge, key, sid, event, output):
    """The hook's output with the rules its tool call triggers added. It never decides the call's permission."""
    name = event.get("hook_event_name")
    try:
        if name == "SessionStart" and event.get("source") != "resume":
            with bridge.database() as db:
                forget(db, key, sid)
        specific = (output or {}).get("hookSpecificOutput") or {}
        # A held or denied call must be answered at once and may never run; one the owner approves gets its rules at
        # PostToolUse. Any other kind of answer has no place for context.
        if (name not in ("PreToolUse", "PostToolUse") or specific.get("permissionDecision") in ("ask", "deny")
                or output and not specific):
            return output
        # A subagent has its own context.
        session = sid + (":" + str(event["agent_id"]) if event.get("agent_id") else "")
        with bridge.database() as db:
            text = tool_rules(bridge.ROOT, db, key, session, event.get("tool_input"),
                              [event.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR")])
    except Exception as error:
        trace.record(f"scoped rules failed type={type(error).__name__}")
        return output
    if not text:
        return output
    context = "\n".join(filter(None, (specific.get("additionalContext"), text)))
    return dict(output or {}, hookSpecificOutput=dict({"hookEventName": name}, **dict(specific, additionalContext=context)))
