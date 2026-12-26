"""What Meridian takes for the pull request of a branch in a public repository that has forks: real gh, read only.

The core looks for a pull request that a killed `github-pull-create` may have opened (`meridian call effects resume`), in
a data folder of its own, and gh is behind a script that lets nothing but `gh pr list` through. Python's branch_pull and
gh's own first answer are shown beside it. Build core/target/debug/meridian first (cargo build -p meridian-cli).

    python3 -I scripts/probes/fork_pulls_live.py [OWNER/REPO]
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Sources"))
import substreams

repo = sys.argv[1] if len(sys.argv) > 1 else "cli/cli"
real = shutil.which("gh")
with tempfile.TemporaryDirectory() as home:
    fake = Path(home, "bin/gh")
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\n[ "$1 $2" = "pr list" ] || {{ echo "refused: $*" >&2; exit 9; }}\nexec {real} "$@"\n')
    fake.chmod(0o755)
    os.environ.update(GH_REPO=repo, PATH=f"{fake.parent}:{os.environ['PATH']}")
    fields = "number,url,state,isCrossRepository,headRefName,baseRefName"
    pulls = json.loads(substreams.gh(home, "pr", "list", "--state", "all", "--limit", "60", "--json", fields).stdout)
    own = next(p for p in pulls if not p["isCrossRepository"])
    fork = next(p for p in pulls if p["isCrossRepository"])
    db = sqlite3.connect(Path(home, "activity.sqlite"))
    db.execute("PRAGMA user_version = 3")
    db.execute("""CREATE TABLE effects (key TEXT PRIMARY KEY, kind TEXT NOT NULL, stream TEXT NOT NULL, payload TEXT NOT NULL,
        state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, result TEXT, error TEXT, created REAL NOT NULL,
        updated REAL NOT NULL)""")
    for name, pull in (("own", own), ("fork", fork)):
        payload = dict(folder=home, branch=pull["headRefName"], base=pull["baseRefName"], after=pull["number"] - 1, title="t", body="b")
        db.execute("INSERT INTO effects VALUES (?,'github-pull-create','mx-1',?,'running',1,NULL,NULL,?,?)",
                   (name, json.dumps(payload), time.time(), time.time()))
    db.commit()
    done = subprocess.run([ROOT / "core/target/debug/meridian", "call", "effects", "resume"], input="{}", text=True,
                          capture_output=True, env=dict(os.environ, MERIDIAN_HOME=home, HOME=os.environ["HOME"]))
    print("meridian call effects resume:", done.returncode, done.stderr.strip())
    for name, pull in (("own", own), ("fork", fork)):
        first = json.loads(substreams.gh(home, "pr", "list", "--head", pull["headRefName"], "--state", "all", "--limit", "1",
                                         "--json", "number,isCrossRepository").stdout)
        state, result = db.execute("SELECT state,result FROM effects WHERE key=?", (name,)).fetchone()
        print(f"{name}, #{pull['number']}: gh's first {first}; branch_pull {(substreams.branch_pull(home, pull['headRefName']) or {}).get('number')};"
              f" the core says {state} {result}")
