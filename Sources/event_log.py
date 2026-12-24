"""What each agent hook told Meridian and what became of it, for the core's shadow comparison.

The Rust core that will own agent activity is checked against real events before it takes over: each line holds the
event, the terminal's rows before and after it, and the decision Python took, so the core's reducer can be run on the
same input and its answer compared. The lines hold agents' replies, as the activity database does, but no commands, file
contents, tool results or prompts. They stay in Meridian's own folder, readable by the owner only, and are deleted
after KEEP_DAYS.

A write to those rows that is not a hook, such as opening a terminal, is recorded by `change`: a line with provider
"meridian", the writer as `source`, an empty event and the same rows.

Nothing here may fail or delay a hook or a writer: every error is swallowed, and a day's file stops growing at DAY_LIMIT.
MERIDIAN_EVENT_LOG=0 turns it off.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

VERSION = 2  # 2 adds `noted`: without it an Antigravity or OpenCode line does not say why nothing changed.
KEEP_DAYS = 14
DAY_LIMIT = 50_000_000
TEXT_LIMIT = 4000
OUTPUT_LIMIT = 100  # For an answer to the agent, which can hold rules or reports. Its state and detail are kept apart.
# What the reducer and the gates read. A tool's response is left out: only links and pipelines use it.
CLAUDE = ("hook_event_name", "session_id", "agent_id", "agent_type", "tool_name", "tool_input", "message",
          "notification_type", "error_details", "last_assistant_message", "transcript_path", "agent_transcript_path")
AGY = ("hookEventName", "conversationId", "rootConversationId", "invocationNum", "transcriptPath", "toolCall",
       "terminationReason", "error", "fullyIdle")


OPENCODE = ("state", "detail", "failed")
_current = None  # The entry of the event this process is handling, for the code that decides deep inside it.
_recording = set()  # The terminals whose rows an Entry or a change around this code compares already.


def folder(root):
    return Path(root) / "events"


def shorten(value, limit=TEXT_LIMIT):
    """The value with every long text cut to the limit and marked as cut, so a comparison can leave it out."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…[cut]"
    if isinstance(value, dict):
        return {str(key): shorten(item, limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [shorten(item, limit) for item in value]
    return value


def told(event, fields):
    """The event's fields, with only the parts of a tool call that its "now" line is made of (`tool_phrase`). Commands
    and file contents can hold passwords and keys, and no state depends on them."""
    kept = {name: event[name] for name in fields if name in event}
    if "tool_input" in kept:
        data = kept["tool_input"] if isinstance(kept["tool_input"], dict) else {}
        kept["tool_input"] = {name: Path(str(data[name])).name if name != "description" else data[name]
                              for name in ("file_path", "path", "description") if data.get(name)}
    if "toolCall" in kept:
        call = kept["toolCall"] if isinstance(kept["toolCall"], dict) else {}
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        kept["toolCall"] = dict(name=call.get("name"), args={k: args[k] for k in ("toolSummary",) if k in args})
    return kept


def rows(db, key, session=None, agent=None):
    """The rows an event may change: the terminal's activity, reason and running tool, and one subagent's."""
    def one(query, *values):
        row = db.execute(query, values).fetchone()
        return shorten(list(row)) if row else None
    found = dict(activity=one("SELECT session,state,detail,transcript FROM activity WHERE id=?", key),
                 reason=one("SELECT detail,reason FROM activity_reasons WHERE id=?", key),
                 tool=one("SELECT session,phrase FROM manager_tools WHERE terminal=?", key))
    if agent:
        found["agent"] = one("SELECT role,state,path,result FROM agents WHERE stream=? AND session=? AND agent=?",
                             key, session, agent)
    return found


class Entry:
    """One event being handled. Use as a context manager around its handling; `decided` notes a decision on the way."""
    def __init__(self, bridge, provider, key, session, event, fields):
        self.bridge, self.key, self.session = bridge, key, session
        self.on = bool(key) and os.environ.get("MERIDIAN_EVENT_LOG") != "0"  # No key: an agent Meridian did not start.
        self.agent = None
        if self.on:
            try:
                self.agent = event.get("agent_id")
                self.line = dict(version=VERSION, time=time.time(), provider=provider, terminal=key, session=session,
                                 event=shorten(told(event, fields)))
            except Exception:
                self.on = False

    def read(self, name):
        if not self.on:
            return
        try:
            with self.bridge.database() as db:
                self.line[name] = rows(db, self.key, self.session, self.agent)
        except Exception:
            self.on = False  # Without both sides there is nothing to compare.

    def gate(self, output):
        """An owner's gate refused the call and nothing else happens to the event: no rows are read or written."""
        if self.on:
            self.line["decision"] = dict(state=None, detail=None, output=shorten(output, OUTPUT_LIMIT))
            write(self.bridge.ROOT, self.line)

    def __enter__(self):
        global _current
        self.outer, _current = _current, self
        self.read("before")
        self.recording = {self.key} - _recording if self.on else set()
        _recording.update(self.recording)
        return self

    def __exit__(self, kind, error, traceback):
        global _current
        _current = self.outer
        _recording.difference_update(self.recording)
        self.read("after")
        if self.on:
            if kind is not None:
                self.line["failed"] = kind.__name__
            self.line["seconds"] = round(time.time() - self.line["time"], 3)
            write(self.bridge.ROOT, self.line)
        return False


@contextlib.contextmanager
def change(bridge, source, *keys, db=None):
    """A transaction of the writer `source` that may change these terminals' rows without a hook. Yields its
    connection, a new one or `db`, commits it as `with db` does, and then writes a line for each terminal whose rows
    differ. Only a write through that connection counts. Keep slow work and the start of any process out of it: what
    others write meanwhile would look like its own.

    Inside an Entry or a change of the same terminal nothing is written, because that one's rows hold this change too.
    The rows are read before the transaction's first write and after its commit, so no lock is held for them."""
    global _current
    db = bridge.database() if db is None else db
    outer, started, before, written = _current, time.time(), {}, None
    try:
        if bridge is not None and os.environ.get("MERIDIAN_EVENT_LOG") != "0":
            # What the connection wrote and has not committed is not in the database yet, so another one reads.
            pending = db.in_transaction
            before = committed(bridge, [key for key in keys if key not in _recording], None if pending else db)
            written = None if pending else db.total_changes
    except Exception:
        before = {}  # Without both sides there is nothing to compare.
    _recording.update(before)
    if before:
        _current = None  # What is decided or noted here is not about the event around it.
    try:
        with db:
            yield db
    finally:
        _current = outer
        _recording.difference_update(before)
        try:
            if before and db.total_changes != written:
                for key, rows_after in committed(bridge, before, db).items():
                    if rows_after != before[key]:
                        activity = rows_after["activity"] or before[key]["activity"] or [None]
                        write(bridge.ROOT, dict(version=VERSION, time=started, provider="meridian", terminal=key,
                                                session=activity[0], source=source, event={}, before=before[key],
                                                after=rows_after, seconds=round(time.time() - started, 3)))
        except Exception:
            pass


def committed(bridge, keys, db=None):
    """Each terminal's rows, read through db or, without it, a connection of its own that hardly waits for others."""
    if db is not None:
        return {key: rows(db, key) for key in keys}
    path = (Path(bridge.ROOT) / "activity.sqlite").absolute()
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.1)) as own:
        return {key: rows(own, key) for key in keys}


def decided(state, detail, output=None, by="decision"):
    """Note what was decided outside the reducer: `decision` by a gate, the Manager, a rule or a sub-workstream's
    update, and `handoff` by the capture of a finished turn."""
    if _current is not None and _current.on:
        try:
            _current.line[by] = dict(state=state, detail=None if detail is None else shorten(str(detail)),
                                     output=shorten(output, OUTPUT_LIMIT))
        except Exception:
            _current.on = False


def noted(**facts):
    """Note what decides the rows and shows in neither the event nor the rows:
    skipped="event" when the event is not the terminal's agent's, and changes nothing;
    skipped="turn" when the terminal went on to another turn or process before the event's state was written;
    untrusted=True while Antigravity's trust question hides every state."""
    if _current is not None and _current.on:
        _current.line.update(facts)


def write(root, line):
    try:
        directory = folder(root)
        now = datetime.now(timezone.utc)
        path = directory / f"{now.date()}.jsonl"
        if not path.exists():
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            expire(directory, now)
        data = (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            # One write to a file opened for appending: lines of processes that end together never mix.
            if os.fstat(descriptor).st_size + len(data) <= DAY_LIMIT:
                os.write(descriptor, data)
        finally:
            os.close(descriptor)
    except Exception:
        pass


def expire(directory, now):
    oldest = str((now - timedelta(days=KEEP_DAYS)).date())
    for path in directory.glob("????-??-??.jsonl"):
        if path.stem < oldest:
            path.unlink(missing_ok=True)
