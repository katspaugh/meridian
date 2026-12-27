"""What each agent hook told Meridian and what became of it, for the core's shadow comparison.

The Rust core that will own agent activity is checked against real events before it takes over: each line holds the
event, the terminal's rows before and after it, and the decision Python took, so the core's reducer can be run on the
same input and its answer compared. The lines hold agents' replies, as the activity database does, but no commands, file
contents, tool results or prompts. They stay in Meridian's own folder, readable by the owner only, and are deleted
after KEEP_DAYS.

A write to those rows that is not a hook, such as opening a terminal, is recorded by `change`: a line with provider
"meridian", the writer as `source`, an empty event and the same rows.

While the core owns the tables it writes the log, with the same lines (core/crates/core/src/log.rs): `Entry` then gives
it the event, unless `meridian hook` has, and what Python made of it. Exactly one of the two writes a line, whoever owns
the tables when the hook begins and ends.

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
          "notification_type", "error_details", "last_assistant_message", "transcript_path", "agent_transcript_path",
          "reason",  # Only an Interrupt's: another event's can quote a command.
          "source",  # Only a SessionStart's, and only one of SOURCES.
          "prompt_id",  # Claude's own random id of the prompt whose turn the event is of.
          "queue", "notice")  # Meridian's own (`streams.about_queue`): numbers and times, and no text.
SOURCES = ("startup", "resume", "clear", "compact")
AGY = ("hookEventName", "conversationId", "rootConversationId", "invocationNum", "transcriptPath", "toolCall",
       "terminationReason", "error", "fullyIdle")


OPENCODE = ("state", "detail", "failed")
_current = None  # The entry of the event this process is handling, for the code that decides deep inside it.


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
    for name, owner in (("reason", "Interrupt"), ("source", "SessionStart")):
        if event.get("hook_event_name") != owner:
            kept.pop(name, None)
    if kept.get("source") not in SOURCES:
        kept.pop("source", None)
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
    def __init__(self, bridge, provider, key, session, event, fields, held=None):
        """held: the decision of the owner's gates, which came before the event."""
        self.bridge, self.key, self.session = bridge, key, session
        self.on = bool(key) and os.environ.get("MERIDIAN_EVENT_LOG") != "0"  # No key: an agent Meridian did not start.
        self.agent, self.core, self.name = None, False, None
        if self.on:
            try:
                self.name, began = _writes().log_start(key)
                self.agent, self.whole = event.get("agent_id"), told(event, fields)
                self.line = dict(version=VERSION, time=began, provider=provider, terminal=key, session=session,
                                 event=shorten(self.whole))
                if held is not None:
                    self.line["decision"] = dict(state=held.state, detail=held.detail, output=shorten(held.output, OUTPUT_LIMIT))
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
            if not self.given(refused=True):
                write(self.bridge.ROOT, self.line)

    def given(self, **how):
        try:
            return _writes().log_began(self.bridge.ROOT, self.name, self.line, self.whole, **how)
        except Exception:
            return False  # Such as a database that is not there yet.

    def __enter__(self):
        global _current
        self.outer, _current = _current, self
        self.core = self.on and self.given()
        if not self.core:
            self.read("before")
        return self

    def __exit__(self, kind, error, traceback):
        global _current
        _current = self.outer
        if self.on:
            if kind is not None:
                self.line["failed"] = kind.__name__
            self.line["seconds"] = round(time.time() - self.line["time"], 3)
            try:
                if _writes().log_ended(self.bridge.ROOT, self.name, self.line):
                    return False
            except Exception:
                if self.core:
                    return False  # The core still writes the event.
        self.read("after")
        if self.on:
            try:
                with self.bridge.database() as db:
                    kept = _finished(db, self.name, self.line)
                if not kept and "before" in self.line:
                    write(self.bridge.ROOT, self.line)
            except Exception:
                pass
        return False


def _finished(db, name, line):
    """Whether the core had the event before it gave the tables back, and so has its line in its store. It is made whole
    there, and the next core that starts writes it to the file, also one that finds that the tables are Python's: the app
    starts one every minute. Written here it could be there twice, or not at all, when this process is killed."""
    try:
        if not db.execute("SELECT 1 FROM core_log WHERE id=?", (name,)).fetchone():
            return False
    except sqlite3.OperationalError as error:
        if "no such table: core_log" not in str(error):
            raise
        return False
    with db:
        db.execute("BEGIN IMMEDIATE")
        known = db.execute("SELECT line FROM core_log WHERE id=? AND done IS NULL AND line IS NOT NULL", (name,)).fetchone()
        if known:  # Else a core took this process for lost, and has written the line.
            known = json.loads(known[0])
            db.execute("UPDATE core_log SET done=?,line=? WHERE id=?",
                       (time.time(), _text({**known, **line, "before": {**line, **known}["before"]}), name))
    return True


def _text(line):
    return json.dumps(line, ensure_ascii=True, separators=(",", ":"))


def _writes():
    import activity_writes  # It imports this module.
    return activity_writes


@contextlib.contextmanager
def change(bridge, source, *keys, db=None, apart=False):
    """A transaction of the writer `source` that may change these terminals' rows without a hook. Yields its
    connection, a new one or `db`, and commits it as `with db` does. Then a line is written for each terminal whose
    rows differ, unless an Entry around this code is about that terminal: that one's rows hold the change too. With
    `apart` it is written for that terminal as well, because other events find the rows before the Entry ends.

    Both sides are read inside the transaction, which has the write lock from its start, so another process's write is
    never in this one's line. Keep slow work out of it. Do not start one inside another: only one has the lock."""
    global _current
    db = bridge.database() if db is None else db
    outer, entry, started, before, after = _current, _current, time.time(), {}, {}
    if bridge is None or os.environ.get("MERIDIAN_EVENT_LOG") == "0":
        keys = ()
    while entry is not None and not apart:
        keys, entry = [key for key in keys if key != entry.key or not entry.on], entry.outer
    if keys:
        _current = None  # What is decided or noted here is not about the event around it.
    try:
        with db:
            try:
                if keys and not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                started = time.time()
                before = {key: rows(db, key) for key in keys}
            except Exception:
                before = {}  # Without both sides there is nothing to compare.
            yield db
            try:
                after = {key: rows(db, key) for key in before}
            except Exception:
                after = {}
    finally:
        _current = outer
    # Only after the commit, and without the lock. An error in the block or the commit has left already.
    try:
        seconds = round(time.time() - started, 3)
        for key in after:
            if after[key] != before[key]:
                activity = after[key]["activity"] or before[key]["activity"] or [None]
                write(bridge.ROOT, dict(version=VERSION, time=started, provider="meridian", terminal=key,
                                        session=activity[0], source=source, event={}, before=before[key],
                                        after=after[key], seconds=seconds))
    except Exception:
        pass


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
        data = (_text(line) + "\n").encode()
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
