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
"""
import json
import os
from pathlib import Path
import shutil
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
    done = subprocess.run([PYTHON, code / "streams.py", action], env=env, capture_output=True, text=True, timeout=300)
    seconds = time.monotonic() - start
    if done.returncode:
        sys.exit(f"{action} failed in {code}: {done.stderr[-2000:]}")
    return json.loads(done.stdout), seconds, len(done.stdout)


def differences(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            if key in VOLATILE:
                continue
            if key not in a or key not in b:
                yield f"{path}.{key} only in {'after' if key in b else 'before'}"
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
        found = 0
        for action in ("list", "manager-state"):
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
