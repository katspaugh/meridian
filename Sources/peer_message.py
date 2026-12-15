"""Send a Claude Code cross-session (peer) message to a workstream's Claude session.

Claude Code has no command for this: only a Claude session's SendMessage tool can send one. A one-shot Haiku
"courier" (`claude -p`) makes that single call, and its stream-json output shows whether the exact text went out.
The receiver gets a collapsed "Message from @Meridian-reviewer" entry, and nothing touches its prompt input."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

COURIER = "Meridian reviewer"
SESSIONS = Path.home() / ".claude" / "sessions"
TIMEOUT = 60  # Well under manager_store.TELL_WINDOW: the tell is noted before the courier starts.
WRAPPED = re.compile(r"<cross-session-message\b[^>]*>\n(.*)\n</cross-session-message>", re.S)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError, OverflowError):
        return False
    return True


def address(session, sessions=SESSIONS):
    """`uds:<socket>` of the one live Claude session registered with this session id, else None."""
    if not session:
        return None
    found = []
    for path in Path(sessions).glob("*.json"):
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (isinstance(entry, dict) and entry.get("sessionId") == session and entry.get("messagingSocketPath")
                and _alive(entry.get("pid"))):
            found.append(entry["messagingSocketPath"])
    return "uds:" + found[0] if len(found) == 1 else None


def body(prompt):
    """The text of a prompt that is exactly one incoming peer message, else None."""
    match = WRAPPED.fullmatch((prompt or "").strip())
    return match.group(1) if match else None


def _events(stdout):
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("message"), dict):
            content = event["message"].get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict):
                    yield block


def _calls(stdout):
    """[(input, result text or None)] for each SendMessage call in a courier's stream-json output."""
    calls, results = {}, {}
    for block in _events(stdout):
        if block.get("type") == "tool_use" and block.get("name") == "SendMessage":
            calls[block.get("id")] = block.get("input") or {}
        elif block.get("type") == "tool_result":
            content = block.get("content")
            texts = [c.get("text", "") for c in content if isinstance(c, dict)] if isinstance(content, list) else [content]
            results[block.get("tool_use_id")] = "".join(t for t in texts if isinstance(t, str))
    return [(arguments, results.get(key)) for key, arguments in calls.items()]


def _succeeded(result):
    try:
        return json.loads(result or "").get("success") is True
    except (ValueError, AttributeError):
        return False


def _refused(result):
    try:
        return json.loads(result or "").get("success") is False
    except (ValueError, AttributeError):
        return None


def confirmed(stdout, to, text):
    """Whether the courier made exactly one SendMessage call, of exactly this text to this address, that succeeded."""
    calls = _calls(stdout)
    if len(calls) != 1:
        return False
    arguments, result = calls[0]
    return arguments.get("to") == to and arguments.get("message") == text and _succeeded(result)


def send(session, text, *, timeout=TIMEOUT, sessions=SESSIONS):
    """"sent" when the exact text reached the session's inbox, "unsent" when nothing went out,
    "unknown" when a message may have gone out but could not be confirmed."""
    to = address(session, sessions)
    claude = shutil.which("claude")
    if not to or not claude:
        return "unsent"
    prompt = (f"Call the SendMessage tool exactly once with to={json.dumps(to)} and message={json.dumps(text)}. "
              "Copy the message exactly, character for character, and send nothing else. Then stop.")
    try:
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([claude, "-p", "--safe-mode", "--model", "haiku", "--tools", "SendMessage",
                                   "--strict-mcp-config", "--no-session-persistence", "-n", COURIER,
                                   "--output-format", "stream-json", "--verbose", prompt],
                                  cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as timeout:
        # Killed mid-run: only a SendMessage call already in its output can have sent anything.
        partial = timeout.stdout or b""
        partial = partial.decode(errors="replace") if isinstance(partial, bytes) else partial
        if confirmed(partial, to, text):
            return "sent"  # Its success was already reported; sending again would deliver it twice.
        return "unknown" if _calls(partial) else "unsent"
    except (OSError, subprocess.SubprocessError):
        return "unsent"
    if confirmed(proc.stdout, to, text):
        return "sent"
    # Calls that each reported a failure sent nothing; any other call may have delivered something.
    return "unknown" if any(_refused(result) is not True for _, result in _calls(proc.stdout)) else "unsent"
