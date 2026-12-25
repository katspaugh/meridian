#!/usr/bin/env python3
"""Compares what the sidebar reads, `streams.py list` and `manager-state`, between two versions of Sources on a real
amount of data, and times both in alternating rounds. About a minute.

Usage: scripts/probes/state_words_list.py SCRATCH_HOME [BEFORE [AFTER]]
SCRATCH_HOME comes from scratch_home.py and scratch_activity.py --without-pipelines. BEFORE and AFTER are commits
(default: the merge base with meridian/bd44fea57821, and the working tree), or folders holding streams.py, such as
the Contents/Resources of a bundle that build.sh made. Each version runs on its own copy of
SCRATCH_HOME, so the newer one's schema upgrade never reaches the older one's rows. HOME is an empty folder, PATH holds
only the system folders and a copy of the app's bd, and no GitHub or Linear token is set, so neither version can reach
GitHub, Linear or a real agent. Prints the differences by path and field name, never their contents, apart from the
state words themselves.

No daemon runs in the copies, so the plain list shows nearly every terminal Offline. A third read, list with every
terminal live, calls streams() with terminals() answering for every activity row: it reaches the Needs-you, failed,
reason and prompt-state paths. A fourth read follows three Claude terminals stopping for the owner, for an error, a
permission and a question, each written through the version's own writers. The probe prints the terminals by state
and failed for every read and both versions, the reasons the newer one gives, and the distinct words stored in each
column of SCRATCH_HOME's database with whether each has a generated constant.
"""
import collections
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

REPOSITORY = Path(__file__).resolve().parents[2]
BD = Path("/Applications/Meridian.app/Contents/Helpers/bd")
PYTHON = "/usr/bin/python3"
# Fields that change between two runs of the same code: clocks, and the field this change adds.
VOLATILE = {"now", "nowStarted", "lastUserMessage", "seen", "age", "updated", "reason"}
WORDS = None
# Runs in a child: the list as the app reads it, with every terminal answering as if its daemon ran.
LIVE_LIST = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import streams
with streams.database() as db:
    ids = {key for key, in db.execute("SELECT id FROM activity")}
streams.terminals = lambda: set(ids)
print(json.dumps(streams.streams()))
"""
# Runs in a child: three Claude terminals of the copy stop for the owner, through the version's own writers as its
# hooks use them: an error (StopFailure), a permission and a question (Notification). Older code has no reasons.
SEED = r"""
import sys
sys.path.insert(0, sys.argv[1])
import streams
error, permission, question = sys.argv[2:5]
rows = [(error, "API Error: 529 Overloaded", "error"), (permission, "Claude needs your permission to use Bash", "permission"),
        (question, "Claude has a question for you", "question")]
with streams.database() as db:
    for key, detail, why in rows:
        if hasattr(streams, "activity_writes"):
            db.execute("UPDATE activity SET state='Needs you',detail=? WHERE id=?", (detail, key))
            streams.activity_writes.remember_reason(db, key, detail, why)
        elif hasattr(streams, "set_state"):
            streams.set_state(db, key, streams.State.NEEDS_YOU, detail, why)
        else:
            db.execute("UPDATE activity SET state='Needs you',detail=? WHERE id=?", (detail, key))
        if why == "error":
            getattr(streams, "activity_writes", streams).record_error(db, key, detail)
"""
# Each column that stores a word, and the generated family it belongs to.
COLUMNS = {("activity", "state"): "STATES", ("agents", "state"): "STATES", ("codex_children", "state"): "STATES",
           ("workstream_reviewers", "status"): "REVIEW_STATUSES"}


def sources(commit, temp):
    if commit is None:
        return REPOSITORY / "Sources"
    if Path(commit).is_dir():  # A folder with streams.py, such as a built bundle's Contents/Resources.
        return Path(commit).resolve()
    target = temp / commit
    target.mkdir()
    archive = subprocess.run(["git", "-C", REPOSITORY, "archive", commit, "Sources"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", target], input=archive, check=True)
    return target / "Sources"


def run(code, home, user, bin_dir, action):
    env = dict(HOME=str(user), MERIDIAN_HOME=str(home), PATH=f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
               TMPDIR=os.environ.get("TMPDIR", "/tmp"), USER=os.environ.get("USER", "probe"), LANG="en_US.UTF-8")
    start = time.monotonic()
    if action == "list-live":
        command = [PYTHON, "-c", LIVE_LIST, str(code)]
    elif action.startswith("seed "):
        command = [PYTHON, "-c", SEED, str(code), *action.split()[1:]]
    else:
        command = [PYTHON, code / "streams.py", action]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
    seconds = time.monotonic() - start
    if done.returncode:
        sys.exit(f"{action} failed in {code}: {done.stderr[-2000:]}")
    return json.loads(done.stdout or "null"), seconds, len(done.stdout)


def count(rows):
    """The list's terminals by state and failed."""
    counts = collections.Counter((t["state"], t["failed"]) for r in rows for t in r.get("terminals") or [])
    return ", ".join(f"{state}{' failed' if failed else ''} {n}" for (state, failed), n in sorted(counts.items()))


def differences(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key in VOLATILE:
                continue
            if key not in a or key not in b:
                yield f"{path}.{key} only in {'after' if key in b else 'before'}"
            elif key == "terminalSocket" and a[key] and b[key]:
                # Each copy has its own socket folder; the socket's name is what must match.
                yield from differences(Path(a[key]).name, Path(b[key]).name, f"{path}.{key}")
            else:
                yield from differences(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            yield f"{path} has {len(a)} items before and {len(b)} after"
        for index, (x, y) in enumerate(zip(a, b)):
            yield from differences(x, y, f"{path}[{index}]")
    elif a != b:
        shown = f": {a!r} -> {b!r}" if path.endswith((".state", ".status")) else ""
        yield f"{path} differs{shown}"


def main(home, before=None, after=None):
    home = Path(home).resolve()
    if not (home / "activity.sqlite").is_file() or home == (Path.home() / "Library/Application Support/Meridian").resolve():
        sys.exit("Give a scratch home with a copied activity.sqlite.")
    if before is None:
        before = subprocess.run(["git", "-C", REPOSITORY, "merge-base", "HEAD", "meridian/bd44fea57821"], check=True,
                                capture_output=True, text=True).stdout.strip()
    temp = Path(tempfile.mkdtemp(prefix="swl.")).resolve()
    try:
        bin_dir = temp / "bin"
        bin_dir.mkdir()
        shutil.copy(BD, bin_dir / "bd")
        sides = {}
        for name, commit in (("before", before), ("after", after)):
            code = sources(commit, temp)
            copy, user = temp / f"home-{name}", temp / f"user-{name}"
            subprocess.run(["cp", "-cR", home, copy], check=True)
            user.mkdir()
            # The first call upgrades the schema where the version has a newer one; the rest are the steady state.
            for action in ("list", "manager-state"):
                run(code, copy, user, bin_dir, action)
            sides[name] = (commit, code, copy, user)
        # Three rounds that alternate the versions, as the Mac's load drifts; the median time of each.
        times = {(name, action): [] for name in sides for action in ("list", "manager-state")}
        results = {name: {} for name in sides}
        for _ in range(3):
            for name, (commit, code, copy, user) in sides.items():
                for action in ("list", "manager-state"):
                    output, seconds, size = run(code, copy, user, bin_dir, action)
                    times[name, action].append(seconds)
                    results[name][action] = (output, seconds, size)
        for name, (commit, code, copy, user) in sides.items():
            version = subprocess.run(["sqlite3", copy / "activity.sqlite", "PRAGMA user_version"], capture_output=True,
                                     text=True).stdout.strip()
            print(f"{name}: {commit or 'working tree'}, schema version {version}, "
                  + ", ".join(f"{action} median {sorted(times[name, action])[1]:.2f} s of "
                              f"{' '.join(f'{t:.2f}' for t in times[name, action])}, {results[name][action][2] // 1024} KB"
                              for action in ("list", "manager-state")))
        print(f"load average {' '.join(f'{x:.1f}' for x in os.getloadavg())}")
        for name in sides:
            print(f"{name}, list: {count(results[name]['list'][0])}")
        for name, (commit, code, copy, user) in sides.items():
            results[name]["list-live"] = run(code, copy, user, bin_dir, "list-live")
            terminals = [t for r in results[name]["list-live"][0] for t in r.get("terminals") or []]
            print(f"{name}, every terminal live: {count(results[name]['list-live'][0])}")
            if name == "after":
                reasons = collections.Counter(t["reason"] for t in terminals if "reason" in t)
                print(f"after, reasons in the list: {dict(sorted(reasons.items())) or 'none'}")
        # The same three Claude terminals in both copies, chosen from the rows, then the live list again.
        claude = sorted(t["id"] for r in results["before"]["list-live"][0] for t in r.get("terminals") or []
                        if t["provider"] == "claude" and t["state"] != "Needs you")[:3]
        for name, (commit, code, copy, user) in sides.items():
            run(code, copy, user, bin_dir, "seed " + " ".join(claude))
            results[name]["list-seeded"] = run(code, copy, user, bin_dir, "list-live")
            seeded = {t["id"]: t for r in results[name]["list-seeded"][0] for t in r.get("terminals") or []}
            print(f"{name}, seeded error, permission, question: " + "; ".join(
                f"{seeded[key]['state']} failed={seeded[key]['failed']} reason={seeded[key].get('reason')}"
                for key in claude))
            print(f"{name}, every terminal live after seeding: {count(results[name]['list-seeded'][0])}")
        sys.path.insert(0, str(REPOSITORY / "Sources"))
        import generated_states
        with closing(sqlite3.connect(f"file:{home / 'activity.sqlite'}?mode=ro", uri=True)) as db:
            for (table, column), family in COLUMNS.items():
                known = getattr(generated_states, family)
                stored = db.execute(f"SELECT {column}, count(*) FROM {table} GROUP BY {column} ORDER BY {column}").fetchall()
                print(f"stored {table}.{column}: " + ", ".join(
                    f"{word!r} {n}{'' if word in known else ' NO CONSTANT'}" for word, n in stored))
        found = 0
        for action in ("list", "manager-state", "list-live", "list-seeded"):
            for line in differences(results["before"][action][0], results["after"][action][0], action):
                found += 1
                if found <= 40:
                    print("  " + line)
        rows = results["after"]["list"][0]
        print(f"{len(rows)} workstreams, {sum(len(r.get('terminals') or []) for r in rows)} terminals; "
              f"{found} differences outside {sorted(VOLATILE)}")
        return found
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4:
        sys.exit(__doc__)
    sys.exit(1 if main(*sys.argv[1:]) else 0)
