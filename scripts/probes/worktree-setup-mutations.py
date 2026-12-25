"""Shows that the tests of the calls of worktree_setup fail when a call is removed. Its own behaviour is tested in
core/crates/worktrees.
Run from the repository root: python3 scripts/probes/worktree-setup-mutations.py
Each mutation edits a source file, runs the named test, and restores the file. A mutation passes only when the
mutated run fails that one test and the restored run passes it without skips. Exits 1 if any mutation does not."""
import os
from pathlib import Path
import re
import subprocess
import sys

REFRESH = "Tests.test_worktree_setup.RefreshTests"
MUTATIONS = [
    ("Sources/streams.py", "worktree_setup.refresh(Path(args[1])", "worktree_setup.output(Path(args[1])",
     REFRESH + ".test_create_action_fetches_before_taking_the_lock"),
    ("Sources/linear_workstreams.py", "worktree_setup.refresh(", "worktree_setup.output(",
     REFRESH + ".test_linear_and_github_issue_starts_fetch_before_the_lock"),
    ("Sources/streams.py", "worktree_setup.refresh(folder)", "worktree_setup.output(folder)",
     REFRESH + ".test_linear_and_github_issue_starts_fetch_before_the_lock"),
    ("Sources/streams.py", "guide += worktree_setup.guide(", "guide += '' or (",
     "Tests.test_workstream_terminals.WorkstreamTerminalsTests"
     ".test_agent_context_mentions_shared_links_at_session_start_only"),
]


def run(test):
    """(passed, failed, summary): one test's outcome from unittest's own exit status and summary lines."""
    proc = subprocess.run([sys.executable, "-m", "unittest", "-v", test], capture_output=True, text=True,
                          env=dict(os.environ, PYTHONPATH="Tests"))
    lines = proc.stderr.strip().splitlines()
    ran = next((line for line in lines if line.startswith("Ran ")), "Ran ?")
    summary = f"{ran.split(' in ')[0]}, {lines[-1] if lines else '(no output)'}, exit {proc.returncode}"
    one = ran.startswith("Ran 1 test")  # A skip changes the last line to "OK (skipped=1)", which neither accepts.
    passed = one and proc.returncode == 0 and lines[-1] == "OK"
    failed = one and proc.returncode != 0 and re.fullmatch(r"FAILED \((failures|errors)=1\)", lines[-1] or "")
    return passed, bool(failed), summary


problems = 0
for path, old, new, test in MUTATIONS:
    file = Path(path)
    original = file.read_text()
    if original.count(old) != 1:
        print(f"{test.rsplit('.', 1)[-1]}: MUTATION TARGET NOT FOUND EXACTLY ONCE in {path}: {old!r}")
        problems += 1
        continue
    try:
        file.write_text(original.replace(old, new))
        _, failed, mutated = run(test)
    finally:
        file.write_text(original)
    passed, _, restored = run(test)
    verdict = "ok" if failed and passed else "PROBLEM"
    problems += verdict != "ok"
    print(f"{verdict}  {test.rsplit('.', 1)[-1]}: mutated [{mutated}] | restored [{restored}]")
print(f"{len(MUTATIONS) - problems} of {len(MUTATIONS)} mutations caught")
sys.exit(1 if problems else 0)
