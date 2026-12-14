"""Run the Antigravity CLI (agy) in a workstream terminal and follow it through its lifecycle hooks.

agy reads hooks only from its customization roots. Meridian adds one entry, "meridian", to the global
~/.gemini/config/hooks.json. Its command does nothing unless the agy process was started by Meridian,
which passes the bridge and a launch token in the environment.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import uuid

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


def interrupted(transcript):
    """agy runs no Stop hook when the owner cancels a turn; its transcript ends with a canceled step."""
    found = steps(transcript)
    return bool(found) and found[-1].get("status") == "CANCELED"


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


def outcome(event, reply):
    """The state and detail an agy Stop leaves the terminal in."""
    reason = str(event.get("terminationReason") or "")
    if reason == "USER_CANCELED":
        return "Ready", "Turn interrupted."
    if reason in ("ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED"):
        error = str(event.get("error") or "").strip()
        return "Needs you", error or f"Antigravity stopped: {reason.replace('_', ' ').lower()}."
    return "Review", reply or "Antigravity finished its turn."


CANCELED = "Cancelling in-progress response for conversation "


def cancellations(log, offset):
    """Conversations agy's log says were canceled after `offset`, and the offset to read from next.
    A turn canceled before the model's first step leaves no trace in the transcript, only in this log."""
    try:
        with open(log, "rb") as file:
            file.seek(offset)
            data = file.read()
    except OSError:
        return set(), offset
    complete = data.rfind(b"\n") + 1
    found = set()
    for line in data[:complete].decode(errors="replace").splitlines():
        words = line.split(CANCELED, 1)[1].split() if CANCELED in line else []
        if words:
            found.add(words[0])
    return found, offset + complete


def run(key, db, bridge_python, bridge_path, prompt=None, logs=None):
    """Start agy for one terminal and correct the state its hooks cannot report."""
    launch = uuid.uuid4().hex
    row = db.execute("SELECT session,transcript FROM activity WHERE id=?", (key,)).fetchone()
    # Resume only a conversation agy saved; a new terminal or a lost transcript starts afresh.
    conversation = row[0] if row and row[0] and row[1] and Path(row[1]).is_file() else None
    db.execute("INSERT OR REPLACE INTO agy_terminals VALUES (?,?,NULL,0)", (key, launch))
    db.execute("UPDATE activity SET state='Ready',detail='Antigravity is ready for a prompt.' WHERE id=?", (key,))
    db.commit()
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
            offset, seen = watch(db, key, launch, log, offset, seen)
    finally:
        if agent.poll() is None:
            agent.terminate()
        agent.wait()
    return agent.returncode


def watch(db, key, launch, log, offset, seen):
    """Mark a turn the owner canceled. Returns the log offset and transcript version read so far."""
    canceled, offset = cancellations(log, offset) if log else (set(), offset)
    state = db.execute("SELECT a.state,a.transcript,a.session FROM activity a JOIN agy_terminals l ON l.id=a.id "
                       "WHERE a.id=? AND l.launch=?", (key, launch)).fetchone()
    if not state:
        return offset, seen
    try:
        stamp = os.stat(state[1]).st_mtime_ns if state[1] else None
    except OSError:
        stamp = None
    # A held command waits as Needs you; canceling its prompt cancels the turn too.
    if state[0] not in ("Working", "Needs you"):
        return offset, stamp
    # Each transcript version is judged once: a canceled step a later turn has not yet followed is old news.
    interrupt = state[2] in canceled or (stamp is not None and stamp != seen and interrupted(state[1]))
    if interrupt:
        db.execute("UPDATE activity SET state='Ready',detail='Turn interrupted.' "
                   "WHERE id=? AND state IN ('Working','Needs you')", (key,))
        db.execute("DELETE FROM manager_tools WHERE terminal=?", (key,))
        db.commit()
    return offset, stamp
