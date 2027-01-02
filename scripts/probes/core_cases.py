#!/usr/bin/env python3
"""What the bridge does with every kind of agent event, as cases for the core's reducer (core/crates/state).

Usage: core_cases.py [--check] [FILE]    (FILE is core/crates/state/tests/cases.jsonl unless given)

It runs the real handlers (`streams.hook`, `streams.agy_hook`, `opencode-event`) with the event log on, in a temporary
home, over every combination of event, starting rows, session, main agent or subagent, and decision, and keeps what the
event log recorded. Only what is outside the bridge is replaced: agents, git snapshots, the list of workstreams. All
texts are made up. --check writes nothing and exits with 1 when FILE is not what the bridge does today.

FILE has two kinds of lines. {"start":N,"rows":{…}} is one set of rows an event may find. {"line":{…},"outcomes":[…]}
is an event as the log records it, without its rows; each outcome names the starts ("0-3,7") and the rows that changed,
null for a row that went. No outcomes: a gate refused the call before any row was read.

core/crates/core/tests/turns.jsonl is written with it. Each of its lines is a few events of one terminal in the order in
which their hooks came, with the second at which each began and the rows after it.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "core/crates/state/tests/cases.jsonl"
TURNS = ROOT / "core/crates/core/tests/turns.jsonl"
JOBS = 3
KEY, SESSION, AGENT, LAUNCH = "t-1", "s", "a1", "launch"

sys.path.insert(0, str(ROOT / "Sources"))
sys.dont_write_bytecode = True
from generated_states import STATES, Reason, State  # noqa: E402  (It reads nothing from the home.)

TRUST = "Antigravity asks whether to trust this folder. Answer in its terminal."
LONG = "Ünïcode 🙂 " * 700  # Longer than every limit: 100 for a tool line, 2,000 for a detail, 4,000 for the log.


def activity_starts():
    """The terminal's own rows: every state with and without a reason, reviewed or not, and the odd ones."""
    tool = [SESSION, "Reading notes.md"]
    for state in STATES:
        yield [state, "Something."], None, tool
        yield [state, "Something."], ["Something.", Reason.PERMISSION], tool
        yield [state, "Meridian is reading Claude’s question."], ["Meridian is reading Claude’s question.", Reason.REVIEWING], tool
        yield [state, "The manager is reviewing a plan."], None, tool  # Written before reasons were recorded.
    yield [State.READY, "Something."], None, None
    yield [State.WORKING, "Something."], None, ["old", "Reading notes.md"]
    yield [State.NEEDS_YOU, "Meridian is asking for you."], ["Meridian is asking for you.", Reason.QUESTION], tool
    yield [State.NEEDS_YOU, "Something."], ["Something else.", Reason.ERROR], tool  # A reason for an earlier detail.
    yield [State.NEEDS_YOU, "Meridian is asking."], ["Something else.", Reason.ERROR], tool
    yield [State.READY, None], None, None
    # Rows that already show what some event writes, so its update changes neither word and no trigger runs.
    for state, detail in ((State.WORKING, "Antigravity is continuing."), (State.NEEDS_YOU, TRUST),
                          (State.READY, "Turn interrupted."), (State.NEEDS_YOU, "Overloaded."),
                          (State.WORKING, "Claude is continuing."), (State.REVIEW, "All done.")):
        yield [state, detail], [detail, Reason.ERROR], tool


def starts():
    """Every set of rows an event may find, as `event_log.rows` gives them."""
    found = []
    for session in (SESSION, "old"):
        for (state, detail), reason, tool in activity_starts():
            found.append(dict(activity=[session, state, detail, "earlier.jsonl"], reason=reason, tool=tool))
    found.append(dict(activity=[None, State.READY, "Shell is ready.", None], reason=None, tool=None))
    found.append(dict(activity=None, reason=None, tool=None))
    main = len(found)
    # A subagent's events find the same rows with a subagent at work, and every state of the subagent.
    working = ["Explore", State.WORKING, None, None]
    found += [dict(rows, agent=working) for rows in found[:main]]
    for session in (SESSION, "old"):
        rows = dict(activity=[session, State.WORKING, "Something.", None], reason=None, tool=None)
        found.append(rows)
        found += [dict(rows, agent=[role, state, path, result]) for state in STATES
                  for role, path, result in (("Explore", "a1.jsonl", "Found it."), (None, None, None))]
    return found, range(main), range(main, len(found))


STARTS, MAIN, SUBAGENT = starts()


class Kept(sqlite3.Connection):
    def close(self):
        pass


class Bench:
    """The bridge in a temporary home, with what lies outside it replaced."""
    def __init__(self, home):
        self.home = Path(home).resolve()
        os.environ.clear()
        os.environ.update(HOME=str(self.home), MERIDIAN_HOME=str(self.home / "data"), PATH="/usr/bin:/bin",
                          TMPDIR=str(self.home), MERIDIAN_TERMINAL=KEY, MERIDIAN_AGY_LAUNCH=LAUNCH)
        # Relative transcript paths, so that no case holds a folder of this machine.
        os.chdir(self.home)
        import streams
        self.bridge, self.lines = streams, []
        streams.TERMINALS = self.home / "sockets"
        settings = streams.agy_session.settings_file()
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"trustedWorkspaces": [str(self.home)]}))
        for reply in ("All done.", LONG):
            step = dict(type="PLANNER_RESPONSE", content=reply)
            Path("long.jsonl" if reply == LONG else "reply.jsonl").write_text(json.dumps(step) + "\n")
        # One connection in memory for the whole run: a run opens the database about ten times, 40,000 times over.
        kept = sqlite3.connect(":memory:", factory=Kept)
        streams.activity_schema.migrate(kept, self.home / "data" / "activity.sqlite")
        streams.database = lambda: kept
        streams.streams = lambda **_: []
        streams.checkpoints.boundary = lambda *_: None
        streams.agent_context = lambda *_, **__: "Guide."
        # Through JSON, as in the file. Writing the file has its own tests.
        streams.event_log.write = lambda root, line: self.lines.append(json.loads(json.dumps(line)))
        self.review, self.gate, self.rules = streams.manager.review, streams.question_gate, streams.scoped_rules.handoff_rules
        self.agy_access = streams.agy_key_access
        with streams.database() as db:
            self.tables = [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                                        "AND name NOT LIKE 'sqlite_%'")]

    def reset(self, rows, provider, trusted=True, launch=LAUNCH, pid=None, closed=False, over=None):
        with self.bridge.database() as db:
            for table in self.tables:
                db.execute(f"DELETE FROM {table}")
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)", (KEY, KEY, provider, "Terminal"))
            if rows["activity"]:
                db.execute("INSERT INTO activity VALUES (?,?,?,?,?)", (KEY, *rows["activity"]))
            if rows["reason"]:
                db.execute("INSERT INTO activity_reasons VALUES (?,?,?)", (KEY, *rows["reason"]))
            if rows["tool"]:
                db.execute("INSERT INTO manager_tools VALUES (?,?,?,0)", (KEY, *rows["tool"]))
            if rows.get("agent"):
                db.execute("INSERT INTO agents VALUES (?,?,?,?,?,?,?)", (KEY, SESSION, AGENT, *rows["agent"]))
            if closed:
                db.execute("INSERT INTO closed_terminals VALUES (?)", (KEY,))
            self.bridge.manager_store.set_setting(db, "opencode_launch:" + KEY, launch)
            if over:
                self.bridge.manager_store.set_setting(db, over + KEY, "9e9")
            db.execute("INSERT INTO agy_terminals (id,launch,pid,turns,folder) VALUES (?,?,?,1,?)",
                       (KEY, launch, os.getppid() if pid is None else pid, str(self.home / ("" if trusted else "new"))))

    def run(self, case, rows):
        """Handle the case's event on these rows. Returns its line from the event log."""
        bridge, self.lines[:] = self.bridge, []
        if rows:  # Else it goes on from the last case.
            self.reset(rows, case["provider"], **case.get("terminal", {}))
        if "at" in case:
            os.environ["MERIDIAN_HOOK"] = f"{case['at']}-1 {case['at']} 1"  # As `meridian hook` says when it began.
        outcome = case.get("decision")
        bridge.manager.review = (lambda *_: bridge.manager.Outcome(*outcome)) if outcome else self.review
        reply = case.get("consult")
        bridge.manager.brain.consult = lambda *_, **__: reply
        if "consult" in case:
            with bridge.database() as db:
                bridge.manager_store.set_setting(db, "bot_paused:manager", "0")
        bridge.question_gate = failing if case.get("gate") == "failed" else self.gate
        bridge.agy_key_access = failing if case.get("gate") == "failed" else self.agy_access
        bridge.scoped_rules.handoff_rules = lambda *_, **__: case.get("rules") or ""
        captured, meanwhile, fails = case.get("handoff"), case.get("meanwhile"), case.get("fails")
        attempts = []

        def capture(key, session, detail, current):
            attempts.append(key)
            if case.get("capture") == "failed":
                raise RuntimeError
            if meanwhile:  # The terminal went on while the change was captured.
                with bridge.database() as db:
                    db.execute(meanwhile)
            return tuple(captured) if captured else (State.REVIEW, detail)
        bridge._capture_handoff = capture
        call = dict(claude=lambda: bridge.hook(KEY, SESSION, case.get("mode", "")), agy=bridge.agy_hook,
                    opencode=lambda: bridge.main("opencode-event", KEY, SESSION, LAUNCH))[case["provider"]]
        stdin, sys.stdin = sys.stdin, io.StringIO(json.dumps(case["event"]))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                call()
        except Exception as error:  # The agent only sees the hook fail.
            if type(error).__name__ != fails:
                raise
        finally:
            sys.stdin = stdin
        # A line of the Manager's own while it reviewed comes first. Its rows are right by definition.
        *written, line = self.lines
        if [item["source"] for item in written] not in ([], ["manager"]):
            raise SystemExit(f"More than one line: {case}")
        if line.get("failed") != (None if case.get("capture") == "failed" and not attempts else fails):
            raise SystemExit(f"{line.get('failed')} in {case}")
        if outcome:
            log = bridge.event_log
            outcome = log.shorten(outcome[0], log.OUTPUT_LIMIT), *outcome[1:]
        if outcome and line["decision"] != dict(zip(("output", "state", "detail"), outcome)):
            raise SystemExit(f"The decision did not reach the line: {case}")
        if captured and line.get("handoff", {}).get("detail") not in (None, captured[1]):
            raise SystemExit(f"The handoff did not reach the line: {case}")
        line.pop("seconds", None)  # A refused call has none.
        return dict(line, time=0)


def queue(*operations):
    """A transcript with these lines about Claude's queue: (operation, second), or a text as it is."""
    return "".join(one if isinstance(one, str) else dump(dict(type="queue-operation", operation=one[0], content="Also this.",
                   timestamp=f"1970-01-01T00:00:{one[1]:06.3f}Z")) + "\n" for one in operations)


def turns():
    """Hooks that came in another order than they began, or that find a transcript: (second, event, the transcript)."""
    def named(name, **more):
        return dict(more, hook_event_name=name, session_id=SESSION)
    prompt, no = named("UserPromptSubmit"), named("Interrupt", reason="permission_denied")
    calls, asks = named("PreToolUse", tool_name="Read", tool_input={}), named("PermissionRequest", tool_name="Read")
    notice = named("Notification", notification_type="permission_prompt", message="Claude needs your permission.")
    # The refusal of the turn before comes late, and may not let in what the newest refusal keeps out.
    yield (20, prompt), (21, calls), (22, asks), (24, no), (19, no), (23, notice), (23.5, calls)
    # It comes after the next prompt, which has asked again.
    yield (10, prompt), (11, asks), (20, prompt), (21, calls), (22, notice), (19, no), (24, no)
    # A prompt's own hook comes late, and may not let in a refusal from before the newest prompt.
    yield (20, prompt), (18, prompt), (21, asks), (19, no), (23, notice), (24, named("Interrupt", reason="stop"))
    esc, compacted, done = named("Interrupt", reason="stop"), named("SessionStart", source="compact"), named("PostToolUse", tool_name="Read")
    # Esc ends the turn, and what began before it comes late. The next turn is its own, also when Esc comes after its prompt.
    yield (10, prompt), (11, calls), (13, esc), (12, done), (12.5, calls), (20, prompt), (19, esc), (21, calls), (22, esc)
    # Esc overtakes the hook of a new prompt, with which Claude goes on: only its first tool shows that, and no subagent's.
    of = lambda event, number: dict(event, prompt_id=f"p{number}")
    yield ((10, prompt), (11, calls), (13, of(esc, 1)), (12.9, prompt), (13.5, of(dict(calls, agent_id=AGENT), 2)), (14, of(calls, 2)), (15, done),
           (16, named("Stop")))
    yield (10, prompt), (13, of(no, 1)), (12.9, prompt), (14, of(dict(calls, tool_name="AskUserQuestion"), 2)), (15, esc)
    # A tool of the interrupted prompt does not, though its hook looked at the clock after Esc's, nor one that names no prompt.
    for tool in (of(calls, 1), of(dict(calls, tool_name="AskUserQuestion"), 1), calls):
        yield (10, prompt), (13, of(esc, 1)), (13.1, tool), (20, prompt), (21, of(calls, 2)), (22, of(no, 2)), (22.1, of(calls, 1)), (22.2, of(calls, 2))
    # The hook of the Esc before ends last, and says nothing about whose turn the newer one ended.
    yield (10, prompt), (15, of(esc, 2)), (13, of(esc, 1)), (15.1, of(calls, 2)), (16, of(calls, 3))
    yield (10, prompt), (11, calls), (15, of(no, 2)), (13, of(no, 1)), (15.1, of(calls, 2)), (16, of(calls, 3))
    # A permission prompt, or a question, opens just before a typed prompt is queued, whichever hook ends first. It stays shown
    # until a later prompt says that it was answered, and a refusal lets the queued one go.
    question = named("PreToolUse", tool_name="AskUserQuestion", tool_input={})
    for ask in (asks, question):
        yield (10, prompt), (11, calls), (12, ask), (12.07, prompt), (15, no), (16, named("Stop"))
        yield (10, prompt), (11, calls), (12.07, prompt), (12, ask), (12.2, prompt), (14, prompt), (15, done)
        yield (10, prompt), (11, calls), (12, ask), (12.07, prompt), (18, notice), (18.5, prompt)
        # Both owners have the same limit, `JUST`.
        for limit in (12.99, 13):
            yield (10, prompt), (11, calls), (12, ask), (limit, prompt), (15, no)
    # What was asked before an Interrupt, or before a turn that began since, stays late also when a prompt is queued after that.
    yield (10, prompt), (11, calls), (13, esc), (14, prompt), (15, calls), (16, prompt), (12, asks)
    # Nor does it matter that the Interrupt's own hook was slower than that of the next prompt, which so looked queued.
    yield (10, prompt), (11, calls), (14, prompt), (13, no), (12, asks), (15, calls)
    # The owner has allowed the call, and then Esc ends the turn while the command runs. Claude goes on with the queued prompt.
    yield (10, prompt), (11, calls), (12, asks), (12.07, prompt), (20, esc), (21, calls), (22, asks), (19, esc), (23, no)
    yield (10, prompt), (11, calls), (11.5, prompt), (12, asks), (20, esc), (21, calls), (25, named("Stop"))
    # The queued prompt's hook began before that of the permission prompt, and ends last.
    yield (10, prompt), (11, calls), (12, asks), (11.95, prompt), (15, no), (16, named("Stop"))
    # A prompt comes within the limit after the No to it, and its hook overtakes that of the No.
    yield (10, prompt), (11, calls), (12, asks), (12.95, prompt), (12.6, no), (16, named("Stop"))
    # A prompt that was sent while the hook of the turn's Stop ran is no reason to end the turn that it began.
    yield (10, prompt), (11, calls), (12, done), (14, prompt), (15, calls)
    # A prompt that came while the turn ran may go on after Esc, so nothing changes, until a turn that began with none.
    yield (10, prompt), (11, calls), (12, prompt), (13, esc), (14, done), (15, esc), (16, named("Stop")), (20, prompt), (21, esc)
    # Claude had taken the prompt into the turn, so Esc did end it: the next prompt looks queued too, until a turn ends.
    yield (10, prompt), (11, calls), (12, prompt), (13, esc), (14, prompt), (15, esc), (16, prompt), (17, named("Stop")), (18, prompt), (19, esc)
    # The hook of a prompt comes after the next prompt's, with a tool noted, and after the turn has ended.
    yield (10, prompt), (13, prompt), (14, calls), (12, prompt), (15, esc), (16, named("Stop")), (12, prompt), (20, prompt), (21, esc), (19, prompt)
    yield (10, prompt), (11, calls), (12, asks), (13, prompt), (14, esc), (15, named("StopFailure")), (20, prompt), (21, esc)
    # Claude goes on with a queued prompt after a refusal too. The refused prompt's own events come late, and so may the refusal.
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (15, no), (14, notice), (14.5, calls), (16, done), (17, named("Stop")), (20, prompt), (21, asks), (22, no)
    yield (10, prompt), (11, calls), (12, prompt), (13, notice), (20, prompt), (19, no), (21, asks), (22, no), (21.5, asks)
    # The queued prompt takes the line of the tool away whose permission prompt comes after it.
    yield (10, prompt), (11, calls), (12, prompt), (13, asks), (14, no), (15, named("StopFailure"))
    yield (10, prompt), (11, calls), (12, prompt), (13, asks), (15, named("StopFailure")), (14, no)
    # Claude takes all that is queued at the first refusal, so a second one ends the turn, unless another prompt came.
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (14, no), (15, calls), (16, asks), (17, no), (20, prompt), (21, asks), (22, no)
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (14, no), (15, calls), (16, asks), (16.5, prompt), (17, no), (18, named("Stop"))
    # The refusal's hook is slow, and the queued prompt's turn asks for a permission before it.
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (15, calls), (16, asks), (14, no), (17, no)
    # The hook of the first turn's Stop was killed, so the next prompt looks queued.
    yield (10, prompt), (11, calls), (20, prompt), (21, asks), (22, no)
    # Claude had taken the prompt into the turn and stops after the refusal, but the transcript cannot be read. The terminal
    # says Working, and the next prompt looks queued too, until a turn ends.
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (15, asks), (16, no), (20, prompt), (21, calls), (22, asks), (23, no), (24, named("Stop")), (30, prompt), (31, asks), (32, no)
    # The transcript shows it, so the refusal ends the turn, and the next turn is its own. So it is with Esc, also while Claude thinks.
    known, taken = dict(transcript_path="queue.jsonl"), (("enqueue", 12.2), ("remove", 13.1))
    end, stop = dict(no, **known), dict(esc, **known)
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (15, asks), (16, end, queue(*taken)), (20, prompt), (21, calls), (22, asks), (23, no)
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (16, stop, queue(*taken)), (20, prompt), (21, calls), (22, esc)
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, stop, queue(*taken)), (20, prompt), (21, asks), (22, no)
    # Two prompts: both are taken, one waits, or the second has not entered the queue yet.
    for more in ([("remove", 13.1), ("enqueue", 12.6)], [("enqueue", 14.6)], []):
        two = sorted([*taken, *more], key=lambda one: one[1])
        yield (10, prompt), (11, calls), (12, prompt), (12.5, prompt), (13, done), (14, calls), (15, asks), (16, end, queue(*two)), (17, calls), (18, named("Stop"))
        yield (10, prompt), (11, calls), (12, prompt), (12.5, prompt), (13, done), (14, calls), (16, stop, queue(*two)), (17, calls), (18, named("Stop"))
    # The second one that entered was a command of the owner's own, taken back. The second prompt has not entered yet.
    other = queue(*taken, ("enqueue", 14.2), ("popAll", 14.6))
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (15, prompt), (16, stop, other), (17, calls), (18, named("Stop"))
    # Doubt: it ends in half a line, an operation is unknown, or the line of the prompt is not there yet.
    for text in (queue(*taken, '{"type":"queue-op'), queue(*taken, ("moved", 15)), queue()):
        yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (16, stop, text), (17, calls), (18, named("Stop"))
    # The owner took the prompt back.
    yield (10, prompt), (11, calls), (12, prompt), (13, done), (14, calls), (15, asks), (16, end, queue(("enqueue", 12.2), ("popAll", 12.8))), (20, prompt)
    # It began a turn: this one, whose newest tool came after it, or the next one, which the Interrupt has let begin. When the turn
    # has had no tool since, or only a subagent's, nothing tells the two apart.
    own = dict(calls, agent_id=AGENT)
    for events, at in (([(12, prompt), (14, calls)], 12.3), ([(12, prompt), (14, calls)], 15.9), ([(12, prompt)], 12.3), ([(12, prompt), (15.95, own)], 15.9)):
        yield (10, prompt), (11, calls), *events, (16, stop, queue(("enqueue", 12.2), ("dequeue", at))), (17, prompt), (18, named("Stop"))
    # Known to be wrong: !ls came and was taken back while the hooks of both prompts ran, and only one of the two has entered since.
    # Nothing tells the line of such a command from a prompt's, also when there is only one prompt. Ready lasts until the next tool.
    for events, lines in (([(12, prompt), (12.5, prompt)], [("enqueue", 12.6), ("popAll", 12.7), ("enqueue", 14.2), ("remove", 14.4)]),
                          ([(12, prompt)], [("enqueue", 12.6), ("popAll", 12.7)])):
        yield (10, prompt), (11, calls), *events, (13, done), (14.5, calls), (16, stop, queue(*lines)), (17, calls), (18, named("Stop"))
    # The first of two began the turn that goes on, and the owner took the second back.
    back = queue(("enqueue", 12.2), ("enqueue", 12.6), ("dequeue", 15.9), ("popAll", 15.95))
    yield (10, prompt), (11, calls), (12, prompt), (12.5, prompt), (13, done), (14, calls), (16, stop, back), (17, calls), (18, named("Stop"))
    # The queued prompt went on after a first refusal, whose hook ends after the second one's.
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (15, calls), (16, asks), (17, end, queue(("enqueue", 11.2), ("dequeue", 14.0))), (14.1, no), (20, prompt), (21, asks), (22, no)
    # The end of a background task comes as a prompt when Claude takes it, so it does not wait.
    told = dict(prompt, prompt="<task-notification>")
    yield (10, prompt), (11, calls), (12, told), (13, calls), (14, asks), (15, no), (20, prompt)
    yield (10, prompt), (11, calls), (12, prompt), (13, told), (14, calls), (15, asks), (16, end, queue(*taken)), (20, prompt)
    # Claude does not wait for the refusal's hook, which comes after the end of the queued prompt.
    yield (10, prompt), (11, prompt), (12, calls), (13, asks), (15, named("Stop")), (14, no), (20, prompt), (21, asks), (22, no)
    # Claude compacts its context in a turn, at its start and while a prompt waits, and by /compact after one.
    yield (10, prompt), (11, compacted), (12, calls), (13, done), (14, compacted), (15, prompt), (16, compacted), (17, named("Stop")), (18, compacted)
    yield (10, prompt), (11, calls), (12, notice), (13, compacted), (14, no), (15, compacted), (16, named("SessionStart", source="resume"))


def lines_of_turns():
    lines = []
    with tempfile.TemporaryDirectory(prefix="core-cases-") as home:
        bench = Bench(home)
        for events in turns():
            rows, steps = dict(activity=[SESSION, State.READY, "Claude is ready for a prompt.", None], reason=None, tool=None), []
            for at, event, *text in events:
                if text:
                    (bench.home / "queue.jsonl").write_text(text[0])  # Goes with the temporary home, like all else.
                line = bench.run(dict(provider="claude", event=event, at=at), rows)
                rows = None
                if line["after"].get("agent", True) is None:
                    del line["after"]["agent"]
                steps.append(dict(at=at, event=line["event"], after=line["after"]))
            lines.append(dump(steps) + "\n")
    return "".join(lines)


def failing(*_):
    raise RuntimeError


def claude_cases():
    long_input = dict(description=LONG)
    # The first of each name meets every decision; the others are the texts that may be missing, empty or long.
    events = [
        dict(hook_event_name="SessionStart"), dict(hook_event_name="SessionStart", transcript_path="now.jsonl"),
        *(dict(hook_event_name="SessionStart", source=source, transcript_path="now.jsonl") for source in ("compact", "resume")),
        dict(hook_event_name="UserPromptSubmit"),
        dict(hook_event_name="PermissionRequest", tool_name="Write"), dict(hook_event_name="PermissionRequest"),
        dict(hook_event_name="PermissionRequest", tool_name="AskUserQuestion"),
        dict(hook_event_name="PermissionRequest", tool_name="T" * 2100),
        dict(hook_event_name="PermissionDenied", tool_name="Bash", tool_input=dict(command="make")),
        dict(hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input=dict(questions=[])),
        dict(hook_event_name="PreToolUse", tool_name="Read", tool_input=dict(file_path="/x/ Ünï  notes.md/.")),
        dict(hook_event_name="PreToolUse", tool_name="Read", tool_input=dict(file_path="/x/a.md"), prompt_id="p1"),
        dict(hook_event_name="PreToolUse", tool_name="ExitPlanMode", tool_input=dict(plan="Do it.")),
        dict(hook_event_name="Notification", notification_type="permission_prompt", message="Claude needs your permission."),
        dict(hook_event_name="Notification", notification_type="elicitation_dialog", message=""),
        dict(hook_event_name="Notification", message=LONG), dict(hook_event_name="Notification"),
        dict(hook_event_name="PostToolUse", tool_name="Write", tool_input=dict(file_path="/x"), transcript_path="now.jsonl"),
        dict(hook_event_name="PostToolUseFailure", tool_name="Write"),
        dict(hook_event_name="Stop", last_assistant_message="All done.", transcript_path="now.jsonl"),
        dict(hook_event_name="Stop", last_assistant_message=""), dict(hook_event_name="Stop"),
        dict(hook_event_name="Stop", last_assistant_message=LONG),
        dict(hook_event_name="StopFailure", error_details="Overloaded."),
        dict(hook_event_name="StopFailure", error_details=""), dict(hook_event_name="StopFailure"),
        dict(hook_event_name="StopFailure", error_details=LONG),
        dict(hook_event_name="SubagentStart", agent_type="Explore"), dict(hook_event_name="SubagentStart"),
        dict(hook_event_name="SubagentStop", agent_type="Explore", agent_transcript_path="now-a1.jsonl",
             last_assistant_message="Found it all."),
        dict(hook_event_name="SubagentStop", agent_type="", agent_transcript_path="", last_assistant_message=""),
        dict(hook_event_name="SubagentStop", last_assistant_message=LONG),
        dict(hook_event_name="Interrupt", reason="permission_denied", transcript_path="now.jsonl"),
        dict(hook_event_name="Interrupt", reason="stop"), dict(hook_event_name="Interrupt"),
        dict(hook_event_name="PreCompact"),  # Not one of ours: the hook fails.
    ]
    decisions = [None, ({"decision": "block", "reason": "Go on."}, State.WORKING, "Sent back to work."),
                 (None, State.NEEDS_YOU, "Which of the two?"), (None, State.REVIEW, "Ready to read."),
                 (None, State.WORKING, None), ({"hookSpecificOutput": {"additionalContext": "A note."}}, None, None)]
    handoffs = [None, (State.REVIEW, "Implementation ready for review."), (State.NEEDS_YOU, "The change could not be read.")]
    seen = set()
    for event in events:
        name = event["hook_event_name"]
        for agent, decision in itertools.product((False, True), decisions if name not in seen else decisions[:1]):
            agents_only = name in ("SubagentStart", "SubagentStop", "PreCompact")
            unknown = agents_only and not agent and not (decision and decision[1])
            finished = name == "Stop" and not agent and (not decision or decision[1] in (None, State.REVIEW))
            if finished and name not in seen:
                yield dict(provider="claude", decision=decision or (None, None, None), starts=MAIN, capture="failed",
                           fails="RuntimeError", event=dict(event, session_id=SESSION))
            for handoff in handoffs if finished and name not in seen else handoffs[:1]:
                yield dict(provider="claude", decision=decision or (None, None, None), handoff=handoff,
                           starts=SUBAGENT if agent else MAIN, fails="KeyError" if unknown else None,
                           event=dict(dict(event, session_id=SESSION), **(dict(agent_id=AGENT) if agent else {})))
        seen.add(name)
    # Late: the owner's next prompt, or the Interrupt that ended the turn, is newer than the event. Or a prompt was queued.
    for over, name, more in (("claude_prompted:", "Interrupt", dict(reason="permission_denied")),
                             ("claude_prompted:", "Interrupt", dict(reason="stop")), ("claude_queued:", "Interrupt", dict(reason="stop")),
                             ("claude_queued:", "Interrupt", dict(reason="permission_denied")),
                             ("claude_refused:", "Notification", dict(notification_type="permission_prompt", message="Allow?")),
                             ("claude_refused:", "PermissionRequest", dict(tool_name="Write")),
                             ("claude_refused:", "PreToolUse", dict(tool_name="Read", tool_input={}))):
        yield dict(provider="claude", starts=MAIN, terminal=dict(over=over), event=dict(more, hook_event_name=name, session_id=SESSION))
    # Every tool line, and the owner's gates. The first of the starts are enough: the tool line hangs on the session only.
    few = [*MAIN[:8], *MAIN[-8:]]
    path, call = dict(file_path="/x/a.md"), dict(hook_event_name="PreToolUse", session_id=SESSION)
    for tool, data in (("Read", path), ("Read", {}), ("Read", None), ("Read", "text"), ("Read", dict(path="/x/dir/")),
                       ("Read", dict(file_path="/")), ("Read", dict(file_path="", path="..")), ("Edit", path), ("Edit", {}),
                       ("Write", path), ("Write", {}), ("Grep", {}), ("Glob", {}), ("WebSearch", {}), ("WebFetch", {}),
                       ("Agent", dict(description="Look  around\n")), ("Agent", {}), ("Bash", dict(description=" List\x1cfiles ")),
                       ("Bash", {}), ("Bash", dict(description="")), ("Bash", long_input), ("Agent", long_input),
                       ("mcp__x__y", {}), ("", {})):
        for agent in ({}, dict(agent_id=AGENT)):
            yield dict(provider="claude", starts=few, event=dict(call, tool_name=tool, tool_input=data, **agent))
    linear_key = dict(tool_name="Bash", tool_input=dict(command="security find-generic-password -s local.meridian.linear"))
    for agent, starts in (({}, MAIN), (dict(agent_id=AGENT), SUBAGENT)):
        for name in ("PreToolUse", "PermissionRequest", "PermissionDenied"):
            yield dict(provider="claude", starts=starts, event=dict(call, **dict(linear_key, hook_event_name=name), **agent))
        yield dict(provider="claude", starts=starts, gate="failed", event=dict(call, tool_name="Read", tool_input=path, **agent))
        for tool in ("Read", "Write", "AskUserQuestion"):  # A read-only question: refused before anything is read.
            yield dict(provider="claude", starts=starts if tool != "Write" else starts[:1], mode="question",
                       event=dict(call, tool_name=tool, tool_input=path, **agent))
    # The Manager itself, answering in place of the model. It writes "Meridian is reviewing…" on the way.
    ask, both = dict(verdict="ask", ask=dict(summary="Which?", options=["A", "B"], recommendation="A")), dict(permission_mode="auto")
    question = dict(tool_name="AskUserQuestion", tool_input=dict(questions=[dict(question="Which?")]))
    for event, reply in (
            *((dict(hook_event_name="PermissionRequest", tool_name="Write", **both), reply) for reply in
              (None, ask, dict(verdict="allow", summary="Fine."), dict(verdict="deny", summary="No.", message="Do not."))),
            *((dict(hook_event_name="PermissionDenied", tool_name="Write", **both), reply) for reply in
              (None, ask, dict(verdict="approve", summary="Fine."), dict(verdict="uphold", summary="No."))),
            *((dict(call, **question), reply) for reply in (None, ask, dict(verdict="answer", summary="A.", answers={"Which?": "A"}))),
            *((dict(call, tool_name="ExitPlanMode", tool_input=dict(plan="Do it.")), reply) for reply in
              (None, dict(verdict="approve", summary="Good."), dict(verdict="revise", summary="Not yet.", message="Shorter."))),
            *((dict(hook_event_name="Stop", last_assistant_message="All done."), reply) for reply in
              (None, ask, dict(verdict="stop", summary="Done."), dict(verdict="continue", summary="Go on.", message="Test it.")))):
        for agent, starts in (({}, MAIN), (dict(agent_id=AGENT), SUBAGENT)):
            yield dict(provider="claude", starts=starts, consult=reply, event=dict(event, session_id=SESSION, **agent))


def agy_cases():
    run = dict(toolCall=dict(name="run_command", args=dict(toolSummary="Run  the tests")))
    held = dict(toolCall=dict(name="run_command", args=dict(CommandLine="security -s local.meridian.linear")))
    events = [dict(hookEventName="SessionStart"), dict(hookEventName="SessionStart", transcriptPath="now.jsonl"),
              dict(run, hookEventName="PreToolUse"), dict(held, hookEventName="PreToolUse"),
              *(dict(hookEventName="PreToolUse", toolCall=call) for call in
                (None, dict(name="view_file"), dict(name="grep_search", args=[]), dict(name="other", args=dict(toolSummary="")),
                 dict(name="other", args=dict(toolSummary=LONG)))),
              dict(run, hookEventName="PostToolUse"), dict(hookEventName="PreInvocation", invocationNum=0),
              dict(hookEventName="PreInvocation", invocationNum=2), dict(hookEventName="PreInvocation"),
              dict(hookEventName="Stop", transcriptPath="reply.jsonl", fullyIdle=True),
              dict(hookEventName="Stop", transcriptPath="long.jsonl"), dict(hookEventName="Stop"),
              dict(hookEventName="Stop", terminationReason="USER_CANCELED"),
              dict(hookEventName="Stop", terminationReason="ERROR", error=" Overloaded.\n"),
              dict(hookEventName="Stop", terminationReason="ERROR", error=""),
              dict(hookEventName="Stop", terminationReason="ERROR", error=LONG),
              *(dict(hookEventName="Stop", terminationReason=reason) for reason in
                ("MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED", "OTHER")),
              dict(hookEventName="Other")]
    for event in events:
        for trusted in (True, False):
            yield dict(provider="agy", starts=MAIN, event=dict(event, conversationId=SESSION), terminal=dict(trusted=trusted))
    stop = dict(hookEventName="Stop", conversationId=SESSION, transcriptPath="reply.jsonl")
    later = "UPDATE agy_terminals SET turns=turns+1"
    for trusted in (True, False):
        terminal = dict(trusted=trusted)
        yield dict(provider="agy", starts=MAIN, event=stop, terminal=terminal, handoff=(State.NEEDS_YOU, "The change could not be read."))
        yield dict(provider="agy", starts=MAIN, event=stop, terminal=terminal, rules="Check it.")
        yield dict(provider="agy", starts=MAIN, event=stop, terminal=terminal, meanwhile=later)
        yield dict(provider="agy", starts=MAIN, event=stop, terminal=terminal, capture="failed", fails="RuntimeError")
        yield dict(provider="agy", starts=MAIN, terminal=terminal, gate="failed",
                   event=dict(run, hookEventName="PreToolUse", conversationId=SESSION))
    # Not this terminal's agy, or a subagent's own conversation.
    first = {event["hookEventName"]: event for event in reversed(events)}
    for event in (stop, dict(held, hookEventName="PreToolUse", conversationId=SESSION),
                  dict(hookEventName="PreInvocation", invocationNum=2, conversationId=SESSION),
                  *(dict(event, conversationId=SESSION) for name, event in first.items() if name != "Stop")):
        for terminal in (dict(launch="another"), dict(pid=1)):
            yield dict(provider="agy", starts=MAIN, event=event, terminal=terminal)
        yield dict(provider="agy", starts=MAIN, event=dict(event, rootConversationId="root"))
        yield dict(provider="agy", starts=MAIN, event=dict(event, rootConversationId=SESSION))


def opencode_cases():
    another = "UPDATE manager_settings SET value='another'"
    for state in (State.WORKING, State.NEEDS_YOU, State.READY, State.REVIEW):
        for detail in ("All done.", "", LONG):
            for failed in (None, False, True):
                event = dict(dict(state=state, detail=detail), **({} if failed is None else dict(failed=failed)))
                yield dict(provider="opencode", starts=MAIN, event=event)
        event = dict(state=state, detail="All done.")
        for terminal in (dict(launch="another"), dict(closed=True)):
            yield dict(provider="opencode", starts=MAIN, event=event, terminal=terminal)
    yield dict(provider="opencode", starts=MAIN, event=event, handoff=(State.NEEDS_YOU, "The change could not be read."))
    yield dict(provider="opencode", starts=MAIN, event=event, meanwhile=another)
    yield dict(provider="opencode", starts=MAIN, event=event, capture="failed", fails="RuntimeError")
    for failed in (1, 0, 0.0, "no", "", [0], [], {"a": 0}, {}):  # The plugin sends true; Python takes what counts as true.
        yield dict(provider="opencode", starts=MAIN, event=dict(state=State.NEEDS_YOU, detail="No quota.", failed=failed))
    yield dict(provider="opencode", starts=MAIN, event=dict(state=State.OFFLINE, detail="Gone."), fails="ValueError")


def ranges(numbers):
    """[0, 1, 2, 5] as "0-2,5"."""
    parts = []
    for number in sorted(numbers):
        if parts and parts[-1][1] == number - 1:
            parts[-1][1] = number
        else:
            parts.append([number, number])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in parts)


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def work(share):
    """One process's share of the cases: [(case number, start number, line without rows, before, after)]."""
    found = []
    with tempfile.TemporaryDirectory(prefix="core-cases-") as home:
        bench = Bench(home)
        for number, case in enumerate(itertools.chain(claude_cases(), agy_cases(), opencode_cases())):
            if number % JOBS != share:
                continue
            for start in case["starts"]:
                line = bench.run(case, STARTS[start])
                before, after = line.pop("before", None), line.pop("after", None)
                for rows in (before, after):
                    if rows and rows.get("agent", True) is None:
                        del rows["agent"]  # No row, as in every line that is not a subagent's.
                if before is not None and before != STARTS[start]:
                    raise SystemExit(f"Start {start} did not reach the line: {before}")
                found.append((number, start, dump(line), before is not None, dump(after)))
    return found


def generate():
    # The turns in a process of their own: a second Bench would take the first one's replacements for the bridge's functions.
    with concurrent.futures.ProcessPoolExecutor(JOBS) as pool, concurrent.futures.ProcessPoolExecutor(1) as apart:
        ordered = apart.submit(lines_of_turns)
        runs = sorted(itertools.chain(*pool.map(work, range(JOBS))))
    results, order = {}, collections.OrderedDict()
    hidden = collections.OrderedDict()
    for number, start, line, compared, after in runs:
        # Two runs that look the same in the log must end the same, or the reducer cannot know what to do.
        earlier = results.setdefault((line, start), (after, number))
        if earlier[0] != after:
            hidden.setdefault((earlier[1], number), []).append((start, line, earlier[0], after))
        order.setdefault(line, {}).setdefault(after if compared else None, set()).add(start)
    if hidden:
        for (first, second), differences in hidden.items():
            start, line, one, other = differences[0]
            print(f"Cases {first} and {second} differ from {len(differences)} starts, such as {start}:\n  {line[:400]}\n"
                  f"  {one[:300]}\n  {other[:300]}", file=sys.stderr)
        raise SystemExit("The event log lacks something that decides the result.")
    lines = [dump(dict(start=number, rows=rows)) for number, rows in enumerate(STARTS)]
    for line, outcomes in order.items():
        found = {}
        for after, numbers in outcomes.items():
            for number in numbers if after is not None else ():  # None: refused by a gate, no rows were read.
                rows, start = json.loads(after), STARTS[number]
                changed = {name: rows.get(name) for name in ("activity", "reason", "tool", "agent")
                           if rows.get(name) != start.get(name)}
                found.setdefault(dump(changed), set()).add(number)
        outcomes = [dict(starts=ranges(numbers), changed=json.loads(changed))
                    for changed, numbers in sorted(found.items(), key=lambda item: min(item[1]))]
        lines.append(dump(dict(line=json.loads(line), outcomes=outcomes)))
    return "".join(line + "\n" for line in lines), len(runs), ordered.result()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("file", nargs="?", type=Path, default=CASES)
    options = parser.parse_args()
    text, count, ordered = generate()
    files = [(options.file, text)] + ([(TURNS, ordered)] if options.file == CASES else [])
    if options.check:
        for file, today in files:
            if file.read_text(encoding="utf-8") == today:
                continue
            sys.exit(f"{file.name} is not what the bridge does today. Run scripts/probes/core_cases.py, look at the "
                     "difference, and change the core with it.")
    else:
        for file, today in files:
            file.write_text(today, encoding="utf-8")
    print(f"{count} runs of the bridge, {len(text.splitlines()) - len(STARTS)} events, {len(STARTS)} starting rows, {len(text) // 1024} KB; "
          f"{len(ordered.splitlines())} turns")


if __name__ == "__main__":
    main()
