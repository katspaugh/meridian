"""Every write to the ten tables that say what the agent terminals are doing, one function for each command:

    activity, activity_reasons, agent_errors, manager_tools, agents, agent_sessions, codex_children, agy_terminals,
    workstream_terminals, closed_terminals

No other module writes them, which Tests/test_recorded_changes.py checks, so that they can move to the core together
(docs/superpowers/plans/2026-12-24-core-activity.md, Task 6). They may be read anywhere.

A command is a transaction of its own, because another process cannot share the caller's: what the caller has written on
the connection is committed first, and a command never writes another table. Where a step also writes other tables, its
caller says which of the two goes first, and why that is right when the process is killed in between.

The commands with a `bridge` are not part of an agent's event and leave a line of their own in the event log.
"""
import functools
import json
import sqlite3
import time

import activity_schema
import event_log
from generated_states import Reason, State


def command(function):
    @functools.wraps(function)
    def run(db, *args, **options):
        db.commit()
        return function(db, *args, **options)
    return run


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
        return  # Nothing to write, so no wait for the lock: every refresh asks for every workstream.
    with db:
        db.execute("INSERT OR IGNORE INTO workstream_terminals VALUES (?,?,?,?)", (key, stream, provider, title))


@command
def add_terminal(db, key, stream, provider, name):
    """Add another terminal to a workstream, titled with its agent's name and, after the first, a number."""
    with db:
        count = db.execute("SELECT count(*) FROM workstream_terminals WHERE stream=? AND provider=?",
                           (stream, provider)).fetchone()[0]
        db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)",
                   (key, stream, provider, name + (f" {count + 1}" if count else "")))


@command
def remove_terminal(db, key, *, bridge):
    """Take back a terminal that could not start."""
    with event_log.change(bridge, "add-terminal", key, db=db):
        db.execute("DELETE FROM workstream_terminals WHERE id=?", (key,))
        db.execute("DELETE FROM activity WHERE id=?", (key,))


@command
def open_terminal(db, key, detail, session=None, transcript=None, *, keep=False, bridge):
    """The terminal starts. keep: an agent that has a row already goes on with it."""
    with event_log.change(bridge, "open-terminal", key, db=db):
        row = key, session, State.READY, detail, transcript
        if keep:
            db.execute("INSERT OR IGNORE INTO activity VALUES (?,?,?,?,?)", row)
        else:
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,?,?)", row)


@command
def close_terminal(db, key):
    """Returns whether it was open."""
    with db:
        return db.execute("INSERT OR IGNORE INTO closed_terminals VALUES (?)", (key,)).rowcount > 0


@command
def reopen_terminal(db, key):
    with db:
        db.execute("DELETE FROM closed_terminals WHERE id=?", (key,))


@command
def to_shell(db, key, *, bridge):
    """The agent has quit and its shell goes on, unless the terminal is closed. Returns whether it does."""
    with event_log.change(bridge, "exit-terminal", key, db=db):
        if db.execute("SELECT 1 FROM closed_terminals WHERE id=?", (key,)).fetchone():
            return False
        db.execute("UPDATE workstream_terminals SET provider='shell',title='Terminal' WHERE id=?", (key,))
        # Invalidates late agent hooks without deleting saved transcripts or links.
        db.execute(f"UPDATE activity SET session=NULL,state='{State.READY}',detail='Shell is ready.' WHERE id=?", (key,))
    return True


@command
def vanished(db, rows, gone, *, bridge):
    """Mark Working rows Offline whose terminal is neither registered nor running. `rows` holds (terminal, session,
    transcript) as the caller read them: a row or a registration that is new since then stays. `gone` is a context
    manager over the rows that gives those still without a terminal, looked at once the write lock is held."""
    with event_log.change(bridge, "vanished", *(row[0] for row in rows), db=db):
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        with gone(rows) as found:
            for key, session, transcript in found:
                db.execute(f"""UPDATE activity SET state='{State.OFFLINE}',detail='Terminal is no longer registered.'
                    WHERE id=? AND session IS ? AND transcript IS ? AND state='{State.WORKING}'
                      AND (id NOT IN (SELECT id FROM workstream_terminals)
                           OR id IN (SELECT id FROM closed_terminals))""", (key, session, transcript))


@command
def open_reviewer(db, key, stream, provider, name, *, bridge):
    with event_log.change(bridge, "review-terminal", key, db=db):
        db.execute("INSERT OR IGNORE INTO workstream_terminals VALUES (?,?,?,?)", (key, stream, provider, name))
        db.execute(f"INSERT OR REPLACE INTO activity VALUES (?,NULL,'{State.WORKING}',?,NULL)",
                   (key, name + " is reviewing."))


# MARK: Meridian's own lines

@command
def reviewing(db, key, session, line, *, bridge):
    """Show that Meridian judges the agent's event, while its hook waits. The line has its own place in the event log,
    although a hook writes it: the hook can run for minutes, and the terminal's other events find this row."""
    with event_log.change(bridge, "manager", key, db=db, apart=True):
        if db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?",
                      (State.WORKING, line, key, session)).rowcount:
            remember_reason(db, key, line, Reason.REVIEWING)


@command
def linear_reply(db, key, ask, *, bridge):
    """The question the agent stopped on has its answer from Linear, if the reply is saved and the terminal still shows
    the question. Repeated, it changes nothing more."""
    with event_log.change(bridge, "linear-reply", key, db=db):
        db.execute(f"""UPDATE activity SET state='{State.REVIEW}',detail='Linear reply received.'
                      WHERE id=? AND state='{State.NEEDS_YOU}'
                      AND EXISTS (SELECT 1 FROM linear_stopped_questions s JOIN linear_questions q ON q.ask=s.ask
                                  WHERE s.ask=? AND s.session=activity.session AND s.detail=activity.detail
                                  AND q.reply IS NOT NULL)""", (key, ask))


# MARK: Claude

# How Meridian's own lines began while it reviewed a request, in rows written without a reason.
REVIEWING_PREFIXES = ("Meridian is ", "The manager is ")
# The reason a Claude hook's own "Needs you" has. A manager's outcome has none, and is judged by its text as before.
HOOK_REASONS = {"PermissionRequest": Reason.PERMISSION, "PreToolUse": Reason.QUESTION, "StopFailure": Reason.ERROR}
NOTIFICATION_REASONS = {"permission_prompt": Reason.PERMISSION, "elicitation_dialog": Reason.QUESTION}


@command
def claude_tool(db, key, session, event, phrase):
    """Note the tool a hook is about, or that none runs any more. Returns whether the hook is the terminal's."""
    if not db.execute("SELECT 1 FROM activity WHERE id=? AND session=?", (key, session)).fetchone():
        return False
    name = event.get("hook_event_name")
    with db:
        if name == "PreToolUse":
            db.execute("INSERT OR REPLACE INTO manager_tools VALUES (?,?,?,?)", (key, session, phrase, time.time()))
        elif name in ("Stop", "StopFailure", "SessionStart", "UserPromptSubmit") and not event.get("agent_id"):
            db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
    return True


@command
def claude_state(db, key, session, event, state, detail, decided):
    """Write what a hook makes of its terminal. decided: Meridian chose the state, so its text gives the reason."""
    name = event["hook_event_name"]
    with db:
        # A permission prompt's notification follows it within seconds, while the manager may still settle it.
        if name == "Notification":
            shown = str((db.execute("SELECT detail FROM activity WHERE id=? AND session=?", (key, session)).fetchone()
                         or [""])[0] or "")
            why = activity_schema.reason(db, key, shown)
            if why == Reason.REVIEWING if why is not None else shown.startswith(REVIEWING_PREFIXES):
                return
        written = str(detail) if name == "Stop" else str(detail)[:2000]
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
    with db:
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
    with db:
        db.execute('INSERT OR IGNORE INTO agent_sessions VALUES (?,?,?)', (key, session, transcript))
        db.execute('UPDATE agent_sessions SET transcript=? WHERE stream=? AND session=? AND transcript!=?',
                   (transcript, key, session, transcript))


# MARK: Codex

@command
def codex_thread(db, key, thread, *, bridge):
    """The conversation the terminal shows."""
    with event_log.change(bridge, "codex", key, db=db):
        db.execute("UPDATE activity SET session=? WHERE id=?", (thread, key))


@command
def codex_state(db, key, thread, state, detail, error, *, bridge):
    with event_log.change(bridge, "codex", key, db=db):
        db.execute("UPDATE activity SET session=?,state=?,detail=? WHERE id=?", (thread, state, detail, key))
        if error:
            record_error(db, key, detail)


@command
def codex_empty(db, key, *, bridge):
    """A new conversation has no turn yet. It cannot be resumed, so it is not kept as the session."""
    with event_log.change(bridge, "codex", key, db=db):
        db.execute(f"UPDATE activity SET state='{State.READY}',detail='Codex is ready for a prompt.' WHERE id=?", (key,))


@command
def codex_waiting(db, key, detail, *, bridge):
    with event_log.change(bridge, "codex", key, db=db):
        db.execute(f"UPDATE activity SET detail=? WHERE id=? AND state='{State.READY}'", (detail, key))


@command
def codex_child(db, key, child, title, role, state):
    with db:
        db.execute("INSERT OR REPLACE INTO codex_children VALUES (?,?,?,?,?)", (key, child, title, role, state))


@command
def codex_children_gone(db, key, children):
    with db:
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
    with event_log.change(bridge, "opencode", key, db=db):
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,'Opening OpenCode.',NULL)", (key, session, state))


@command
def opencode_state(db, key, session, launch, state, detail, failed):
    """Returns whether the process that reports it is still the terminal's; another one's report changes nothing."""
    with db:
        if not opencode_runs(db, key, session, launch):
            return False
        if not db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?",
                          (state, str(detail), key, session)).rowcount:
            return False  # Replaced since the look, which does not hold the write lock.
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
    with event_log.change(bridge, "agy", key, db=db):
        db.execute("INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder,started,parked) "
                   "VALUES (?,?,NULL,0,?,NULL,NULL)", (key, launch, folder))
        _agy_show(db, key, *AGY_READY, trusted)


@command
def agy_pid(db, key, launch, pid):
    with db:
        db.execute("UPDATE agy_terminals SET pid=? WHERE id=? AND launch=?", (pid, key, launch))


@command
def agy_folder(db, key, folder):
    """The folder of a terminal that was started before Meridian recorded it."""
    with db:
        db.execute("UPDATE agy_terminals SET folder=? WHERE id=? AND folder IS NULL", (folder, key))


@command
def agy_event(db, key, launch, pid, event, tool, held, trusted):
    """Follow a hook of the terminal's agy. Returns how many turns had started before it, or None when it is not that
    process's. tool: what a tool call does, in words. held: what the owner is asked when a gate holds the call."""
    conversation, name = event["conversationId"], event.get("hookEventName")
    with db:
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
    return turns


@command
def agy_checking(db, key, launch, turns, state, detail, trusted):
    """The turn goes on: agy is told to check what it wants to hand off."""
    with db:
        if agy_turn(db, key, launch, turns):
            _agy_show(db, key, state, detail, trusted)


@command
def agy_stopped(db, key, launch, turns, conversation, state, detail, trusted):
    """Write how a turn ended. Returns False, and changes nothing, when the terminal was relaunched or has started its
    next turn, as it can while a handoff is captured."""
    with db:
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
    with event_log.change(bridge, "agy", key, db=db):
        _agy_show(db, key, state, detail, False)


@command
def agy_answered(db, key, *, bridge):
    """The trust question was answered: show what the hooks reported behind it, a first turn still working or one that
    finished. Ready when they reported nothing."""
    with event_log.change(bridge, "agy", key, db=db):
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
    with event_log.change(bridge, "agy", key, db=db):
        # One statement: without an event log nothing holds the write lock before it.
        if db.execute(f"""UPDATE activity SET state='{State.READY}',detail='Turn interrupted.' WHERE id=?
                AND state IN ('{State.WORKING}','{State.NEEDS_YOU}')
                AND EXISTS (SELECT 1 FROM agy_terminals WHERE id=activity.id AND launch=? AND turns=?)""",
                      (key, launch, turns)).rowcount:
            db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
