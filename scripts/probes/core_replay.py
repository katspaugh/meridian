#!/usr/bin/env python3
"""Run the real hook programs of three agents, some at the same time, and replay what they recorded.

Usage: core_replay.py REPLAY    (the release binary: cargo build --release -p meridian-state --bin replay)

Everything happens in a temporary home with made-up texts. Each hook is its own process, as the agents start it:
`streams.py hook`, `agy-hook` and `opencode-event`. Only `bd` is replaced, by a script that knows no workstream and
that lets a terminal go on to its next turn while a finished one is captured. Prints replay's output, which must report
no difference; then the time it takes for 50 MB, made of the same lines for many terminals, which must stay under 5 s;
then what it says when one row was changed by hand. Exits with 1 when any of this is not so.
"""
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

SOURCES = Path(__file__).resolve().parents[2] / "Sources"
SIZE = 50_000_000
LIMIT = 5  # Seconds for SIZE.
AGY_NEXT = "UPDATE agy_terminals SET turns=turns+1 WHERE id='a-1';"
OPENCODE_NEXT = "UPDATE manager_settings SET value='next' WHERE key='opencode_launch:o-1';"
PROJECT = "/made/up"
HANDOFF = "All done.\n\n<!-- meridian-review\nRequest: Made up\nEvidence: None\n-->"
RULE = '\n## Standing rule\n\n<!-- meridian-scope: {"phase": "handoff"} -->\n\nRun the tests.\n'
# Capturing a turn asks bd for the workstream. Once told to, this one moves the terminal on meanwhile.
BD = """#!/bin/sh
for terminal in a-1 o-1; do
    case " $* " in *" $terminal "*)
        if [ -f "{home}/next-$terminal" ]; then
            /usr/bin/sqlite3 -cmd '.timeout 5000' "{home}/data/activity.sqlite" < "{home}/next-$terminal" && rm "{home}/next-$terminal"
        fi;;
    esac
done
echo '[]'
"""


def main(replay):
    replay = str(Path(replay).resolve())
    with tempfile.TemporaryDirectory(prefix="core-replay-") as home, contextlib.ExitStack() as after:
        home = Path(home).resolve()
        # A prompt lists the terminals, which makes this home's empty socket folder in /tmp. Remove that one again.
        sockets = Path("/tmp") / f"meridian-{hashlib.sha256(str(home / 'data').encode()).hexdigest()[:12]}-{os.getuid()}"
        after.callback(lambda: sockets.exists() and sockets.rmdir())
        env = dict(HOME=str(home), MERIDIAN_HOME=str(home / "data"), PATH=f"{home}/bin:/usr/bin:/bin", TMPDIR=str(home))
        (home / "bin").mkdir()
        (home / "bin" / "bd").write_text(BD.format(home=home))
        (home / "bin" / "bd").chmod(0o700)
        bridge = [sys.executable, str(SOURCES / "streams.py")]
        code = (f"import sys; sys.path.insert(0, {str(SOURCES)!r}); import streams; streams.database().close(); "
                f"print(streams.manager_store.rules_path(streams.ROOT, {PROJECT!r}))")
        rules = Path(subprocess.run([sys.executable, "-c", code], env=env, check=True, cwd=home, stdout=subprocess.PIPE,
                                    text=True).stdout.strip())
        rules.parent.mkdir(parents=True, exist_ok=True)
        rules.write_text(RULE)
        (home / "reply.jsonl").write_text(json.dumps(dict(type="PLANNER_RESPONSE", content=HANDOFF)) + "\n")
        path = home / "data" / "activity.sqlite"
        settings = home / ".gemini" / "antigravity-cli" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"trustedWorkspaces": []}))
        with sqlite3.connect(path) as db:
            for key, provider in (("c-1", "claude"), ("a-1", "agy"), ("o-1", "opencode")):
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)", (key, key, provider, provider))
                db.execute("INSERT INTO activity VALUES (?,'s','Ready','Ready.',NULL)", (key,))
            db.execute("INSERT INTO agy_terminals (id,launch,pid,turns,folder) VALUES ('a-1','l',?,0,?)", (os.getpid(), str(home)))
            db.execute("INSERT INTO manager_settings VALUES ('opencode_launch:o-1','l')")
            db.executemany("INSERT INTO manager_settings VALUES (?,?)", [("project:" + key, PROJECT) for key in ("a-1", "c-1")])

        def run(args, event, **extra):
            done = subprocess.run(bridge + args, input=json.dumps(event), env=dict(env, **extra), cwd=home,
                                  capture_output=True, text=True)
            return done.returncode

        def claude(name, **event):
            return run(["hook", "c-1", "s"], dict(event, hook_event_name=name, session_id="s"))

        def agy(name, launch="l", **event):
            return run(["agy-hook"], dict(event, hookEventName=name, conversationId="s"),
                       MERIDIAN_TERMINAL="a-1", MERIDIAN_AGY_LAUNCH=launch)

        def opencode(state, detail, launch="l", **more):
            return run(["opencode-event", "o-1", "s", launch], dict(more, state=state, detail=detail))

        def next_turn(terminal, change):
            (home / f"next-{terminal}").write_text(change)
            return 0

        def claude_turn():
            codes = [claude("SessionStart"), claude("UserPromptSubmit")]
            # Parallel tool calls: the hooks run at the same time and write the same rows.
            for name in ("PreToolUse", "PostToolUse"):
                with concurrent.futures.ThreadPoolExecutor(3) as pool:
                    codes += pool.map(lambda n: claude(name, tool_name="Read", tool_input=dict(file_path=f"/x/{n}.md"),
                                                       **(dict(agent_id="a1", agent_type="Explore") if n == 2 else {})), range(3))
            codes += [claude("PermissionRequest", tool_name="Bash", tool_input=dict(command="make")),
                      claude("Notification", notification_type="permission_prompt", message="Allow?"),
                      claude("PostToolUse", tool_name="Bash", tool_input=dict(command="make")),
                      claude("SubagentStop", agent_id="a1", last_assistant_message="Found."),
                      claude("Stop", last_assistant_message=HANDOFF),  # Sent back once, with the project's handoff rule.
                      claude("Stop", last_assistant_message="All done. " + "é" * 5000), claude("StopFailure", error_details="Overloaded.")]
            return codes

        def agy_turn():
            codes = [agy("SessionStart"), agy("PreInvocation", invocationNum=0)]
            settings.write_text(json.dumps({"trustedWorkspaces": [str(home)]}))  # The owner answers the trust question.
            call = dict(toolCall=dict(name="run_command", args=dict(toolSummary="Run the tests")))
            return codes + [agy("PreToolUse", **call), agy("PostToolUse", **call), agy("PreInvocation", invocationNum=1),
                            agy("Stop", rootConversationId="other"), agy("PostToolUse", launch="another"),
                            agy("Stop", transcriptPath=str(home / "reply.jsonl")), next_turn("a-1", AGY_NEXT), agy("Stop"),
                            agy("Stop"), agy("Stop", terminationReason="ERROR", error="Quota.")]

        def opencode_turn():
            return [opencode("Working", "Busy."), opencode("Needs you", "No quota.", failed=True),
                    opencode("Working", "Busy."), opencode("Ready", "Not ours.", launch="another"),
                    opencode("Review", "All done."), opencode("Working", "Busy."),
                    next_turn("o-1", OPENCODE_NEXT), opencode("Review", "All done.")]

        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            codes = [job.result() for job in [pool.submit(turn) for turn in (claude_turn, agy_turn, opencode_turn)]]
        print("Exit codes of the hooks:", codes, flush=True)
        log, = (home / "data" / "events").iterdir()
        wrong = [f"exit codes {codes}"] if any(any(turn) for turn in codes) else []
        lines = log.read_text()
        # What each note of the recorder was written for, by the hooks above.
        found = [json.loads(line) for line in lines.splitlines()]
        notes = {f"{line['provider']} {note}" for line in found for note in (
            f"skipped {line.get('skipped')}", "untrusted" if line.get("untrusted") else "",
            "sent back" if "handoff rules" in str((line.get("decision") or {}).get("detail")) else "")}
        for note in ("agy untrusted", "agy skipped event", "agy skipped turn", "agy sent back", "claude sent back",
                     "opencode skipped event", "opencode skipped turn"):
            print(f"{note:24}{'recorded' if note in notes else 'MISSING'}")
            wrong += [] if note in notes else [f"no line with {note}"]

        def replayed(path, shown):
            start = time.monotonic()
            done = subprocess.run([replay, str(path)], stdout=subprocess.PIPE, text=True)
            seconds = time.monotonic() - start
            print(*done.stdout.splitlines()[shown:], f"exit {done.returncode}", sep="\n", flush=True)
            return done, seconds
        if replayed(log, 0)[0].returncode:
            wrong.append("a difference")

        for name, kept in (("the same lines", lines), ("only the short ones", "".join(
                line for line in lines.splitlines(True) if len(line) < 2000))):
            big, copies = home / "big.jsonl", SIZE // len(kept) + 1
            with big.open("w") as file:
                for number in range(copies):
                    file.write(kept.replace('"terminal":"', f'"terminal":"{number}-'))
            print(f"\nload {os.getloadavg()[0]:.0f}, {big.stat().st_size / 1e6:.1f} MB, {name}: {copies * len(kept.splitlines())}")
            for _ in range(3):
                done, seconds = replayed(big, -1)
                print(f"replay took {seconds:.2f} s")
                if seconds > LIMIT:
                    wrong.append(f"{seconds:.2f} s for {name}")
                # Leaving a line out leaves out what it changed, so only the whole log must be without a difference.
                if done.returncode and kept is lines:
                    wrong.append("a difference in the big file")

        print("\nAfter a row was changed by hand:", flush=True)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE activity SET state='Offline' WHERE id='o-1'")
            db.execute("UPDATE manager_settings SET value='l' WHERE key='opencode_launch:o-1'")
        opencode("Working", "Busy.")
        done, _ = replayed(log, -2)
        expected = f"{log.name}:{len(found) + 1} o-1 Working: unrecorded state"
        if done.returncode != 1 or done.stdout.splitlines()[-2] != expected:
            wrong.append(f"not reported: {expected}")
        print("\nWrong: " + "; ".join(wrong) if wrong else "\nAll as expected.")
        return bool(wrong)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
