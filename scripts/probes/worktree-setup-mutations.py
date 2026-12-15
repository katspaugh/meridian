"""Shows that each worktree-setup test fails when the behaviour it guards is removed.
Run from the repository root: python3 scripts/probes/worktree-setup-mutations.py
Each mutation edits a source file, runs the named test, and restores the file. A mutation passes only when the
mutated run fails that one test and the restored run passes it without skips. Exits 1 if any mutation does not."""
from pathlib import Path
import re
import subprocess
import sys

SETUP = "Sources/worktree_setup.py"
BASE, LINK, REFRESH = ("Tests.test_worktree_setup." + group for group in ("BaseTests", "LinkTests", "RefreshTests"))
MUTATIONS = [
    (SETUP, "if match:\n        return match[1], True\n", "if False:\n        return match[1], True\n",
     BASE + ".test_changed_remote_default_wins_over_remembered_origin_head"),
    (SETUP, '"--no-write-fetch-head", ', "", BASE + ".test_fetch_leaves_fetch_head_alone"),
    (SETUP, "    if not asked:\n", "    if False:\n",
     BASE + ".test_failed_default_branch_lookup_is_noted_even_when_the_fetch_works"),
    (SETUP, "timeout=remaining(deadline)).returncode", "timeout=NETWORK_BUDGET).returncode",
     BASE + ".test_lookup_and_fetch_share_one_network_budget"),
    (SETUP, "            except OSError:\n                continue\n",
     "            except ZeroDivisionError:\n                continue\n",
     LINK + ".test_partial_failure_keeps_and_hides_what_was_linked"),
    (SETUP, "    except Exception:\n        pass  # Keep", "    except ZeroDivisionError:\n        pass  # Keep",
     LINK + ".test_discovery_failure_never_raises"),
    (SETUP, "        shown = visible(checkout, shown)\n", "",
     LINK + ".test_link_hidden_when_pattern_needs_a_directory"),
    (SETUP, "    for name in shown:\n        unlink(donor, checkout, name)\n", "",
     LINK + ".test_missing_exclude_path_removes_the_link_it_cannot_hide"),
    (SETUP, 'data.decode("utf-8", "surrogateescape")', 'data.decode("utf-8")',
     LINK + ".test_exclude_that_is_not_utf8_still_hides_links"),
    (SETUP, 'escaped = re.sub(r"([\\\\*?\\[\\]])", r"\\\\\\1", name)', "escaped = name",
     LINK + ".test_exclude_patterns_are_literal"),
    (SETUP, '    if "\\n" in name or "\\r" in name:\n        return False\n', "",
     LINK + ".test_names_an_exclude_line_cannot_hold_are_skipped"),
    (SETUP, "        return path.is_dir()\n", "        return True\n",
     LINK + ".test_only_node_modules_folders_and_env_files_are_linked"),
    (SETUP, " and path.is_file()", "", LINK + ".test_only_node_modules_folders_and_env_files_are_linked"),
    (SETUP, 'elif entry.endswith("/") and checkout', "elif False and checkout",
     LINK + ".test_finds_env_inside_a_wholly_ignored_folder_the_worktree_has"),
    (SETUP, "if not link.parent.resolve().is_relative_to(inside):", "if False:",
     LINK + ".test_never_writes_through_a_tracked_symlink_outside_the_worktree"),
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
    proc = subprocess.run([sys.executable, "-m", "unittest", "-v", test], capture_output=True, text=True)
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
