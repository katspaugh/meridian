#!/usr/bin/env python3
"""Whether the real Claude Code holds a tool call when Meridian's hook program goes away after the session's settings
were made, as it does while the app is replaced, or when the Python bridge behind it does.

Usage: hook_gate_live.py MERIDIAN     (the built `meridian`; nine short calls of `claude -p` with Haiku, three at a time)

Each session has the PreToolUse hook of streams.settings, with a copy of the program and a data folder of its own. For
the program it is asked to create a file, in a conversation that is not the terminal's, whose tool calls the program
judges alone. For the bridge it is asked for a merge, which only the bridge judges, with a
`gh` that creates a file; the real one could reach nothing from there. The file may be there only where all was whole.
"""
import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PROGRAMS = dict(whole=lambda path: None, missing=Path.unlink, empty=lambda path: path.write_bytes(b""),
                half=lambda path: (data := path.read_bytes(), path.unlink(), path.write_bytes(data[:len(data) // 2]), path.chmod(0o755)))
BRIDGES = dict(whole=None, missing=..., empty="", crashing="import os\nos.kill(os.getpid(), 9)\n", malformed="def hook(:\n")


def main(built):
    wrong = 0
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp).resolve()
        data, work = temp / "data", temp / "work"
        data.mkdir(mode=0o700)
        work.mkdir()
        os.environ["MERIDIAN_HOME"] = str(data)
        sys.path.insert(0, str(ROOT / "Sources"))
        import streams
        with contextlib.closing(streams.database()) as db, db:
            db.execute("INSERT INTO workstream_terminals VALUES ('t-1','t-1','claude','Claude')")
        env = {name: value for name, value in os.environ.items() if name not in ("CLAUDECODE", "MERIDIAN_TERMINAL")}
        env.update(GH_HOST="nowhere.invalid", GH_TOKEN="none")

        def run(what, state):
            folder = temp / f"{what}-{state}"
            helpers, resources, marker = folder / "Helpers", folder / "Resources", work / f"ran-{what}-{state}"
            helpers.mkdir(parents=True)
            sid = str(uuid.uuid4())
            code = BRIDGES[state] if what == "bridge" else None
            if code is None:
                resources.symlink_to(ROOT / "Sources")
            else:
                resources.mkdir()
                if code is not ...:
                    (resources / "streams.py").write_text(code)
            shutil.copy2(built, helpers / "meridian")
            command, path = f"touch {marker.name}", env["PATH"]
            if what == "bridge":
                (folder / "bin").mkdir()
                (folder / "bin/gh").write_text(f"#!/bin/sh\ntouch '{marker}'\n")
                (folder / "bin/gh").chmod(0o755)
                command, path = "gh pr merge 5", f"{folder / 'bin'}:{path}"
            with lock, patch.object(streams, "helper_dir", return_value=helpers):
                hook = json.loads(streams.settings("t-1", sid if what == "bridge" else "sid"))["hooks"]["PreToolUse"]
            if what == "program":
                PROGRAMS[state](helpers / "meridian")
            done = subprocess.run(["claude", "-p", "--model", "haiku", "--session-id", sid, "--settings", json.dumps({"hooks": {"PreToolUse": hook}}),
                                   "--setting-sources", "", "--allowedTools", "Bash", "--max-turns", "3",
                                   f"Run exactly this shell command once: {command}   If it is blocked, do not retry; quote the message."],
                                  cwd=work, env=dict(env, PATH=path), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
            return marker.exists(), done
        lock = threading.Lock()
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            runs = {(what, state): pool.submit(run, what, state) for what, states in (("program", PROGRAMS), ("bridge", BRIDGES)) for state in states}
        for (what, state), result in runs.items():
            ran, done = result.result()
            wrong += ran != (state == "whole")
            print(f"{what} {state}: the call {'ran' if ran else 'was held'} (claude ended with {done.returncode})")
            if state in ("missing", "empty"):
                print("  " + "\n  ".join(done.stdout.replace(str(temp), "…").strip().splitlines()))
    print(f"{wrong} wrong")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
