"""Run the Python suite as many small unittest processes (slow files are split into groups of tests), six at a time.
Every test still runs exactly once; each process's unedited output goes to LOGDIR.  Skipped
tests are listed by name.

    python3 scripts/run_python_tests.py LOGDIR [test_file ...]
"""
import concurrent.futures as cf
import pathlib
import re
import subprocess
import sys
import time

PY = "/Applications/Xcode.app/Contents/Developer/usr/bin/python3"
SPLIT = {"test_substreams": 4, "test_blocked_commands": 1, "test_worktree_setup": 6, "test_workstream_review": 8,
         "test_workstream_terminals": 20, "test_pipeline_tracker": 12, "test_researcher": 12, "test_retro": 15,
         "test_manager_actions": 20, "test_agy_session": 16, "test_usage_limits": 6}
logs = pathlib.Path(sys.argv[1]); logs.mkdir(parents=True, exist_ok=True)
names = sys.argv[2:] or sorted(p.stem for p in pathlib.Path("Tests").glob("test_*.py"))
jobs, expected = [], {}
for name in names:
    if name not in SPLIT:
        jobs.append((name, 0, [name])); continue
    # Ask unittest itself, so inherited tests are counted too.
    code = ("import unittest\ndef walk(s):\n for t in s:\n  yield from walk(t) if isinstance(t, unittest.TestSuite) else [t.id()]\n"
            f"print('\\n'.join(walk(unittest.defaultTestLoader.loadTestsFromName('{name}'))))")
    ids = subprocess.run([PY, "-c", code], cwd="Tests", capture_output=True, text=True, check=True).stdout.split()
    n = SPLIT[name]; expected[name] = len(ids)
    jobs += [(name, i // n, ids[i:i + n]) for i in range(0, len(ids), n)]
jobs.sort(key=lambda j: j[0] not in ("test_substreams", "test_blocked_commands"))
def run(job):
    name, part, ids = job; start = time.time()
    r = subprocess.run([PY, "-m", "unittest", "-v", *ids], cwd="Tests", capture_output=True, text=True)
    text = r.stdout + r.stderr; (logs / f"{name}.{part}.log").write_text(text)
    return name, part, r.returncode, int((re.search(r"^Ran (\d+)", text, re.M) or [0, 0])[1]), time.time() - start, text
start = time.time(); total = 0; bad = 0; ran = {}; tail = []; skipped = []
with cf.ThreadPoolExecutor(6) as pool:
    for name, part, code, count, took, text in pool.map(run, jobs):
        total += count; ran[name] = ran.get(name, 0) + count; bad += code != 0
        tail.append(f"{name}.{part}: Ran {count} in {took:.0f}s — {text.strip().splitlines()[-1] if text.strip() else ''}")
        skipped += re.findall(r"^(.+?) \.\.\. skipped (.*)$", text, re.M)
        if code: print(f"=== FAILED {name}.{part}\n{text}")
print("\n".join(tail)); print({n: (e, ran[n]) for n, e in expected.items() if ran[n] != e} or "split files: every test ran")
print("skipped:", skipped or "none")
print(f"TOTAL {total} tests, {bad} failed processes, {time.time()-start:.0f}s"); sys.exit(bad > 0)
