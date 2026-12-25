#!/usr/bin/env python3
"""Whether the real Claude Code holds a tool call when Meridian's hook program goes away after the session's settings
were made, as it does while the app is replaced.

Usage: hook_gate_live.py MERIDIAN     (the built `meridian`; it makes four short calls of `claude -p` with Haiku)

Each session has the PreToolUse hook of streams.settings, with a copy of the program and a data folder of its own, and
is asked to create a file. The file may be there only where the program was whole.
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
STATES = dict(whole=lambda path: None, missing=Path.unlink, empty=lambda path: path.write_bytes(b""),
              half=lambda path: (data := path.read_bytes(), path.unlink(), path.write_bytes(data[:len(data) // 2]), path.chmod(0o755)))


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
        for state, change in STATES.items():
            helpers = temp / state / "Helpers"
            helpers.mkdir(parents=True)
            (temp / state / "Resources").symlink_to(ROOT / "Sources")
            shutil.copy2(built, helpers / "meridian")
            with patch.object(streams, "helper_dir", return_value=helpers):
                hooks = json.loads(streams.settings("t-1", "sid"))["hooks"]
            change(helpers / "meridian")
            settings = json.dumps({"hooks": {"PreToolUse": hooks["PreToolUse"]}})
            done = subprocess.run(["claude", "-p", "--model", "haiku", "--settings", settings, "--setting-sources", "",
                                   "--allowedTools", "Bash", "--max-turns", "3",
                                   f"Run exactly this shell command once: touch ran-{state}   If it is blocked, do not retry; quote the message."],
                                  cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
            ran = (work / f"ran-{state}").exists()
            wrong += ran != (state == "whole")
            print(f"{state}: the call {'ran' if ran else 'was held'} (claude ended with {done.returncode})")
            if state == "missing":
                print("  " + "\n  ".join(done.stdout.replace(str(temp), "…").strip().splitlines()))
    print(f"{wrong} wrong")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
