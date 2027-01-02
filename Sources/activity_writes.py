"""Every write to the ten tables that say what the agent terminals are doing, one function for each command:

    activity, activity_reasons, agent_errors, manager_tools, agents, agent_sessions, codex_children, agy_terminals,
    workstream_terminals, closed_terminals

No other module writes them, which Tests/test_recorded_changes.py checks. They may be read anywhere.

One process owns the tables, and a row of the database says who: the core, `meridian serve`, or Python where no core has
taken them over. `writing` reads it in the transaction of each write. While the core owns them a command writes nothing
and is sent to the core, which has the same commands (core/crates/core/src/command.rs) and gives the same answer.

A command is a transaction of its own, because another process cannot share the caller's: what the caller has written on
the connection is committed first, and a command never writes another table, but for the times of a terminal's state and
turn, which it notes for the core (`_note_states`, `_began`). Where a step also writes other tables, its caller says which
of the two goes first, and why that is right when the process is killed in between.

When the core does not answer, nothing is written past it:
- An agent's hook waits for one second in all, whatever number of commands it has (`handling`), and any other caller ten
  seconds for each command, as for SQLite's lock.
- The command is then left in the spool under its id. The core applies it before anything newer, and only once if it had
  it after all. The caller goes on with the answer that the rows give, so that no agent is ended or kept.
- A command that adds or opens a terminal fails instead, because the caller would start a program that nobody follows.
  The core then refuses it if it comes to it later. A look that every refresh repeats is left to the next one.

The commands with a `bridge` are not part of an agent's event and leave a line of their own in the event log. While the
core owns the tables it writes the whole log, these lines and the events' (core/crates/core/src/log.rs), and Python only
tells it what it decided (`log_began`, `log_ended`).
"""
import contextlib
import functools
import inspect
import json
import os
from pathlib import Path
import sqlite3
import time

import activity_schema
import claude_queue
import core_client
import event_log
from generated_states import Reason, State
import workstream_log as trace

HOOK_WAIT, WAIT, REFRESH_WAIT = 1.0, 10.0, 1.0
_hook = None  # The agent's event that this process handles.
_running = None  # The command that runs, and its arguments.
_count = 0


class CoreOwns(Exception):
    """The command is the core's to run. Nothing was written."""


def core_owns(db):
    try:
        found = db.execute("SELECT 1 FROM activity_owner WHERE owner='core'").fetchall()
    except sqlite3.OperationalError as error:
        if "no such table: activity_owner" not in str(error):
            raise
        return False
    return bool(found)


@contextlib.contextmanager
def writing(db):
    """The transaction of a command, which has the write lock from its start."""
    if core_owns(db):  # Looked at first without the lock.
        raise CoreOwns
    with db:
        db.execute("BEGIN IMMEDIATE")
        if core_owns(db):
            raise CoreOwns
        _note_states(db)
        yield
        if _repeats(db):
            db.rollback()  # The caller needs only the command's answer.


def _core_was_here(db):
    """Whether a core has owned the tables, and so added its own."""
    return db.execute("SELECT 1 FROM main.sqlite_master WHERE name='core_turns'").fetchone() is not None


def _note_states(db):
    """From now on each write of a terminal's state on this connection notes its time for the core, as `Turns::shown` does
    there, also when the words stay the same. An event that a killed core has left in the spool then replaces no newer
    state (`Turns::late`). When the turn began is noted by `_began`. A trigger, because a command with a `bridge` has
    committed before `writing` goes on; only this connection has it, so the database's schema stays as it is."""
    if not _core_was_here(db):
        return
    for name, write in (("core_shown", "UPDATE OF state,detail"), ("core_opened", "INSERT")):
        # No ON CONFLICT: that of the statement around it would hold here, too.
        db.execute(f"""CREATE TEMP TRIGGER IF NOT EXISTS {name} AFTER {write} ON main.activity BEGIN
            INSERT INTO core_turns SELECT NEW.id,0,0 WHERE NOT EXISTS (SELECT 1 FROM core_turns WHERE terminal=NEW.id);
            UPDATE core_turns SET shown=max(shown,(julianday('now')-2440587.5)*86400) WHERE terminal=NEW.id; END""")


def _began(db, key, at):
    """Note for the core when a turn began, or the owner ended it: `Turns::began`, with the same commands. The next core then
    knows that what began before is late, also a hook of its own time that writes only now."""
    if _core_was_here(db):
        db.execute("""INSERT INTO core_turns VALUES (?,?,?) ON CONFLICT (terminal)
                      DO UPDATE SET began=max(began,excluded.began), shown=max(shown,excluded.shown)""", (key, at, at))


def _turn(db, key, queued):
    """Before `_began`: a prompt that is queued while a turn runs leaves the permission prompts and questions of that turn in
    time, so keep when the turn began. The core has the same note (`Turns::turn`)."""
    if not _core_was_here(db):
        return
    if queued:
        db.execute("INSERT OR IGNORE INTO manager_settings SELECT 'claude_turn:'||terminal,began FROM core_turns WHERE terminal=?", (key,))
    else:
        db.execute("DELETE FROM manager_settings WHERE key=?", ("claude_turn:" + key,))


def _repeats(db):
    """Whether the command writes again what the core has written with the hook's event, before it gave the tables back:
    that could replace what another event has shown since. As the core judges it (`Owner::command`). None of these
    commands has a `bridge`."""
    name, values = _running
    if _hook is None or values.get("key") != _hook.key:
        return False
    try:
        whole, = db.execute("SELECT whole FROM core_applied WHERE id=?", (_hook.name,)).fetchone() or (None,)
    except sqlite3.OperationalError as error:
        if "no such table: core_applied" not in str(error):
            raise
        return False
    return whole == 1 or whole == 2 and (name == "claude_tool" or name == "claude_state" and not values["decided"])


class Event:
    """The hook's event: its terminal, id and time, and how many seconds it may still wait for the core."""
    def __init__(self, key, name, began, left, sent=True):
        self.key, self.name, self.began, self.left, self.sent = key, name, began, left, sent


@contextlib.contextmanager
def surviving(what):
    """Around a write without which the agent goes on: what the core or its spool cannot take is no reason to end it."""
    try:
        yield
    except (OSError, ValueError) as error:
        trace.record(f"{what} failed type={type(error).__name__}")


@contextlib.contextmanager
def handling(key):
    """Around everything a hook of this terminal does. `meridian hook` has sent the event to the core before, and says
    under which id and what is left of the wait; no program that Python starts may inherit that."""
    global _hook
    outer, now = _hook, time.time()
    given = os.environ.pop("MERIDIAN_HOOK", "").split()
    try:
        _hook = Event(key, given[0], float(given[1]), float(given[2]))
    except (IndexError, ValueError):
        _hook = Event(key, f"{now:.6f}-{os.getpid()}", now, HOOK_WAIT, sent=False)
    try:
        yield
    finally:
        _hook = outer


def command(function):
    parameters = inspect.signature(function)

    @functools.wraps(function)
    def run(db, *args, **options):
        global _running
        given = parameters.bind(db, *args, **options)
        given.apply_defaults()
        values = {name: value for name, value in given.arguments.items() if name not in ("db", "bridge")}
        gone = values.pop("gone", None)
        db.commit()
        for _ in range(10):
            _running = function.__name__, values
            try:
                return function(db, *args, **options)
            except CoreOwns:
                pass
            with gone(values["rows"]) if gone else contextlib.nullcontext() as found:
                done, answer = _send(db, function.__name__, dict(values, rows=found) if gone else values)
            if done:
                return answer
            # Python owns the tables again.
        raise ValueError("The owner of the activity tables keeps changing. Try again.")
    return run


# Whose caller starts a terminal next, and what every refresh does again.
STARTS = ("register", "add_terminal", "open_terminal", "open_reviewer")
REPEATED = ("vanished", "agent_session")


def _send(db, name, values):
    """Whether the core has the command, or will have it, and what it answers."""
    global _count
    at = time.time()
    _count += 1
    request = dict(id=f"{at:.6f}-{os.getpid()}-{_count}", command=name, args=_plain(values), at=at)
    if _hook is not None and values.get("key") == _hook.key:
        request.update(event=_hook.name, time=_hook.began)
    wait = min(_hook.left if _hook is not None else WAIT, REFRESH_WAIT if name in REPEATED else WAIT)
    if name in STARTS + REPEATED:
        request["until"] = at + wait
    answer = _ask(db, request, wait)
    if answer is not None and "error" not in answer:
        return "done" in answer, answer.get("done")
    trace.record(f"the core did not take {name}" + (": silent" if answer is None else ": error"))
    if name in STARTS:
        raise ValueError("Meridian's core does not answer, so the terminal was not started. Try again, or quit Meridian "
                         "and open it again." if answer is None else str(answer["error"]))
    if name in REPEATED:
        return True, None
    if core_client.spool(_root(db), request, lambda: core_owns(db)):
        return True, GUESSES[name](db, **values) if name in GUESSES else None
    # Python owns the tables again, and the core may have had the command before.
    found = db.execute("SELECT result FROM core_applied WHERE id=?", (request["id"],)).fetchone()
    return found is not None, json.loads(found[0]) if found and found[0] else None


def _root(db):
    return Path(db.execute("PRAGMA database_list").fetchone()[2]).parent


def _ask(db, request, wait):
    started = time.monotonic()
    answer = core_client.ask(_root(db), request, wait) if wait > 0 else None
    if _hook is not None:
        _hook.left = 0 if answer is None else max(0, _hook.left - (time.monotonic() - started))
    return answer


def _plain(values):
    """The arguments as the core takes them. Of an event only what the event log keeps: a tool's input and result can
    hold passwords and be of any size, and no row depends on them."""
    plain = dict(values)
    for name, value in values.items():
        if name == "event":
            plain[name] = event_log.told(value, event_log.CLAUDE + event_log.AGY)
        elif name in ("keep", "decided", "error", "failed", "trusted"):
            plain[name] = bool(value)
        elif name in ("detail", "title", "role", "phrase"):
            plain[name] = None if value is None else str(value)
        elif name == "ask":
            plain[name] = int(value)
    return plain


# MARK: The event log, for event_log.Entry

def _existing(root):
    """A connection that makes and changes nothing by itself: the log works without the bridge's own `database()`, which
    a refused call must not need. Not mode=ro, which fails while no other process has the database open."""
    return contextlib.closing(sqlite3.connect((Path(root) / "activity.sqlite").as_uri() + "?mode=rw", uri=True, timeout=1))


def log_start(key):
    """The id of the event that is being handled, from which the core reads the process, and when it began."""
    if _hook is not None and _hook.key == key:
        return _hook.name, _hook.began
    now = time.time()
    return f"{now:.6f}-{os.getpid()}", now


def log_began(root, name, line, event, refused=False):
    """Whether the core has the event, or will have it, and so writes its line. A refused one has nothing to follow.
    `event`: what the line has of it, with every text whole. The core stores what the event says by itself together with
    it, as it does for `meridian hook`, so that a hook that is killed now has left both."""
    with _existing(root) as db:
        if not core_owns(db):
            return False
        if _hook is not None and _hook.name == name and _hook.sent:
            return True  # By `meridian hook`.
        request = dict(id=name, hook=dict(line, event=event), **{"refused": True} if refused else {})
        answer = _ask(db, request, _hook.left if _hook is not None else WAIT)
        if answer is not None and "error" not in answer:
            return "done" in answer or "kept" in answer
        try:
            # For the log alone: Python goes on with the event, and its commands follow.
            return core_client.spool(root, request if refused else dict(request, python=True), lambda: core_owns(db))
        except OSError:
            return True  # The core may have it all the same, and a second line would be wrong for good.


def log_ended(root, name, line):
    """Whether the core has what Python made of the event, or will have it. Also of one that began while Python owned the
    tables: whoever owns them at its end writes the line."""
    with _existing(root) as db:
        if not core_owns(db):
            return False
        try:
            return _send(db, "log_event", dict(id=name, line=line))[0]
        except OSError:
            return True  # As above.


# MARK: A terminal's state and its reason, for the commands below

def remember_reason(db, key, detail, reason):
    """Record why the terminal's row, now showing detail, is in its state; None forgets any earlier reason."""
    try:
        if reason is None:
            db.execute("DELETE FROM activity_reasons WHERE id=?", (key,))
        else:
            db.execute("INSERT OR REPLACE INTO activity_reasons (id, detail, reason) VALUES (?,?,?)",
                       (key, str(detail), reason))
    except sqlite3.OperationalError as error:
        if not activity_schema.missing(error):
            raise


def record_error(db, key, detail):
    """Mark a "Needs you" written with this detail as an error the agent stopped on, not a question. agent_errors is
    for the previous version, which reads only that."""
    db.execute("INSERT OR REPLACE INTO agent_errors VALUES (?,?)", (key, detail))
    remember_reason(db, key, detail, Reason.ERROR)


# MARK: Terminals

@command
def register(db, key, stream, provider, title):
    """Add a terminal, unless it is known."""
    if db.execute("SELECT 1 FROM workstream_terminals WHERE id=?", (key,)).fetchone():
        return  # Nothing to write, so no wait for the lock or the core: every refresh asks for every workstream.
    with writing(db):
        db.execute("INSERT OR IGNORE INTO workstream_terminals VALUES (?,?,?,?)", (key, stream, provider, title))


@command
def add_terminal(db, key, stream, provider, name):
    """Add another terminal to a workstream, titled with its agent's name and, after the first, a number."""
    with writing(db):
        count = db.execute("SELECT count(*) FROM workstream_terminals WHERE stream=? AND provider=?",
                           (stream, provider)).fetchone()[0]
        db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)",
                   (key, stream, provider, name + (f" {count + 1}" if count else "")))


@command
def remove_terminal(db, key, *, bridge):
    """Take back a terminal that could not start."""
    with writing(db), event_log.change(bridge, "add-terminal", key, db=db):
        db.execute("DELETE FROM workstream_terminals WHERE id=?", (key,))
        db.execute("DELETE FROM activity WHERE id=?", (key,))


@command
def open_terminal(db, key, detail, session=None, transcript=None, *, keep=False, bridge):
    """The terminal starts. keep: an agent that has a row already goes on with it."""
    with writing(db), event_log.change(bridge, "open-terminal", key, db=db):
        row = key, session, State.READY, detail, transcript
        if keep:
            db.execute("INSERT OR IGNORE INTO activity VALUES (?,?,?,?,?)", row)
        else:
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,?,?)", row)
        _turn(db, key, False)
        _began(db, key, time.time())


@command
def close_terminal(db, key):
    """Returns whether it was open."""
    with writing(db):
        return db.execute("INSERT OR IGNORE INTO closed_terminals VALUES (?)", (key,)).rowcount > 0


@command
def reopen_terminal(db, key):
    with writing(db):
        db.execute("DELETE FROM closed_terminals WHERE id=?", (key,))


@command
def to_shell(db, key, *, bridge):
    """The agent has quit and its shell goes on, unless the terminal is closed. Returns whether it does."""
    with writing(db), event_log.change(bridge, "exit-terminal", key, db=db):
        if db.execute("SELECT 1 FROM closed_terminals WHERE id=?", (key,)).fetchone():
            return False
        db.execute("UPDATE workstream_terminals SET provider='shell',title='Terminal' WHERE id=?", (key,))
        # Invalidates late agent hooks without deleting saved transcripts or links.
        db.execute(f"UPDATE activity SET session=NULL,state='{State.READY}',detail='Shell is ready.' WHERE id=?", (key,))
        _turn(db, key, False)
        _began(db, key, time.time())
    return True


@command
def vanished(db, rows, gone, *, bridge):
    """Mark Working rows Offline whose terminal is neither registered nor running. `rows` holds (terminal, session,
    transcript) as the caller read them: a row or a registration that is new since then stays. `gone` is a context
    manager over the rows that gives those still without a terminal, looked at once the write lock is held."""
    with writing(db), event_log.change(bridge, "vanished", *(row[0] for row in rows), db=db):
        with gone(rows) as found:
            for key, session, transcript in found:
                db.execute(f"""UPDATE activity SET state='{State.OFFLINE}',detail='Terminal is no longer registered.'
                    WHERE id=? AND session IS ? AND transcript IS ? AND state='{State.WORKING}'
                      AND (id NOT IN (SELECT id FROM workstream_terminals)
                           OR id IN (SELECT id FROM closed_terminals))""", (key, session, transcript))


@command
def open_reviewer(db, key, stream, provider, name, *, bridge):
    with writing(db), event_log.change(bridge, "review-terminal", key, db=db):
        db.execute("INSERT OR IGNORE INTO workstream_terminals VALUES (?,?,?,?)", (key, stream, provider, name))
        db.execute(f"INSERT OR REPLACE INTO activity VALUES (?,NULL,'{State.WORKING}',?,NULL)",
                   (key, name + " is reviewing."))


# MARK: Meridian's own lines

@command
def reviewing(db, key, session, line, *, bridge):
    """Show that Meridian judges the agent's event, while its hook waits. The line has its own place in the event log,
    although a hook writes it: the hook can run for minutes, and the terminal's other events find this row."""
    with writing(db), event_log.change(bridge, "manager", key, db=db, apart=True):
        if db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?",
                      (State.WORKING, line, key, session)).rowcount:
            remember_reason(db, key, line, Reason.REVIEWING)


@command
def linear_reply(db, key, ask, *, bridge):
    """The question the agent stopped on has its answer from Linear, if the reply is saved and the terminal still shows
    the question. Repeated, it changes nothing more."""
    with writing(db), event_log.change(bridge, "linear-reply", key, db=db):
        db.execute(f"""UPDATE activity SET state='{State.REVIEW}',detail='Linear reply received.'
                      WHERE id=? AND state='{State.NEEDS_YOU}'
                      AND EXISTS (SELECT 1 FROM linear_stopped_questions s JOIN linear_questions q ON q.ask=s.ask
                                  WHERE s.ask=? AND s.session=activity.session AND s.detail=activity.detail
                                  AND q.reply IS NOT NULL)""", (key, ask))


# MARK: Claude

INTERRUPTED, WORKING = "Turn interrupted.", "Claude is working on your request."
# How Meridian's own lines began while it reviewed a request, in rows written without a reason.
REVIEWING_PREFIXES = ("Meridian is ", "The manager is ")
# The reason a Claude hook's own "Needs you" has. A manager's outcome has none, and is judged by its text as before.
HOOK_REASONS = {"PermissionRequest": Reason.PERMISSION, "PreToolUse": Reason.QUESTION, "StopFailure": Reason.ERROR}
NOTIFICATION_REASONS = {"permission_prompt": Reason.PERMISSION, "elicitation_dialog": Reason.QUESTION}


# Seconds, for `just_asked`: the most between the opening of Claude's permission prompt or question and a prompt that was sent
# before the owner could see it. It rests on a single case seen in use, 70 ms apart; `refused_live.py BUILD_APP asked` makes such
# cases, 19 to 115 ms apart (Claude Code 2.1.358). The core has the same (`JUST` in owner.rs).
JUST = 1.0


def interrupted(event):
    """Whether the owner ended Claude's turn: with a No, or Esc, in its permission prompt, or with Esc or Ctrl+C while it
    ran. Claude may go on all the same (`queued`)."""
    return event.get("hook_event_name") == "Interrupt" and event.get("reason") in ("permission_denied", "stop")


def stopped(event):
    """Whether it was with Esc or Ctrl+C while the turn ran, and not in a permission prompt."""
    return interrupted(event) and event["reason"] == "stop"


def queued(db, key, event):
    """Whether Claude may go on after this Interrupt, with a prompt that came while the turn ran. The event of such a
    prompt comes when it is queued, and none comes when Claude takes it: into the running turn, or after the Interrupt.
    When the transcript shows the first, `manager_store.forget_taken` has dropped the note.
    After Esc or Ctrl+C the rows then stay as they are. A refusal has ended the permission prompt that they show, so
    `streams._hook` says that Claude is at work."""
    return interrupted(event) and db.execute(
        "SELECT 1 FROM manager_settings WHERE key=?", ("claude_queued:" + key,)).fetchone() is not None


def in_turn(db, key):
    """Whether Claude's turn goes on, by the terminal's rows. The end of a turn takes the running tool away."""
    return db.execute(f"""SELECT 1 FROM activity a WHERE id=? AND (state='{State.WORKING}' OR state='{State.NEEDS_YOU}'
                          AND EXISTS (SELECT 1 FROM manager_tools WHERE terminal=a.id))""", (key,)).fetchone() is not None


def answered(db, key):
    """Whether the rows show what came after the refusal: Claude does not wait for its hook. The turn has ended, or a tool
    has begun since. A prompt that was queued after the call has taken its tool away, but not the reason that the
    permission prompt has."""
    if db.execute("SELECT 1 FROM manager_tools WHERE terminal=? AND started>?", (key, log_start(key)[1])).fetchone():
        return True
    state, detail = db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone() or (None, None)
    asks = state == State.NEEDS_YOU and activity_schema.reason(db, key, detail or "") == Reason.PERMISSION
    return not asks and not in_turn(db, key)


def _compacted(db, key, event):
    """Whether Claude has only compacted its context, by itself, in a turn that goes on. After /compact none does."""
    return event.get("hook_event_name") == "SessionStart" and event.get("source") == "compact" and in_turn(db, key)


def _of_interrupted(db, key, event):
    """Whether a tool begins for the prompt whose turn an Interrupt has ended, as the terminal still shows. Claude starts its
    hook first, but that can look at the clock after the Interrupt's. The note has the time and the prompt of the newest
    Interrupt, and whoever owned the tables then has written it."""
    return event.get("hook_event_name") == "PreToolUse" and not event.get("agent_id") and db.execute(
        f"""SELECT 1 FROM activity a JOIN manager_settings s ON s.key='claude_interrupted:'||a.id
            WHERE a.id=? AND a.state='{State.READY}' AND a.detail=? AND substr(s.value,instr(s.value,' ')+1)=?""",
        (key, INTERRUPTED, str(event.get("prompt_id") or ""))).fetchone() is not None


def _note_interrupted(db, key, event):
    """For `_of_interrupted`. The hook of an older one can end last."""
    db.execute("""INSERT INTO manager_settings VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value
                  WHERE CAST(excluded.value AS REAL)>=CAST(value AS REAL)""",
               ("claude_interrupted:" + key, f"{log_start(key)[1]!r} {event.get('prompt_id') or ''}"))


def _since_asked(db, key):
    """The seconds to this hook from the time when Claude opened the permission prompt or question that the terminal shows.
    None: it shows none. The note has that time and the words, which are the manager's own when it has left the decision to
    the owner: then the row has no reason."""
    state, detail = db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone() or (None, None)
    note, = db.execute("SELECT value FROM manager_settings WHERE key=?", ("claude_asked:" + key,)).fetchone() or (None,)
    if note is None or state != State.NEEDS_YOU:
        return None
    asked, _, words = note.partition(" ")
    shown = words == detail or activity_schema.reason(db, key, detail or "") in (Reason.PERMISSION, Reason.QUESTION)
    return log_start(key)[1] - float(asked) if shown else None


def just_asked(db, key, event):
    """Whether this prompt was sent just before the owner could see the permission prompt or question that the terminal shows.
    None can be sent until that is answered, and nobody has answered it and sent a prompt within JUST. One whose hook began
    before Claude asked, and is slower, answers nothing either."""
    since = _since_asked(db, key) if event.get("hook_event_name") == "UserPromptSubmit" else None
    return since is not None and since < JUST


def _stops_allowed(db, key, event):
    """Whether Esc or Ctrl+C ends a call that the owner had allowed, while a prompt is queued. No event tells of the
    allowing, so the terminal still shows Claude's question, and Claude goes on with that prompt."""
    since = _since_asked(db, key) if stopped(event) and queued(db, key, event) else None
    return since is not None and since > 0


def _before_turn(db, key, event):
    """Whether what Claude asks, or its tool, is from before the turn began: with the notes of `_began` and `_turn`, as in
    `Turns::is_late`. An Esc after which Claude goes on with a queued prompt leaves no other (`claude_tool`)."""
    if event.get("hook_event_name") not in ("PermissionRequest", "Notification", "PreToolUse") or _hook is None or _hook.key != key \
            or not _core_was_here(db):
        return False
    return db.execute("""SELECT 1 FROM core_turns WHERE terminal=? AND ?<coalesce(
                         (SELECT CAST(value AS REAL) FROM manager_settings WHERE key='claude_turn:'||terminal),began)""",
                      (key, _hook.began)).fetchone() is not None


def _late(db, key, event):
    """Whether the turn that the event is of was over before it could write: an Interrupt has ended it, or the next prompt
    came before the Interrupt's own hook got here. `streams._hook` notes both times. The core has its own (`Turns::late`),
    and neither knows the other's from before a change of the owner. Or whether Claude may go on after Esc or Ctrl+C, or the
    prompt waits behind Claude's own (`just_asked`), or what Claude asks is from before such an Esc (`_before_turn`)."""
    prompt = event.get("hook_event_name") == "UserPromptSubmit"  # One can come after the next one, too.
    rows = db.execute("SELECT value FROM manager_settings WHERE key IN (?,?)", (
        ("claude_prompted:" if prompt or interrupted(event) else "claude_refused:") + key, "claude_refused:" + key if prompt else None)).fetchall()
    late = (_hook is not None and _hook.key == key and any(_hook.began < float(value) for value, in rows)
            or stopped(event) and queued(db, key, event) or _of_interrupted(db, key, event) or just_asked(db, key, event)
            or _before_turn(db, key, event))
    if late:
        event_log.noted(skipped="turn")
    return late


@command
def claude_tool(db, key, session, event, phrase):
    """Note the tool a hook is about, or that none runs any more. Returns whether the hook is the terminal's.
    One that begins after an Interrupt, for another prompt, shows that Claude goes on, with a prompt whose own hook the
    Interrupt overtook, so that it was late. A subagent in the background goes on by itself."""
    if not db.execute("SELECT 1 FROM activity WHERE id=? AND session=?", (key, session)).fetchone():
        return False
    name = event.get("hook_event_name")
    if name == "PreToolUse":
        with writing(db):
            if not _late(db, key, event):
                db.execute("INSERT OR REPLACE INTO manager_tools VALUES (?,?,?,?)", (key, session, phrase, log_start(key)[1]))
                if event.get("prompt_id") and not event.get("agent_id"):
                    db.execute(f"UPDATE activity SET state='{State.WORKING}',detail=? WHERE id=? AND state='{State.READY}' AND detail=?",
                               (WORKING, key, INTERRUPTED))
    elif (name in ("Stop", "StopFailure", "SessionStart", "UserPromptSubmit") or interrupted(event)) and not event.get("agent_id"):
        with writing(db):
            late, running = _late(db, key, event), in_turn(db, key)
            if name == "UserPromptSubmit" and running:  # A late one too: it or the newer one was queued.
                _turn(db, key, True)
                if not event.get("notice"):
                    value, = db.execute("SELECT value FROM manager_settings WHERE key=?", ("claude_queued:" + key,)).fetchone() or (None,)
                    db.execute("INSERT OR REPLACE INTO manager_settings VALUES (?,?)",
                               ("claude_queued:" + key, claude_queue.noted(value, log_start(key)[1])))
            elif name == "UserPromptSubmit" and not late:
                db.execute("DELETE FROM manager_settings WHERE key=?", ("claude_queued:" + key,))
            if late and interrupted(event):  # What was asked before it is late all the same, though a prompt looks queued.
                db.execute("UPDATE manager_settings SET value=? WHERE key=? AND CAST(value AS REAL)<?",
                           (repr(log_start(key)[1]), "claude_turn:" + key, log_start(key)[1]))
                if _stops_allowed(db, key, event):
                    db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
                    db.execute(f"UPDATE activity SET state='{State.WORKING}',detail=? WHERE id=?", (WORKING, key))
            if not late and not _compacted(db, key, event):
                db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
                if name == "UserPromptSubmit" or interrupted(event):
                    _turn(db, key, running and name == "UserPromptSubmit")
                    _began(db, key, log_start(key)[1])
                if interrupted(event):
                    _note_interrupted(db, key, event)
    return True


@command
def claude_state(db, key, session, event, state, detail, decided):
    """Write what a hook makes of its terminal. decided: Meridian chose the state, so its text gives the reason."""
    name = event["hook_event_name"]
    with writing(db):
        if _late(db, key, event) or _compacted(db, key, event):
            return
        # A permission prompt's notification follows it within seconds, while the manager may still settle it.
        if name == "Notification":
            shown = str((db.execute("SELECT detail FROM activity WHERE id=? AND session=?", (key, session)).fetchone()
                         or [""])[0] or "")
            why = activity_schema.reason(db, key, shown)
            if why == Reason.REVIEWING if why is not None else shown.startswith(REVIEWING_PREFIXES):
                return
        written = str(detail) if name == "Stop" else str(detail)[:2000]
        before, = db.execute("SELECT detail FROM activity WHERE id=?", (key,)).fetchone() or (None,)
        reviewed = activity_schema.reason(db, key, before or "") == Reason.REVIEWING
        if not db.execute("UPDATE activity SET state=?,detail=?,transcript=COALESCE(?,transcript) WHERE id=? AND session=?",
                          (state, written, event.get("transcript_path"), key, session)).rowcount:
            return
        why = None
        if state == State.NEEDS_YOU and not decided:
            why = (NOTIFICATION_REASONS.get(event.get("notification_type")) if name == "Notification"
                   else HOOK_REASONS.get(name))
        remember_reason(db, key, written, why)
        if name == "StopFailure":
            record_error(db, key, written)
        if interrupted(event) and written == INTERRUPTED and not event.get("agent_id"):
            _note_interrupted(db, key, event)  # Another hook may have run since `claude_tool`, for which this one was late.
        if state == State.NEEDS_YOU and name in ("PermissionRequest", "PreToolUse"):  # A notification comes seconds later.
            # Claude opens a permission prompt beside the hook, but a question when the hook ends, which may have waited for the manager.
            opened = time.time() if reviewed and name == "PreToolUse" else log_start(key)[1]
            db.execute("INSERT OR REPLACE INTO manager_settings VALUES (?,?)", ("claude_asked:" + key, f"{opened!r} {written}"))


@command
def subagent(db, key, session, event):
    """Follow a subagent. One that finished stays finished until it starts again: its last tool results may come late."""
    agent = event.get('agent_id')
    if not agent:
        return
    name = event['hook_event_name']
    states = {'SubagentStart': State.WORKING, 'SubagentStop': State.FINISHED, 'PermissionRequest': State.NEEDS_YOU,
              'PreToolUse': State.NEEDS_YOU, 'PostToolUse': State.WORKING, 'PostToolUseFailure': State.WORKING}
    if name not in states:
        return
    with writing(db):
        db.execute(f"""INSERT INTO agents VALUES (?,?,?,?,?,?,?) ON CONFLICT(stream,session,agent)
            DO UPDATE SET role=coalesce(excluded.role,agents.role),
            state=CASE WHEN agents.state='{State.FINISHED}' AND excluded.state!='{State.FINISHED}' AND ?!='SubagentStart'
                       THEN agents.state ELSE excluded.state END,
            path=coalesce(excluded.path,agents.path),result=coalesce(excluded.result,agents.result)""",
            (key, session, agent, event.get('agent_type'), states[name], event.get('agent_transcript_path'),
             event.get('last_assistant_message'), name))


@command
def agent_session(db, key, session, transcript):
    """Keep where a conversation's subagents are found."""
    with writing(db):
        db.execute('INSERT OR IGNORE INTO agent_sessions VALUES (?,?,?)', (key, session, transcript))
        db.execute('UPDATE agent_sessions SET transcript=? WHERE stream=? AND session=? AND transcript!=?',
                   (transcript, key, session, transcript))


# MARK: Codex

@command
def codex_thread(db, key, thread, *, bridge):
    """The conversation the terminal shows."""
    with writing(db), event_log.change(bridge, "codex", key, db=db):
        db.execute("UPDATE activity SET session=? WHERE id=?", (thread, key))


@command
def codex_state(db, key, thread, state, detail, error, *, bridge):
    with writing(db), event_log.change(bridge, "codex", key, db=db):
        db.execute("UPDATE activity SET session=?,state=?,detail=? WHERE id=?", (thread, state, detail, key))
        if error:
            record_error(db, key, detail)


@command
def codex_empty(db, key, *, bridge):
    """A new conversation has no turn yet. It cannot be resumed, so it is not kept as the session."""
    with writing(db), event_log.change(bridge, "codex", key, db=db):
        db.execute(f"UPDATE activity SET state='{State.READY}',detail='Codex is ready for a prompt.' WHERE id=?", (key,))


@command
def codex_waiting(db, key, detail, *, bridge):
    with writing(db), event_log.change(bridge, "codex", key, db=db):
        db.execute(f"UPDATE activity SET detail=? WHERE id=? AND state='{State.READY}'", (detail, key))


@command
def codex_child(db, key, child, title, role, state):
    with writing(db):
        db.execute("INSERT OR REPLACE INTO codex_children VALUES (?,?,?,?,?)", (key, child, title, role, state))


@command
def codex_children_gone(db, key, children):
    with writing(db):
        db.executemany(f"UPDATE codex_children SET state='{State.OFFLINE}' WHERE stream=? AND id=?",
                       [(key, child) for child in children])


# MARK: OpenCode

def opencode_runs(db, key, session, launch):
    """Whether this OpenCode process and conversation are still the terminal's."""
    return db.execute("""SELECT 1 FROM activity a JOIN workstream_terminals t ON a.id=t.id
        WHERE a.id=? AND a.session=? AND t.provider='opencode'
        AND EXISTS (SELECT 1 FROM manager_settings WHERE key='opencode_launch:' || a.id AND value=?)
        AND NOT EXISTS (SELECT 1 FROM closed_terminals WHERE id=a.id)""", (key, session, launch)).fetchone() is not None


@command
def opencode_started(db, key, session, state, *, bridge):
    with writing(db), event_log.change(bridge, "opencode", key, db=db):
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,'Opening OpenCode.',NULL)", (key, session, state))


@command
def opencode_state(db, key, session, launch, state, detail, failed):
    """Returns whether the process that reports it is still the terminal's; another one's report changes nothing."""
    with writing(db):
        if not opencode_runs(db, key, session, launch):
            return False
        db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?", (state, str(detail), key, session))
        remember_reason(db, key, detail, None)
        if failed:
            record_error(db, key, detail)
    return True


# MARK: Antigravity

TRUST = "Antigravity asks whether to trust this folder. Answer in its terminal."
AGY_READY = (State.READY, "Antigravity is ready for a prompt.")


def _agy_show(db, key, state, detail, trusted, session=None):
    """Show a hook's state, or, while agy's trust question is open, keep the question showing and remember the
    state for when it is answered. `session`, when given, limits the change to that conversation."""
    if not trusted:
        event_log.noted(untrusted=True)
        db.execute("UPDATE agy_terminals SET parked=? WHERE id=?", (json.dumps([state, str(detail)]), key))
        db.execute(f"UPDATE activity SET state='{State.NEEDS_YOU}',detail=? WHERE id=?", (TRUST, key))
    elif session is None:
        db.execute("UPDATE activity SET state=?,detail=? WHERE id=?", (state, str(detail), key))
    else:
        db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?", (state, str(detail), key, session))


def agy_turn(db, key, launch, turns):
    """Whether the terminal still runs the agy process that was started with `launch`, and is still in this turn."""
    return db.execute("SELECT 1 FROM agy_terminals WHERE id=? AND launch=? AND turns=?",
                      (key, launch, turns)).fetchone() is not None


def agy_process(db, key, launch, pid):
    """How many turns the agy process `pid` has started, or None when it is not the terminal's."""
    row = db.execute("""SELECT l.turns,l.pid FROM workstream_terminals w JOIN agy_terminals l ON l.id=w.id
                        WHERE w.id=? AND w.provider='agy' AND l.launch=?""", (key, launch)).fetchone()
    # Another process, a terminal that has since become a shell, or an agy run nested inside this one, which
    # inherits the launch token: agy runs its hooks as direct children, so only the started process counts.
    return None if not row or row[1] is not None and row[1] != pid else row[0]


@command
def agy_started(db, key, launch, folder, trusted, *, bridge):
    with writing(db), event_log.change(bridge, "agy", key, db=db):
        db.execute("INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder,started,parked) "
                   "VALUES (?,?,NULL,0,?,NULL,NULL)", (key, launch, folder))
        _agy_show(db, key, *AGY_READY, trusted)


@command
def agy_pid(db, key, launch, pid):
    with writing(db):
        db.execute("UPDATE agy_terminals SET pid=? WHERE id=? AND launch=?", (pid, key, launch))


@command
def agy_folder(db, key, folder):
    """The folder of a terminal that was started before Meridian recorded it."""
    with writing(db):
        db.execute("UPDATE agy_terminals SET folder=? WHERE id=? AND folder IS NULL", (folder, key))


@command
def agy_event(db, key, launch, pid, event, tool, held, trusted):
    """Follow a hook of the terminal's agy. Returns how many turns had started before it, or None when it is not that
    process's. tool: what a tool call does, in words. held: what the owner is asked when a gate holds the call."""
    conversation, name = event["conversationId"], event.get("hookEventName")
    with writing(db):
        turns = agy_process(db, key, launch, pid)
        if turns is None:
            return None
        # The conversation the process runs now, also after the owner starts a new one in it.
        db.execute("UPDATE activity SET session=?,transcript=COALESCE(?,transcript) WHERE id=?",
                   (conversation, event.get("transcriptPath"), key))
        # While agy asks whether to trust the folder, the terminal keeps showing that question, and each state
        # below is remembered and shown once it is answered.
        if name == "SessionStart":
            _agy_show(db, key, *AGY_READY, trusted)
        elif name == "PreToolUse":
            db.execute("INSERT OR REPLACE INTO manager_tools VALUES (?,?,?,?)", (key, conversation, tool, time.time()))
            _agy_show(db, key, *((State.NEEDS_YOU, held) if held else (State.WORKING, "Antigravity: " + tool)), trusted)
        elif name == "PostToolUse":
            _agy_show(db, key, State.WORKING, "Antigravity is continuing.", trusted)
        elif name == "PreInvocation" and event.get("invocationNum") != 0:
            # The model runs again, so a held command was answered.
            if db.execute(f"SELECT 1 FROM activity WHERE id=? AND state='{State.NEEDS_YOU}' AND detail<>?",
                          (key, TRUST)).fetchone():
                _agy_show(db, key, State.WORKING, "Antigravity is continuing.", trusted)
        elif name == "PreInvocation":
            # The start of a turn: the owner's prompt, or a message Meridian typed for them.
            db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
            _agy_show(db, key, State.WORKING, "Antigravity is working on your request.", trusted)
            db.execute("UPDATE agy_terminals SET turns=turns+1,started=? WHERE id=?", (time.time(), key))
            _began(db, key, log_start(key)[1])
    return turns


@command
def agy_checking(db, key, launch, turns, state, detail, trusted):
    """The turn goes on: agy is told to check what it wants to hand off."""
    with writing(db):
        if agy_turn(db, key, launch, turns):
            _agy_show(db, key, state, detail, trusted)


@command
def agy_stopped(db, key, launch, turns, conversation, state, detail, trusted):
    """Write how a turn ended. Returns False, and changes nothing, when the terminal was relaunched or has started its
    next turn, as it can while a handoff is captured."""
    with writing(db):
        if not agy_turn(db, key, launch, turns):
            return False
        db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
        _agy_show(db, key, state, detail, trusted, conversation)
        if state == State.NEEDS_YOU:
            record_error(db, key, str(detail))
    return True


@command
def agy_asks(db, key, state, detail, *, bridge):
    """agy asks whether to trust its folder; the state it had comes back with the answer."""
    with writing(db), event_log.change(bridge, "agy", key, db=db):
        _agy_show(db, key, state, detail, False)


@command
def agy_answered(db, key, *, bridge):
    """The trust question was answered: show what the hooks reported behind it, a first turn still working or one that
    finished. Ready when they reported nothing."""
    with writing(db), event_log.change(bridge, "agy", key, db=db):
        row = db.execute("SELECT parked FROM agy_terminals WHERE id=?", (key,)).fetchone()
        db.execute("UPDATE agy_terminals SET parked=NULL WHERE id=?", (key,))
        try:
            state, detail = json.loads(row[0])
            if not (isinstance(state, str) and isinstance(detail, str)):
                state, detail = AGY_READY
        except (TypeError, ValueError):
            state, detail = AGY_READY
        db.execute(f"UPDATE activity SET state=?,detail=? WHERE id=? AND state='{State.NEEDS_YOU}' AND detail=?",
                   (state, detail, key, TRUST))


@command
def agy_canceled(db, key, launch, turns, *, bridge):
    """The owner canceled the turn, unless the process or the turn is another one by now."""
    with writing(db), event_log.change(bridge, "agy", key, db=db):
        if db.execute(f"""UPDATE activity SET state='{State.READY}',detail='Turn interrupted.' WHERE id=?
                AND state IN ('{State.WORKING}','{State.NEEDS_YOU}')
                AND EXISTS (SELECT 1 FROM agy_terminals WHERE id=activity.id AND launch=? AND turns=?)""",
                      (key, launch, turns)).rowcount:
            db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))


# MARK: Without the core

def _closed(db, key):
    return db.execute("SELECT 1 FROM closed_terminals WHERE id=?", (key,)).fetchone() is not None


# What a command that waits in the spool will most likely answer.
GUESSES = dict(
    close_terminal=lambda db, key: not _closed(db, key),
    to_shell=lambda db, key: not _closed(db, key),
    claude_tool=lambda db, key, session, **_: db.execute("SELECT 1 FROM activity WHERE id=? AND session=?",
                                                         (key, session)).fetchone() is not None,
    opencode_state=lambda db, key, session, launch, **_: opencode_runs(db, key, session, launch),
    agy_event=lambda db, key, launch, pid, **_: agy_process(db, key, launch, pid),
    agy_stopped=lambda db, key, launch, turns, **_: agy_turn(db, key, launch, turns))
