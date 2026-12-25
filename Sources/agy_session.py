"""Run the Antigravity CLI (agy) in a workstream terminal and follow it through its lifecycle hooks.

agy reads hooks only from its customization roots. Meridian adds one entry, "meridian", to the global
~/.gemini/config/hooks.json. Its command does nothing unless the agy process was started by Meridian,
which passes the bridge and a launch token in the environment.
"""
from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import time
import uuid

import event_log
from generated_states import State
import scoped_rules
import workstream_log as trace

HOOK_NAME = "meridian"
# Constant, so the entry never changes when Meridian moves or updates. Outside Meridian it reads the
# event and answers with the empty result that every agy hook accepts.
GUARD = ('if [ -n "$MERIDIAN_AGY_BRIDGE" ] && [ -x "$MERIDIAN_AGY_PYTHON" ]; then '
         'exec "$MERIDIAN_AGY_PYTHON" "$MERIDIAN_AGY_BRIDGE" agy-hook; '
         "else cat >/dev/null; echo '{}'; fi")
# Stop may capture a review handoff, which snapshots the change with git.
TIMEOUTS = {"SessionStart": 30, "PreInvocation": 60, "PreToolUse": 30, "PostToolUse": 30, "Stop": 300}
ENVIRONMENT = ("MERIDIAN_AGY_PYTHON", "MERIDIAN_AGY_BRIDGE", "MERIDIAN_AGY_LAUNCH")
TAIL = 512 * 1024
# A final reply is read whole, however long, up to this size.
LONGEST = 64 * 1024 * 1024


# agy asks once per folder whether to trust it; until then the terminal shows that prompt, not a prompt box.
TRUST = "Antigravity asks whether to trust this folder. Answer in its terminal."


def settings_file():
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def trusted(folder, path=None):
    """Whether agy trusts `folder`. Trust is per folder: a trusted parent does not cover its subfolders."""
    try:
        listed = json.loads(Path(path or settings_file()).read_text()).get("trustedWorkspaces") or []
    except (OSError, ValueError, AttributeError):
        return False
    target = os.path.realpath(folder)
    return any(isinstance(item, str) and os.path.realpath(item) == target for item in listed)


def hooks_file():
    return Path.home() / ".gemini" / "config" / "hooks.json"


def hook_entry():
    entry = {}
    for event, timeout in TIMEOUTS.items():
        handler = {"type": "command", "command": GUARD, "timeout": timeout}
        # Tool events group their handlers under a matcher; the others list them directly.
        entry[event] = [{"matcher": "*", "hooks": [handler]}] if event.endswith("ToolUse") else [handler]
    return entry


def install_hooks(path=None):
    """Add or refresh Meridian's entry, keeping every other hook. Returns True when the file changed."""
    # A dotfile manager may link the file; write through the link so it stays one.
    path = Path(os.path.realpath(path or hooks_file()))
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as error:
        raise ValueError(f"Cannot read {path}: {error.strerror or error}") from None
    try:
        hooks = json.loads(text) if text.strip() else {}
    except ValueError:
        hooks = None
    if not isinstance(hooks, dict):
        raise ValueError(f"Antigravity's hook settings in {path} are not a JSON object. Fix the file, then start the "
                         "terminal again.")
    entry = hook_entry()
    if hooks.get(HOOK_NAME) == entry:
        return False
    hooks[HOOK_NAME] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    # Write beside the file and swap it in, so agy never reads a half-written file.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".hooks-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(hooks, file, indent=2)
            file.write("\n")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    trace.record("installed Antigravity hooks")
    return True


def initialize(db):
    # The agy process that currently owns each terminal: its launch token, its process ID, and how many turns
    # it started. agy runs hooks as its own children, so an agy run nested inside it, which inherits the
    # token, is told apart by its process.
    db.execute("CREATE TABLE IF NOT EXISTS agy_terminals (id TEXT PRIMARY KEY, launch TEXT NOT NULL, pid INTEGER, "
               "turns INTEGER NOT NULL DEFAULT 0)")
    # The folder agy runs in, for its trust question; when the current turn started, to date cancellations; and the
    # state the hooks reported while agy's trust question was open, shown once it is answered.
    have = {row[1] for row in db.execute("PRAGMA table_info(agy_terminals)")}
    for column, kind in (("folder", "TEXT"), ("started", "REAL"), ("parked", "TEXT")):
        if column not in have:
            try:
                db.execute(f"ALTER TABLE agy_terminals ADD COLUMN {column} {kind}")
            except sqlite3.OperationalError as error:
                if "duplicate column" not in str(error):
                    raise  # Only another bridge adding it first is expected.


def process_folder(pid):
    """The working directory of a running process, or None."""
    try:
        found = subprocess.run(["/usr/sbin/lsof", "-a", "-d", "cwd", "-Fn", "-p", str(pid)], capture_output=True,
                               text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return next((line[1:] for line in found.stdout.splitlines() if line.startswith("n/")), None)


def may_type(db, key):
    """Whether Meridian may type into an agy terminal: only once agy trusts its folder."""
    row = db.execute("SELECT folder,pid FROM agy_terminals WHERE id=?", (key,)).fetchone()
    if not row:
        return False
    folder = row[0]
    if not folder:
        # A terminal started before Meridian recorded its folder: read it from its running agy process, once.
        folder = process_folder(row[1]) if row[1] else None
        if not folder:
            return True  # Nothing to check against, as before folders were recorded.
        db.execute("UPDATE agy_terminals SET folder=? WHERE id=? AND folder IS NULL", (folder, key))
    return trusted(folder)


READY = (State.READY, "Antigravity is ready for a prompt.")


def show(db, key, state, detail, session=None):
    """Show a hook's state, or, while agy's trust question is open, keep the question showing and remember the
    state for when it is answered. `session`, when given, limits the change to that conversation."""
    if not may_type(db, key):
        event_log.noted(untrusted=True)
        db.execute("UPDATE agy_terminals SET parked=? WHERE id=?", (json.dumps([state, str(detail)]), key))
        db.execute(f"UPDATE activity SET state='{State.NEEDS_YOU}',detail=? WHERE id=?", (TRUST, key))
    elif session is None:
        db.execute("UPDATE activity SET state=?,detail=? WHERE id=?", (state, str(detail), key))
    else:
        db.execute("UPDATE activity SET state=?,detail=? WHERE id=? AND session=?", (state, str(detail), key, session))


def unpark(db, key):
    """The state remembered behind the trust question, cleared; Ready when there is none."""
    row = db.execute("SELECT parked FROM agy_terminals WHERE id=?", (key,)).fetchone()
    db.execute("UPDATE agy_terminals SET parked=NULL WHERE id=?", (key,))
    try:
        state, detail = json.loads(row[0])
        return (state, detail) if isinstance(state, str) and isinstance(detail, str) else READY
    except (TypeError, ValueError):
        return READY


def command(conversation=None, prompt=None):
    args = ["agy"]
    if conversation:
        args += ["--conversation", conversation]
    elif prompt:
        args += ["-i", prompt]
    return args


def steps(transcript):
    """The last steps of an agy transcript_full.jsonl, oldest first, each one complete."""
    try:
        with open(transcript, "rb") as file:
            position = os.fstat(file.fileno()).st_size
            data = b""
            # Read back until the last record starts inside the data, so a long final reply stays whole.
            while position > 0 and len(data) < LONGEST:
                size = min(TAIL, position)
                position -= size
                file.seek(position)
                data = file.read(size) + data
                if len(data) >= TAIL and b"\n" in data.rstrip(b"\n"):
                    break
    except (OSError, TypeError):
        return []
    lines = data.splitlines()
    if position > 0:
        lines = lines[1:]  # Starts mid-record.
    found = []
    for line in lines:
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if isinstance(step, dict):
            found.append(step)
    return found


def last_reply(transcript):
    """The model's final text in the current turn: the newest planner response with content."""
    for step in reversed(steps(transcript)):
        if step.get("type") == "USER_INPUT":
            break
        content = step.get("content")
        if step.get("type") == "PLANNER_RESPONSE" and isinstance(content, str) and content.strip():
            return content.strip()
    return ""


def turn_marker(launch, turn):
    """A line Meridian adds to the guidance it injects at the start of each turn, naming that turn. agy keeps the
    injected message as a step in the transcript, so later steps can be told apart by turn. The launch token is new
    for every agy process; only a digest of it reaches the model. The brackets keep turn 1 from matching turn 10."""
    return f"[Meridian turn {hashlib.sha256(str(launch).encode()).hexdigest()[:12]}.{turn}]"


def injected_index(transcript, marker, chunk=TAIL):
    """The step number of the system message carrying `marker`, read back from the end of the transcript; None
    until agy has written it. A reply that quotes the marker is not that message, so the search goes on past it."""
    needle = marker.encode()
    try:
        with open(transcript, "rb") as file:
            position, rest = os.fstat(file.fileno()).st_size, b""
            while position > 0:
                size = min(chunk, position)
                position -= size
                file.seek(position)
                data = file.read(size) + rest
                lines = data.split(b"\n")
                # The first piece may start mid-record: keep it for the next read, unless the file starts there.
                rest, lines = (b"", lines) if position == 0 else (lines[0], lines[1:])
                for line in reversed(lines):
                    if needle not in line:
                        continue
                    try:
                        step = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(step, dict) and step.get("type") == "SYSTEM_MESSAGE" \
                            and isinstance(step.get("step_index"), int):
                        return step["step_index"]
    except (OSError, TypeError):
        return None
    return None


def canceled_in_turn(transcript, marker):
    """agy runs no Stop hook when the owner cancels a turn; its transcript ends with a canceled step. Whether that
    step belongs to the turn `marker` names: agy numbers steps in order, so it must come after the system message
    carrying the marker. A canceled step from an earlier turn, written late or left in a resumed conversation,
    has a lower number; before the marker is written, nothing counts."""
    found = steps(transcript)
    if not found or found[-1].get("status") != "CANCELED" or not isinstance(found[-1].get("step_index"), int):
        return False
    mark = injected_index(transcript, marker)
    return mark is not None and found[-1]["step_index"] > mark


# Tools that run a command or type into one, such as run_command and send_command_input.
RUNS = ("command", "terminal", "shell", "exec")


def tool_command(event):
    """Everything a command-running tool call passes, for the Linear key gate; empty for other tools."""
    call = event.get("toolCall") or {}
    if not any(word in str(call.get("name") or "").lower() for word in RUNS):
        return ""
    found = []

    def collect(value):
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
    collect(call.get("args"))
    return "\n".join(found)


def tool_phrase(event):
    call = event.get("toolCall") or {}
    name = str(call.get("name") or "a tool")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    phrase = str(args.get("toolSummary") or "") or {"run_command": "Running a command", "view_file": "Reading files",
                                                     "grep_search": "Searching code"}.get(name, "Using " + name)
    return " ".join(phrase.split())[:100]


def inject(text):
    """The PreInvocation result that adds a system message before the next model call."""
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def queue_rules(root, db, key, event):
    """Remember the scoped rules a tool call triggers. agy's tool hooks cannot add context, and refuse unknown
    fields, so PreInvocation adds them before the next model call."""
    try:
        scoped_rules.tool_rules(root, db, key, event["conversationId"], (event.get("toolCall") or {}).get("args"),
                                [event.get("cwd"), *(event.get("workspacePaths") or [])], queue=True)
    except Exception as error:
        trace.record(f"scoped rules failed type={type(error).__name__}")


def queued_rules(root, db, key, conversation):
    """What queue_rules remembered. After a failure it is still remembered, and the model call goes on without it."""
    try:
        return scoped_rules.queued_rules(root, db, key, conversation)
    except Exception as error:
        trace.record(f"scoped rules failed type={type(error).__name__}")
        return ""


def outcome(event, reply):
    """The state and detail an agy Stop leaves the terminal in."""
    reason = str(event.get("terminationReason") or "")
    if reason == "USER_CANCELED":
        return State.READY, "Turn interrupted."
    if reason in ("ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED"):
        error = str(event.get("error") or "").strip()
        return State.NEEDS_YOU, error or f"Antigravity stopped: {reason.replace('_', ' ').lower()}."
    return State.REVIEW, reply or "Antigravity finished its turn."


CANCELED = "Cancelling in-progress response for conversation "


def logged_at(line, now=None):
    """The Unix time of an agy log line ("I1214 20:27:19.164561 ..."), in local time; None if it has none."""
    found = re.match(r"[IWEF](\d\d)(\d\d) (\d\d):(\d\d):(\d\d)\.(\d{1,6})", line)
    if not found:
        return None
    month, day, hour, minute, second, fraction = (int(x) for x in found.groups())
    now = now or time.time()
    try:
        stamp = datetime(time.localtime(now).tm_year, month, day, hour, minute, second).timestamp()
    except ValueError:
        return None
    if stamp > now + 86400:  # December's lines read in January.
        stamp = datetime(time.localtime(now).tm_year - 1, month, day, hour, minute, second).timestamp()
    return stamp + int(found.group(6).ljust(6, "0")) / 1e6


def cancellations(log, offset):
    """When agy's log says each conversation was last canceled after `offset`, and the offset to read from next.
    A turn canceled before the model's first step leaves no trace in the transcript, only in this log."""
    try:
        with open(log, "rb") as file:
            file.seek(offset)
            data = file.read()
    except OSError:
        return {}, offset
    complete = data.rfind(b"\n") + 1
    found = {}
    for line in data[:complete].decode(errors="replace").splitlines():
        words = line.split(CANCELED, 1)[1].split() if CANCELED in line else []
        if words:
            found[words[0]] = logged_at(line) or 0.0
    return found, offset + complete


def run(key, db, bridge_python, bridge_path, prompt=None, logs=None, *, bridge):
    """Start agy for one terminal and correct the state its hooks cannot report."""
    launch = uuid.uuid4().hex
    row = db.execute("SELECT session,transcript FROM activity WHERE id=?", (key,)).fetchone()
    # Resume only a conversation agy saved; a new terminal or a lost transcript starts afresh.
    conversation = row[0] if row and row[0] and row[1] and Path(row[1]).is_file() else None
    folder = os.getcwd()
    with event_log.change(bridge, "agy", key, db=db):
        db.execute("INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder,started,parked) "
                   "VALUES (?,?,NULL,0,?,NULL,NULL)", (key, launch, folder))
        # Text typed into the trust prompt would answer it, so the terminal takes no prompts until it is trusted.
        show(db, key, *READY)
    env = dict(os.environ, MERIDIAN_AGY_PYTHON=bridge_python, MERIDIAN_AGY_BRIDGE=bridge_path, MERIDIAN_AGY_LAUNCH=launch)
    args = command(conversation, None if conversation else prompt)
    log = None
    if logs:
        # One log per terminal, started afresh with each process, so only this agy's cancellations are read.
        Path(logs).mkdir(mode=0o700, parents=True, exist_ok=True)
        log = Path(logs) / (key + ".log")
        log.write_bytes(b"")
        args[1:1] = ["--log-file", str(log)]

    def shutdown(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGHUP, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    trace.record("starting Antigravity CLI")
    agent = subprocess.Popen(args, env=env)
    db.execute("UPDATE agy_terminals SET pid=? WHERE id=? AND launch=?", (agent.pid, key, launch))
    db.commit()
    try:
        offset, seen = 0, None
        while agent.poll() is None:
            time.sleep(0.5)
            offset, seen = watch(db, key, launch, log, offset, seen, bridge=bridge)
    finally:
        if agent.poll() is None:
            agent.terminate()
        agent.wait()
    return agent.returncode


def watch(db, key, launch, log, offset, seen, *, bridge):
    """Mark a turn the owner canceled, and show the hooks' state once agy's trust question is answered. Returns the
    log offset and transcript version read so far."""
    # agy writes its log from start-up; until it can be read, the transcript is all there is.
    log = log if log and os.access(log, os.R_OK) else None
    canceled, offset = cancellations(log, offset) if log else ({}, offset)
    state = db.execute("SELECT a.state,a.transcript,a.session,a.detail,l.turns,l.started FROM activity a "
                       "JOIN agy_terminals l ON l.id=a.id WHERE a.id=? AND l.launch=?", (key, launch)).fetchone()
    if not state:
        return offset, seen
    if state[:4:3] == (State.NEEDS_YOU, TRUST):
        # A resumed conversation runs no SessionStart hook, so the answer is read from agy's settings.
        if may_type(db, key):
            # What the hooks reported behind the question: a first turn still working, or one that finished.
            with event_log.change(bridge, "agy", key, db=db):
                db.execute(f"UPDATE activity SET state=?,detail=? WHERE id=? AND state='{State.NEEDS_YOU}' AND detail=?",
                           (*unpark(db, key), key, TRUST))
        db.commit()
        return offset, seen
    if state[0] in (State.READY, State.REVIEW) and not may_type(db, key):
        # The owner removed the folder from agy's trusted list, or no hook has run since agy started.
        with event_log.change(bridge, "agy", key, db=db):
            show(db, key, state[0], state[3])
        return offset, seen
    try:
        stamp = os.stat(state[1]).st_mtime_ns if state[1] else None
    except OSError:
        stamp = None
    # A held command waits as Needs you; canceling its prompt cancels the turn too.
    if state[0] not in (State.WORKING, State.NEEDS_YOU):
        return offset, stamp
    if log:
        # agy logs every cancel, with its time: only one after the current turn started counts, so a cancel read
        # late never ends the turn the owner started next. The transcript is not read here: agy can write the
        # previous turn's canceled step after the next turn has started.
        interrupt = state[2] in canceled and canceled[state[2]] >= (state[5] or 0)
    else:
        # Without a log, each transcript version is judged once, and only a step canceled in this turn counts.
        interrupt = stamp is not None and stamp != seen and canceled_in_turn(state[1], turn_marker(launch, state[4]))
    if interrupt:
        # Only while the same process is still on the same turn.
        with event_log.change(bridge, "agy", key, db=db):
            marked = db.execute(f"UPDATE activity SET state='{State.READY}',detail='Turn interrupted.' WHERE id=? "
                                f"AND state IN ('{State.WORKING}','{State.NEEDS_YOU}') AND EXISTS "
                                "(SELECT 1 FROM agy_terminals WHERE id=? AND launch=? AND turns=?)",
                                (key, key, launch, state[4]))
            if marked.rowcount:
                db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
    return offset, stamp
