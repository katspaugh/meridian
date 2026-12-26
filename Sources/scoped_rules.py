"""Standing rules with an optional scope: when a rule applies, and injecting it only then.

A rule is a plain string, which always applies, or a dict of text, paths, commands and phase. Phases: "tool" rules wait
for a tool call that touches a matching path or runs a matching command (any tool call when the rule names neither);
"handoff" rules wait for the agent to hand its work off. An agent gets each rule once per session. Agents without tool
hooks, reviewers and bots read every rule at once, with its scope in words.

How rules are read, matched and claimed is in Rust, `core/crates/rules`. This module asks it only when there is
something to ask: a rules file without a scoped rule starts no process. Each of these calls writes to the database
itself, so none may be made while the caller's transaction has written.
"""
import os
import re

import core_client
from generated_states import State
import manager_store as store
import workstream_log as trace

# Agents whose hooks can add a rule in the middle of a session.
HOOKED = ("claude", "agy", "opencode")


def scoped(text):
    """Whether a rules file, or a rule in it, may have a scope."""
    return "<!-- meridian-scope: " in text


def ask(command, root="/", **arguments):
    """Without `root`: the command needs no data folder. It waits 10 s for the database at most and matches for 2 s."""
    return core_client.call(root, "rules", command, timeout=15, **arguments)


# MARK: Rules and their file

def normalize(rule):
    """The stored form of a rule: a string when it always applies, or a dict with every field. Raises ValueError."""
    return ask("normalize", rule=rule)


def text_of(rule):
    return rule if isinstance(rule, str) else rule["text"]


def split(block):
    """A rule read from its section of the file. One whose scope cannot be read always applies, scope line and all."""
    return ask("split", section=block) if scoped(block) else block


def join(rule):
    """The section of the file that holds a normalized rule."""
    return rule if isinstance(rule, str) else ask("join", rule=rule)


def parse(text):
    """The rules in a rules file."""
    return ask("parse", text=text) if scoped(text) else store.parse_rules(text)[1]


def document(text, every=True):
    """A rules file as an agent reads it, with or without its scoped rules. A file without any is left as it is."""
    return ask("document", text=text, scoped=every) if scoped(text) else text


def session_rules(root, project, provider):
    """The rules a session starts with. Scoped ones wait for their trigger where the agent's hooks can add them."""
    return document(store.rules_text(root, project), provider not in HOOKED)[:store.RULES_LIMIT]


# MARK: Matching

def whole(value):
    """An agent that cuts its own texts can leave half of a surrogate pair, which is not a character. It becomes one
    that no rule names."""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff]", "\uffff", value)
    if isinstance(value, dict):
        return {whole(key): whole(item) for key, item in value.items()}
    return [whole(item) for item in value] if isinstance(value, list) else value


def matches(rule, tool_input, folders):
    """Whether a tool call triggers a rule. `folders` are the ones the agent works in."""
    return ask("matches", rule=rule, input=whole(tool_input), folders=folders)


# MARK: Once per session

def initialize(db):
    # `text` holds a rule that matched where the hook cannot add context, until a hook that can delivers it.
    db.execute("""CREATE TABLE IF NOT EXISTS scoped_rule_uses (terminal TEXT, session TEXT, rule TEXT, text TEXT,
        time REAL, PRIMARY KEY(terminal,session,rule))""")


def owner(db, terminal):
    row = db.execute("SELECT stream FROM workstream_terminals WHERE id=?", (terminal,)).fetchone()
    return row[0] if row else terminal


def project_text(root, db, terminal):
    """The rules file of a terminal's project."""
    return store.rules_text(root, store.setting(db, "project:" + owner(db, terminal), ""))


def forget(root, db, terminal, session):
    """The session's context was compacted or cleared, and its rules with it."""
    if db.execute("SELECT 1 FROM scoped_rule_uses WHERE terminal=?", (terminal,)).fetchone():
        ask("forget", root, terminal=terminal, session=session)


def tool_rules(root, db, terminal, session, tool_input, folders, queue=False):
    """The text of the rules a tool call triggers for the first time in a session, or ""."""
    text = project_text(root, db, terminal)
    return ask("tool", root, text=text, terminal=terminal, session=session, input=whole(tool_input), folders=folders,
               queue=queue) if scoped(text) else ""


def queued_rules(root, db, terminal, session):
    """The text of the rules that matched since the last call, for agents whose tool hooks cannot add context."""
    waiting = db.execute("SELECT 1 FROM scoped_rule_uses WHERE terminal=? AND session=? AND text IS NOT NULL",
                         (terminal, session)).fetchone()
    return ask("queued", root, terminal=terminal, session=session) if waiting else ""


def delivered(root, terminal, session):
    ask("delivered", root, terminal=terminal, session=session)


def handoff_rules(root, db, terminal, session, reply, queue=False):
    """The text of the handoff rules a session has not had, when its final reply hands work off; else "". Queued ones
    come back with every handoff until `delivered` is called."""
    import workstream_review
    if not workstream_review.split_handoff(str(reply or "")):
        return ""
    text = project_text(root, db, terminal)
    if not scoped(text) or store.is_question(db, owner(db, terminal)):  # Questions are never reviewed.
        return ""
    return ask("handoff", root, text=text, terminal=terminal, session=session, queue=queue)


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
                forget(bridge.ROOT, db, key, sid)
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
