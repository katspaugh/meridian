#!/usr/bin/env python3
"""What every command of Sources/activity_writes.py writes and returns, as cases for the core's (core/crates/core).

Usage: core_commands.py [--check] [FILE]    (FILE is core/crates/core/tests/commands.jsonl unless given)

It runs the real commands in a temporary home, each on many sets of rows. All texts are made up. A command without a
case is an error, and the names of the arguments are those of Python's parameters. --check writes nothing and exits with
1 when FILE is not what the commands do today.

FILE has three kinds of lines. {"schema":[…]} creates the database. {"world":N,"rows":{…}} is the content of its tables
that a command may find. {"command":…,"args":{…},"outcomes":[…]} is a call; each outcome names the worlds, the result,
and the whole content of each table that changed. The clock stands still at 1000.
"""
import argparse
import contextlib
import inspect
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "core/crates/core/tests/commands.jsonl"
KEY, SESSION, LAUNCH, NOW = "t-1", "s", "launch", 1000.0
LONG = "Ünïcode 🙂 \"\\\n\x7f" * 150  # 2,100 characters: longer than a detail may be.

sys.path.insert(0, str(ROOT / "Sources"))
sys.dont_write_bytecode = True
from generated_states import Reason, State  # noqa: E402  (It reads nothing from the home.)

TRUST = "Antigravity asks whether to trust this folder. Answer in its terminal."


def world(state=State.WORKING, detail="Something.", session=SESSION, reason=None, provider="claude", activity=True, **tables):
    """The rows of terminal t-1 and of another one, which no command may touch."""
    rows = dict(activity=[["other", SESSION, State.WORKING, "Something.", None]],
                workstream_terminals=[["other", "stream", provider, "Terminal"]],
                manager_tools=[["other", SESSION, "Reading a.md", 1.0], [KEY, SESSION, "Reading b.md", 2.0]],
                activity_reasons=[["other", "Something.", Reason.ERROR]], agent_errors=[["other", "Something."]],
                manager_settings=[["opencode_launch:" + KEY, LAUNCH]],
                agy_terminals=[[KEY, LAUNCH, 7, 3, None, 5.0, None], ["other", LAUNCH, 7, 3, None, 5.0, None]])
    if activity:
        rows["activity"].append([KEY, session, state, detail, "earlier.jsonl"])
        rows["workstream_terminals"].append([KEY, "stream", provider, "Terminal"])
    if reason:
        rows["activity_reasons"].append([KEY, detail, reason])
    for table, more in tables.items():
        rows[table] = rows.get(table, []) + more if table not in ("manager_tools", "agy_terminals") else more
    return rows


def agy(pid=7, turns=3, parked=None, launch=LAUNCH):
    return dict(provider="agy", agy_terminals=[[KEY, launch, pid, turns, None, 5.0, parked]])


def question(session=SESSION, detail="Which?", reply="A.", status="resolved"):
    return dict(linear_stopped_questions=[[4, session, detail]],
                linear_questions=[[4, "comment", None, reply, None, session, 0]],
                manager_asks=[[4, 1.0, "stream", KEY, "Which?", "[]", None, status]])


def worlds():
    agent = [KEY, SESSION, "a1", "Explore", State.WORKING, "a1.jsonl", "Found it."]
    yield world(activity=False, manager_tools=[], agy_terminals=[])
    for state in (State.WORKING, State.NEEDS_YOU, State.READY, State.REVIEW, State.OFFLINE):
        yield world(state)
        yield world(state, reason=Reason.PERMISSION)
    yield world(State.WORKING, "Meridian is reading Claude’s question.", reason=Reason.REVIEWING)
    yield world(State.WORKING, "The manager is reviewing a plan.")
    yield world(State.NEEDS_YOU, "Meridian is asking for you.", reason=Reason.QUESTION)
    yield world(State.WORKING, "Overloaded.", reason=Reason.PERMISSION)
    yield world(State.NEEDS_YOU, "Overloaded.", reason=Reason.PERMISSION)
    yield world(State.READY, "Turn interrupted.")
    yield world(State.READY, "Turn interrupted.", manager_settings=[["claude_interrupted:" + KEY, "9e9 p1"]])  # Later than any.
    yield world(manager_settings=[["claude_interrupted:" + KEY, "9e9 p1"]])
    yield world(State.READY, None, session=None)
    yield world(session="old")
    yield world(manager_settings=[["claude_queued:" + KEY, "1"]])
    yield world(closed_terminals=[[KEY], ["other"]])
    yield world(workstream_terminals=[["third", "stream", "codex", "Codex"], ["fourth", "stream", "codex", "Codex 2"]])
    for state in (State.WORKING, State.NEEDS_YOU, State.FINISHED):
        yield world(agents=[[*agent[:4], state, *agent[5:]]], agent_sessions=[[KEY, SESSION, "first.jsonl"]])
    yield world(agents=[[*agent[:3], None, State.FINISHED, None, None]], agent_sessions=[["other", SESSION, "now.jsonl"]])
    yield world(provider="codex", codex_children=[[KEY, "c1", "Look", "Explorer", State.WORKING], [KEY, "c2", "Test", "Subagent", State.WORKING],
                                                  ["other", "c1", "Look", "Explorer", State.WORKING]])
    for rows in (dict(), dict(closed_terminals=[[KEY]]), dict(session="old")):
        yield world(provider="opencode", **rows)
    yield dict(world(provider="opencode"), manager_settings=[["opencode_launch:" + KEY, "another"]])
    for state, detail in ((State.WORKING, "Antigravity is continuing."), (State.NEEDS_YOU, "Approve or reject."), (State.NEEDS_YOU, TRUST),
                          (State.READY, TRUST), (State.READY, "Antigravity is ready for a prompt.")):
        for terminal in (agy(), agy(pid=None, turns=0), agy(launch="another"),
                         agy(parked=json.dumps([State.REVIEW, "Fertig – 🙂."]))):
            yield world(state, detail, **terminal)
    for parked in ("{", "[1, 2]", "[\"Ready\"]", "null"):
        yield world(State.NEEDS_YOU, TRUST, **agy(parked=parked))
    yield dict(world(**agy()), agy_terminals=[[KEY, LAUNCH, 7, 3, "/x", 5.0, None]])
    for rows in (question(), question(session="old"), question(detail="Other?"), question(reply=None, status="open"),
                 question(status="open")):
        yield world(State.NEEDS_YOU, "Which?", **rows)
    yield world(State.WORKING, "Which?", **question())


def calls():
    """(command, arguments) of every call. `bridge` and `gone` are not given: they stay in Python."""
    for name in ("remove_terminal", "close_terminal", "reopen_terminal", "to_shell", "codex_empty", "agy_answered"):
        yield name, (KEY,)
    for name in ("register", "add_terminal", "open_reviewer"):
        for key, provider in ((KEY, "claude"), ("new", "codex"), ("new", "opencode")):
            if name != "add_terminal" or key == "new":
                yield name, (key, "stream", provider, "Name")
    for keep in (False, True):
        yield "open_terminal", (KEY, "Claude is ready for a prompt.", None, None, keep)
        yield "open_terminal", (KEY, "Claude is ready for a prompt.", "resumed", "now.jsonl", keep)
    yield "vanished", ([],)
    yield "vanished", ([(KEY, SESSION, "earlier.jsonl"), ("other", SESSION, None)],)
    yield "vanished", ([(KEY, None, "earlier.jsonl"), ("other", SESSION, "earlier.jsonl")],)
    yield "reviewing", (KEY, SESSION, "Meridian is reviewing a command.")
    yield "linear_reply", (KEY, 4)
    yield "linear_reply", (KEY, 5)
    yield from claude_calls()
    for session, transcript in ((SESSION, "now.jsonl"), (SESSION, "first.jsonl"), (None, "now.jsonl")):
        yield "agent_session", (KEY, session, transcript)
    yield "codex_thread", (KEY, "thread")
    for state, detail, error in ((State.WORKING, "Codex is working.", False), (State.NEEDS_YOU, "Overloaded.", True),
                                 (State.NEEDS_YOU, LONG, True), (State.WORKING, "Something.", False)):
        yield "codex_state", (KEY, SESSION, state, detail, error)
        yield "opencode_state", (KEY, SESSION, LAUNCH, state, detail, error)
    yield "codex_waiting", (KEY, "Codex opens the conversation.")
    yield "codex_child", (KEY, "c1", "Read", "Subagent", State.FINISHED)
    yield "codex_child", (KEY, "c3", "Read", "Subagent", State.WORKING)
    for children in ([], ["c1"], ["c1", "c2", "c4"]):
        yield "codex_children_gone", (KEY, children)
    yield "opencode_started", (KEY, "new", State.READY)
    yield "agy_pid", (KEY, LAUNCH, 9)
    yield "agy_folder", (KEY, "/new")
    yield "agy_asks", (KEY, State.READY, LONG)
    for turns in (0, 3, 4):
        yield "agy_canceled", (KEY, LAUNCH, turns)
    for trusted in (True, False):
        yield "agy_started", (KEY, "new", "/new", trusted)
        yield "agy_checking", (KEY, LAUNCH, 3, State.WORKING, "Antigravity checks its change.", trusted)
        yield "agy_checking", (KEY, LAUNCH, 4, State.WORKING, "Antigravity checks its change.", trusted)
        for turns, session, state, detail in ((3, SESSION, State.REVIEW, "All done."), (3, SESSION, State.NEEDS_YOU, LONG),
                                              (3, "old", State.NEEDS_YOU, "Overloaded."), (4, SESSION, State.REVIEW, "All done.")):
            yield "agy_stopped", (KEY, LAUNCH, turns, session, state, detail, trusted)
        for event, tool, held in (
                (dict(hookEventName="SessionStart"), None, None), (dict(hookEventName="SessionStart", transcriptPath="now.jsonl"), None, None),
                (dict(hookEventName="PreToolUse"), "Run the tests", None), (dict(hookEventName="PreToolUse"), LONG, "Approve or reject."),
                (dict(hookEventName="PostToolUse"), None, None), (dict(hookEventName="PreInvocation", invocationNum=0), None, None),
                (dict(hookEventName="PreInvocation", invocationNum=2), None, None), (dict(hookEventName="PreInvocation"), None, None),
                (dict(hookEventName="Stop"), None, None), ({}, None, None)):
            yield "agy_event", (KEY, LAUNCH, 7, dict(event, conversationId=SESSION), tool, held, trusted)
        yield "agy_event", (KEY, LAUNCH, 8, dict(hookEventName="PostToolUse", conversationId="nested"), None, None, trusted)


def claude_calls():
    names = ("SessionStart", "UserPromptSubmit", "PermissionRequest", "PermissionDenied", "PreToolUse", "PostToolUse",
             "PostToolUseFailure", "Stop", "StopFailure", "SubagentStart", "SubagentStop", "Notification")
    for name in names:
        event = dict(hook_event_name=name)
        for one in (event, dict(event, agent_id="a1"), dict(event, agent_id="")):
            yield "claude_tool", (KEY, SESSION, one, "Reading notes.md" if name == "PreToolUse" else None)
        yield "subagent", (KEY, SESSION, dict(event, agent_id="a1"))
        yield "claude_state", (KEY, SESSION, event, State.NEEDS_YOU, "Overloaded.", False)
        yield "claude_state", (KEY, SESSION, event, State.NEEDS_YOU, "Overloaded.", True)
        yield "claude_state", (KEY, SESSION, dict(event, transcript_path="now.jsonl"), State.WORKING, LONG, False)
    yield "subagent", (KEY, SESSION, dict(hook_event_name="SubagentStop"))
    yield "subagent", (KEY, SESSION, dict(hook_event_name="SubagentStop", agent_id="a1", agent_type="Plan",
                                          agent_transcript_path="now-a1.jsonl", last_assistant_message=LONG))
    for prompt in ("p1", "p2"):
        tool, esc = dict(hook_event_name="PreToolUse", prompt_id=prompt), dict(hook_event_name="Interrupt", reason="stop", prompt_id=prompt)
        for one in (tool, dict(tool, agent_id="a1")):
            yield "claude_tool", (KEY, SESSION, one, "Reading notes.md")
        yield "claude_state", (KEY, SESSION, tool, State.NEEDS_YOU, "Overloaded.", False)
        yield "claude_tool", (KEY, SESSION, esc, None)
        yield "claude_state", (KEY, SESSION, esc, State.READY, "Turn interrupted.", False)
    yield "claude_state", (KEY, SESSION, dict(hook_event_name="Interrupt", reason="permission_denied"), State.READY, "Turn interrupted.", False)
    start = dict(hook_event_name="SessionStart", source="compact")
    yield "claude_tool", (KEY, SESSION, start, None)
    yield "claude_state", (KEY, SESSION, start, State.READY, "Claude is ready for a prompt.", False)
    yield "claude_tool", (KEY, SESSION, dict(hook_event_name="UserPromptSubmit", notice=True), None)
    yield "claude_tool", (KEY, SESSION, dict(hook_event_name="UserPromptSubmit", notice=False), None)
    for reason in ("permission_denied", "stop"):
        event = dict(hook_event_name="Interrupt", reason=reason)
        for one in (event, dict(event, agent_id="a1")):
            yield "claude_tool", (KEY, SESSION, one, None)
        yield "claude_state", (KEY, SESSION, event, State.READY, "Turn interrupted.", False)
    refusal = dict(hook_event_name="Interrupt", reason="permission_denied")
    yield "claude_state", (KEY, SESSION, refusal, State.WORKING, "Claude is working on your request.", True)
    for kind in ("permission_prompt", "elicitation_dialog", "other"):
        event = dict(hook_event_name="Notification", notification_type=kind)
        yield "claude_state", (KEY, SESSION, event, State.NEEDS_YOU, "Claude needs you.", False)


def run():
    import activity_schema
    import activity_writes
    activity_writes.time.time = lambda: NOW
    commands = {name: found for name, found in vars(activity_writes).items() if hasattr(found, "__wrapped__") and "db" in inspect.signature(found).parameters and name != "writing"}
    db = sqlite3.connect(":memory:")
    activity_schema.migrate(db, Path(os.environ["MERIDIAN_HOME"]) / "activity.sqlite")
    schema = [sql for sql, in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
    tables = [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    yield dict(schema=schema)
    found = list(worlds())
    for number, rows in enumerate(found):
        yield dict(world=number, rows=rows)

    def content():
        return {table: sorted(([*row] for row in db.execute(f"SELECT * FROM {table}")), key=json.dumps) for table in tables}

    missing = set(commands)
    for name, values in calls():
        missing.discard(name)
        names = [name for name in inspect.signature(commands[name]).parameters if name != "db"]
        outside = {name: found for name, found in (("bridge", None), ("gone", contextlib.nullcontext)) if name in names}
        names = [name for name in names if name not in outside]
        if len(names) != len(values):
            raise SystemExit(f"{name} has other parameters now: {names}")
        args = dict(zip(names, values))
        outcomes = {}
        for number, rows in enumerate(found):
            with db:
                for table in tables:
                    db.execute(f"DELETE FROM {table}")
                for table, lines in rows.items():
                    for line in lines:
                        db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(line))})", line)
            before = content()
            result = commands[name](db, **args, **outside)
            after = content()
            changed = {table: after[table] for table in tables if after[table] != before[table]}
            outcomes.setdefault(json.dumps(dict(result=result, rows=changed)), []).append(number)
        yield dict(command=name, args=args, outcomes=[dict(worlds=numbers, **json.loads(made)) for made, numbers in outcomes.items()])
    if missing:
        raise SystemExit(f"No case for: {', '.join(sorted(missing))}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("file", nargs="?", type=Path, default=CASES)
    options = parser.parse_args()
    path = options.file.resolve()
    with tempfile.TemporaryDirectory() as home:
        os.environ.clear()
        os.environ.update(HOME=home, MERIDIAN_HOME=home, PATH="/usr/bin:/bin", TMPDIR=home)
        lines = [json.dumps(line, ensure_ascii=False, separators=(",", ":")) for line in run()]
    text = "\n".join(lines) + "\n"
    outcomes = sum(line.count('"worlds":') for line in lines)
    if options.check:
        if not path.exists() or path.read_text() != text:
            sys.exit(f"{path.name} is not what the commands do today. Run {Path(__file__).name}, and change the core with it.")
    else:
        path.write_text(text)
    print(f"{len(lines)} lines, {outcomes} outcomes, {len(text)} bytes")


if __name__ == "__main__":
    main()
