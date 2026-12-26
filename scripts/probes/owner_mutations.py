#!/usr/bin/env python3
"""Change one rule of the core's commands, or of Python's, at a time in a copy, and check that a test notices.

Usage: owner_mutations.py, from the root of the checkout. Takes about a minute after a build. Exits with 1 when a change
goes unnoticed.
"""
import pathlib, shutil, subprocess, sys, tempfile

CORE, PYTHON = "core/crates/core/src/command.rs", "Sources/activity_writes.py"
LATE, REVIEWING = "if w.turns().late(key)? {", "            Reviewing { key, session, line } => {"
# What goes wrong, where, (text, its place among equal ones, the new text) of each change, and the test that notices.
CHANGES = [
    ("a late `reviewing` is written", CORE, [(LATE, 1, "if false {")], "owner"),
    ("a late `opencode_state` is written", CORE, [(LATE, 2, "if false {")], "owner"),
    ("a late `agy_event` is written", CORE, [(LATE, 3, "if false {")], "owner"),
    ("a late `claude_tool` is written", CORE, [("if !w.turns().late(key)? {", 1, "if true {")], "owner"),
    ("a detail of 2,001 characters is kept", CORE, [("nth(2000)", 1, "nth(2001)")], "commands"),
    ("only the core's text of a command changes", CORE, [("Linear reply received.", 1, "Linear answered.")], "commands"),
    ("only the core has one more command", CORE, [("pub enum Command {", 1, "pub enum Command {\n    Forget {},"),
                                                  (REVIEWING, 1, "            Forget {} => {}\n" + REVIEWING)], "commands"),
    ("only Python's text of a command changes", PYTHON, [("Linear reply received.", 1, "Linear answered.")], None),
]


def changed(text, changes):
    for old, place, new in changes:
        parts = text.split(old)
        if len(parts) <= place:
            sys.exit(f"The source has no {old!r} number {place} any more.")
        text = old.join(parts[:place]) + new + old.join(parts[place:])
    return text


def main():
    unnoticed = 0
    with tempfile.TemporaryDirectory() as folder:
        copy = pathlib.Path(folder)
        for name in ("core", "Sources", "scripts"):
            subprocess.run(["cp", "-c", "-R", name, copy], check=True)  # Clones, with what is built already.
        for what, file, changes, test in CHANGES:
            path = copy / file
            before = path.read_text()
            path.write_text(changed(before, changes))
            command = ([shutil.which("cargo") or "cargo", "test", "--locked", "-j", "2", "-p", "meridian-core", "--test", test]
                       if test else [sys.executable, "scripts/probes/core_commands.py", "--check"])
            done = subprocess.run(command, cwd=copy / "core" if test else copy, capture_output=True, text=True)
            path.write_text(before)
            said = (done.stdout + done.stderr).splitlines()
            why = [line for line in said if line.startswith("test ") and line.endswith("FAILED") or "is not what" in line]
            unnoticed += not (done.returncode and why)
            print(f"{'noticed' if done.returncode and why else 'NOT NOTICED'}: {what}", *why, sep="\n    ")
    print(f"{unnoticed} unnoticed")
    return bool(unnoticed)


if __name__ == "__main__":
    sys.exit(main())
