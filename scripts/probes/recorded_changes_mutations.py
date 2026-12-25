#!/usr/bin/env python3
"""Shows that Tests/test_recorded_changes.py notices each recorded change that goes missing.

Usage: scripts/probes/recorded_changes_mutations.py     (a few minutes)
For every use of event_log.change it copies Sources and Tests, puts a plain transaction in that one's place, which
writes the same rows and commits them, and runs the module. Prints the tests that failed; "missed" fails the probe.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
PLAIN = '''

@contextlib.contextmanager
def plain(bridge, source, *keys, db=None, apart=False):
    with (bridge.database() if db is None else db) as db:
        yield db
'''


def run(site):
    name, line = site
    with tempfile.TemporaryDirectory() as temp:
        for folder in ("Sources", "Tests"):
            shutil.copytree(ROOT / folder, Path(temp) / folder, ignore=shutil.ignore_patterns("__pycache__", "*.swift"))
        if name:
            path = Path(temp) / "Sources" / name
            lines = path.read_text().splitlines(keepends=True)
            lines[line - 1] = lines[line - 1].replace("event_log.change(", "event_log.plain(")
            path.write_text("".join(lines))
            with (Path(temp) / "Sources/event_log.py").open("a") as log:
                log.write(PLAIN)
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "Tests", "-p", "test_recorded_changes.py"],
                              cwd=temp, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return site, sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+)", done.stdout, re.M))), done.returncode


def main():
    sites = [(path.name, number) for path in sorted((ROOT / "Sources").glob("*.py"))
             for number, line in enumerate(path.read_text().splitlines(), 1)
             if "event_log.change(" in line and path.name != "event_log.py"]
    missed = 0
    with ThreadPoolExecutor(2) as pool:
        for (name, line), failed, code in pool.map(run, [(None, 0), *sites]):
            if name is None:
                print(f"unchanged: {'passes' if not code else 'FAILS ' + ', '.join(failed)}")
                missed += bool(code)
            else:
                print(f"{name}:{line} without its change: {', '.join(failed) or 'missed'}")
                missed += not failed
    print(f"{len(sites)} changes, {missed} problems")
    return bool(missed)


if __name__ == "__main__":
    sys.exit(main())
