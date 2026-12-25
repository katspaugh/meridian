#!/usr/bin/env python3
"""Shows that the event log explains what a prompt's notification finds while Meridian reviews the prompt.

Usage: scripts/probes/reviewing_line.py REPLAY [SOURCES]     (REPLAY: core/target/debug/replay; SOURCES: another version's)
The real Claude hooks run in a temporary home with the Manager's model replaced. For each answer it may give, the
notification comes while it thinks, as it does in a session. `replay` then compares every line of the log. Before the line
"Meridian is reviewing…" was an event of its own, it found rows there that no line had written.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SESSION, KEY = "s", "t-1"


def main(replay, sources=Path(__file__).resolve().parents[2] / "Sources"):
    replay, sources = Path(replay).resolve(), Path(sources).resolve()
    with tempfile.TemporaryDirectory(prefix="reviewing-line-") as home:
        os.environ.clear()
        os.environ.update(HOME=home, MERIDIAN_HOME=home + "/data", PATH="/usr/bin:/bin", TMPDIR=home)
        sys.path.insert(0, str(sources))
        import streams
        streams.streams = lambda **_: []
        streams.checkpoints.boundary = lambda *_: None
        streams.agent_context = lambda *_, **__: "Guide."
        streams._capture_handoff = lambda key, session, detail, current: ("Review", detail)

        def send(name, **event):
            event.update(session_id=SESSION, hook_event_name=name)
            sys.stdin = io.StringIO(json.dumps(event))
            with contextlib.redirect_stdout(io.StringIO()):
                streams.hook(KEY, SESSION)
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')", (KEY, KEY))
            db.execute("INSERT INTO activity VALUES (?,?,'Ready','Opening Claude Code.',NULL)", (KEY, SESSION))
            streams.manager_store.set_setting(db, "bot_paused:manager", "0")
        ask = dict(verdict="ask", ask=dict(summary="Which?", options=["A", "B"], recommendation="A"))
        tool, plan = dict(tool_name="Bash", permission_mode="auto"), dict(tool_name="ExitPlanMode", tool_input=dict(plan="Go."))
        reviews = 0
        for name, event, answers in (
                ("PermissionRequest", tool, (None, ask, dict(verdict="allow", summary="Fine."), dict(verdict="deny", summary="No."))),
                ("PermissionDenied", tool, (None, dict(verdict="approve", summary="Fine."), dict(verdict="uphold", summary="No."))),
                ("PreToolUse", plan, (None, dict(verdict="approve", summary="Good."))),
                ("Stop", dict(last_assistant_message="Done."), (None, ask, dict(verdict="stop", summary="Done.")))):
            for answer in answers:
                def consult(*_, **__):
                    nonlocal reviews
                    reviews += 1
                    send("Notification", notification_type="permission_prompt", message="Claude needs your permission.")
                    return answer
                streams.manager.brain.consult = consult
                send("UserPromptSubmit", prompt="Go")
                send(name, **event)
        files = sorted(str(path) for path in Path(home, "data/events").glob("*.jsonl"))
        print(f"{reviews} reviews, each with a notification meanwhile", flush=True)
        return subprocess.run([str(replay), *files]).returncode


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
