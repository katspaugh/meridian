#!/usr/bin/env python3
"""Time whole Claude hooks with the scoped rules in Python, as before they moved to Rust, and with those in Rust.

Usage: rules_hook.py [CALLS]    (default 60 of each kind)
Lays both versions out as the app has them, with the release program, in a temporary home. The two take turns on the
same event, so that a busy moment of the Mac meets both. It checks that they keep one list of the rules a session has,
and at the end counts the calls that the hook makes of each kind. Prints the load before and after.
"""
import json
import os
from pathlib import Path
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "8ebec21"  # The last commit with the rules in Python.
SCOPED = [dict(text=f'Rule {n}: "é😀\\".\nMore.', paths=[f"Sources/{n}/*.swift", "**/*.{md,txt}"], commands=[rf"\bgit push {n}\b"],
               phase="tool") for n in range(20)]


def load():
    return "load " + " ".join(f"{value:.1f}" for value in os.getloadavg()) + f" on {os.cpu_count()} CPU cores"


def processor():
    """Seconds of processor time of all ended children and theirs: what a hook costs however busy the Mac is."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def at(values, share):
    return sorted(values)[min(int(len(values) * share), len(values) - 1)]


def layout(temp, name):
    resources = temp / name / "Resources"
    resources.mkdir(parents=True)
    if name == "old":
        archive = subprocess.run(["git", "archive", BEFORE, "Sources"], cwd=ROOT, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "--strip-components", "1", "-C", resources], input=archive.stdout, check=True)
    else:
        shutil.copytree(ROOT / "Sources", resources, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        (temp / name / "Helpers").mkdir()
        shutil.copy2(ROOT / "core/target/release/meridian", temp / name / "Helpers/meridian")
    return resources / "streams.py"


def main(calls):
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
    subprocess.run([cargo, "build", "-q", "--locked", "--release", "-j", "2", "-p", "meridian-cli", "--bin", "meridian"],
                   cwd=ROOT / "core", check=True, env={k: v for k, v in os.environ.items() if k != "CARGO_TARGET_DIR"})
    with tempfile.TemporaryDirectory() as folder:
        temp = Path(folder).resolve()
        bridges = {name: layout(temp, name) for name in ("old", "new")}
        home, project = temp / "m", temp / "project"
        home.mkdir(mode=0o700)
        project.mkdir()
        env = dict(PATH="/usr/bin:/bin", HOME=str(temp), MERIDIAN_HOME=str(home), CLAUDE_PROJECT_DIR=str(project))
        setup = """import json, sys; sys.path.insert(0, sys.argv[1]); import streams, manager_store as store
with streams.database() as db:
    for key, project in (("plain", "/plain"), ("scoped", "/scoped")):
        db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','T')", (key, key))
        db.execute("INSERT INTO activity VALUES (?,'sid','Working','',NULL)", (key,))
        store.set_setting(db, "project:" + key, project)
store.save_rules(streams.ROOT, "/plain", ["Always."])
store.save_rules(streams.ROOT, "/scoped", ["Always."] + json.loads(sys.argv[2]))"""
        subprocess.run(["/usr/bin/python3", "-c", setup, bridges["old"].parent, json.dumps(SCOPED)], env=env, check=True)

        def once(name, key, event):
            command = ["/usr/bin/python3", str(bridges[name]), "hook", key, "sid"]
            started, used = time.perf_counter(), processor()
            done = subprocess.run(command, input=json.dumps(event), env=env, capture_output=True, text=True)
            spent = (time.perf_counter() - started) * 1000, (processor() - used) * 1000
            if done.returncode:
                sys.exit(done.stderr)
            return spent, done.stdout.strip()

        def tool(command):
            return dict(session_id="sid", hook_event_name="PreToolUse", tool_name="Bash", cwd=str(project),
                        tool_input=dict(command=command))
        kinds = {"no scoped rule": ("plain", tool("git push 3")), "20 rules, none matches": ("scoped", tool("make test")),
                 "20 rules, one matches": ("scoped", tool("git push 3"))}

        def forget():  # A rule is given once per session: let the next call have it again.
            with sqlite3.connect(home / "activity.sqlite", timeout=10) as db:
                db.execute("DELETE FROM scoped_rule_uses")
        for name in bridges:  # Python writes its compiled files.
            once(name, *kinds["no scoped rule"])
        for first, second in (("old", "new"), ("new", "old")):  # A session goes on over an update of the app.
            forget()
            shown, again = (once(name, *kinds["20 rules, one matches"])[1] for name in (first, second))
            print(f"a rule given by {first} is given again by {second}: {bool(again)}")
            if not shown or again:
                sys.exit(1)
        print(load())
        times = {(kind, name): [] for kind in kinds for name in bridges}
        for number in range(calls):
            for kind, (key, event) in kinds.items():
                answers = []
                for name in sorted(bridges, reverse=number % 2):
                    forget()
                    spent, answer = once(name, key, event)
                    times[kind, name].append(spent)
                    answers.append(answer)
                if answers[0] != answers[1] or bool(answers[0]) != (kind == "20 rules, one matches"):
                    sys.exit(f"{kind}: {answers}")
        for number, unit in enumerate(("elapsed", "processor")):
            for kind in kinds:
                old, new = ([spent[number] for spent in times[kind, name]] for name in ("old", "new"))
                more = [b - a for a, b in zip(old, new)]
                shown = "  ".join(f"{name} p50 {at(values, .5):6.1f} p95 {at(values, .95):6.1f}"
                                  for name, values in (("Python", old), ("Rust", new)))
                print(f"{unit:9} {kind:22} {shown}  growth p50 {at(new, .5) - at(old, .5):+6.1f} p95 "
                      f"{at(new, .95) - at(old, .95):+6.1f} median of pairs {at(more, .5):+6.1f} ms, {len(old)} calls each")
        print(load())

        program = temp / "new/Helpers/meridian"
        program.rename(program.with_name("real"))
        program.write_text(f'#!/bin/sh\necho "$@" >> "{temp}/calls"\nexec "{temp}/new/Helpers/real" "$@"\n')
        program.chmod(0o755)
        for kind, (key, event) in kinds.items():
            forget()
            (temp / "calls").write_text("")
            once("new", key, event)
            print(f"{kind:24} calls of meridian: {(temp / 'calls').read_text().split(chr(10))[:-1]}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
