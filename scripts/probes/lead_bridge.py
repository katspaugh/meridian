#!/usr/bin/env python3
"""Lead's ledger through the real bridge and the real bd, on an empty scratch home that is removed afterwards.

Usage: lead_bridge.py [STREAMS_PY]
Prints what manager-state returns for a build, a question and a sub-workstream, which tables a second, unchanged call
wrote to, and what lead-holder answers a caller that is not the app.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

STREAMS = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parents[2] / "Sources" / "streams.py").resolve()


def main(home):
    # Nothing of the caller's Meridian: this may run in one of its terminals.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN", "MUXTEROID", "BEADS", "BD_"))}
    env.update(MERIDIAN_HOME=str(home), PATH="/Applications/Meridian.app/Contents/Helpers:" + env["PATH"])

    def bridge(*args):
        return subprocess.run(["/usr/bin/python3", str(STREAMS), *args], env=env, capture_output=True, text=True, timeout=60)

    def state():
        result = bridge("manager-state")
        if result.returncode:
            sys.exit(result.stderr)
        return json.loads(result.stdout)

    print("empty home:", state()["commitments"])
    for title, extra in (("Checkout flow", {}), ("How do refunds work?", {"kind": "question"}),
                         ("Wire payments", {"parentStream": "mx-1"})):
        metadata = dict(folder=str(home), provider="claude", **extra)
        subprocess.run(["bd", "create", title, "--metadata", json.dumps(metadata), "--silent"], cwd=home, check=True,
                       env=dict(env, HOME=str(home), BEADS_DIR=str(home / ".beads")), capture_output=True)
    commitments = state()["commitments"]
    print("commitments:", json.dumps(commitments, indent=1))

    db = sqlite3.connect(home / "activity.sqlite")
    dump = lambda: {name: db.execute(f'SELECT * FROM "{name}"').fetchall() for name, in
                    db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    version = lambda: db.execute("PRAGMA data_version").fetchone()[0]
    state()
    before, tables = version(), dump()
    state()
    changed = [name for name, rows in dump().items() if rows != tables.get(name)]
    print("a second manager-state committed something:", version() != before, "| tables that differ:", changed)

    refused = bridge("lead-holder", commitments[0]["stream"], "dropped")
    print("lead-holder from a shell: exit", refused.returncode, "|", refused.stderr.strip())
    print("holder and state after it:", *(state()["commitments"][0][k] for k in ("holder", "state")))


with tempfile.TemporaryDirectory(prefix="meridian-lead-") as folder:
    main(Path(folder).resolve())
