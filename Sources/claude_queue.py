"""Whether Claude has taken the prompts that came while its turn ran. No event says so, but its transcript has a line for each
prompt that enters its queue or leaves it. That format is not documented (`scripts/probes/claude_queued.py` checks it with the
real CLI), so whatever is not understood here leaves the answer open, and the terminal then goes on saying Working.

The hook of an Interrupt reads the file, and only while a prompt is noted. The event then carries numbers and times, and no text:
`since`, the time of the note's first prompt; `entered`, how many typed texts have entered the queue since, and `last`, when the
last of them did; `waiting`, how many entries, of any kind, have not left it; `left`, when an entry last began a turn since, else
null, whatever has become of others after that. What began one before the note's first prompt came is left out: that prompt came
in a turn, so the turn was running already.
`meridian hook` does the same (core/crates/cli/src/queue.rs)."""
from datetime import datetime
import json
import math
import os
import stat
import time

# A hook has one second for the core, and the Interrupt is to show at once. A transcript of 100 MB takes 0.05 s.
SECONDS, LIMIT = 0.25, 256_000_000
LEAVES = ("remove", "dequeue", "popAll")  # Taken into the turn, a turn of its own, back to the owner. A line each.


def notice(text):
    """Whether Claude's own message about a background task came as a prompt. Its event comes when Claude takes it."""
    return isinstance(text, str) and text.startswith("<task-notification>")


def note(value):
    """The time of the first prompt noted, how many are, and the time of the newest. None for an older version's note."""
    try:
        since, count, newest = value.split(" ")
        since, count, newest = float(since), int(count), float(newest)
    except (AttributeError, ValueError):
        return None
    return (since, count, newest) if math.isfinite(since + newest) and count > 0 else None


def noted(value, at):
    """The note `value` with a prompt more."""
    if value is None:
        return f"{at!r} 1 {at!r}"
    found = note(value)
    return f"{min(found[0], at)!r} {found[1] + 1} {max(found[2], at)!r}" if found else value


def read(path, since, until):
    """What the transcript says about the queue up to the Interrupt at `until`. None when it leaves any doubt."""
    end = time.monotonic() + SECONDS
    size, entered, last, waiting, left = 0, 0, None, 0, None
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as file:
            found = os.fstat(file.fileno())
            if not stat.S_ISREG(found.st_mode) or found.st_size > LIMIT:
                return None
            for line in iter(lambda: file.readline(LIMIT + 1 - size), b""):
                size += len(line)
                if size > LIMIT or time.monotonic() > end or not line.endswith(b"\n"):
                    return None
                if b'"queue-operation"' not in line:
                    continue
                entry = json.loads(line)
                if entry["type"] != "queue-operation":
                    continue
                at = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
                if at > until:
                    continue
                if entry["operation"] == "enqueue":
                    waiting += 1
                    if at >= since and not notice(entry.get("content")):
                        entered, last = entered + 1, at
                elif entry["operation"] in LEAVES:
                    waiting -= 1
                    if entry["operation"] == "dequeue" and at >= since:
                        left = at
                else:
                    return None
                if waiting < 0:  # One that has entered was not seen, so 0 would not mean that none waits.
                    return None
            if time.monotonic() > end:
                return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
    return dict(since=since, entered=entered, last=last, waiting=waiting, left=left)


def taken(value, queue, tool, at):
    """Whether nothing waits after the Interrupt at `at`. `value`: the note; `queue`: what the event carries; `tool`: when the
    newest tool of the turn began, also one that has ended, None when the turn has had none since its last prompt came. An entry
    that began a turn may have done so because of this very Interrupt, unless that tool began between the two. A prompt enters the
    queue after its event, so when the last text to enter is older than the newest prompt's, that prompt is still on its way, and
    a command of the owner's own (`!ls` or `/clear`, for which no event comes) was counted in its place."""
    found = note(value)
    try:
        since, entered, last, waiting, left = (queue[name] for name in ("since", "entered", "last", "waiting", "left"))
        return (found is not None and since == found[0] and entered >= found[1] and last >= found[2] and waiting == 0
                and (left is None or tool is not None and left < tool <= at))
    except (KeyError, TypeError):
        return False
