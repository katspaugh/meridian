#!/usr/bin/env python3
"""Run the ways into pipelines and scores through the bridge, with the Python before the move and with this checkout.

Usage: pipelines_paths.py HOME PULL_REQUEST_URL [RUNS]    (default 20 runs of the timed list)
HOME is made by scratch_home.py, with a private copy of activity.sqlite in it; never the live data folder. Both versions
are laid out as in the app, with this checkout's release program, and take turns:

- `streams.py list` when the saved answer of bd is over 60 s old, with the times. A copy of the old version runs too:
  what lies between it and the old one is the noise of bd and of the Mac;
- `streams.py workflow-summary` for each period;
- `streams.py pipeline-poll` with the real gh, which only reads, on a pull request that is merged;
- the Codex observer on a made-up rollout.
Exits with 1 when their answers differ.
"""
import json
import os
from pathlib import Path
import resource
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

from pipelines_hook import BEFORE, ROOT, load

HELPERS = "/Applications/Meridian.app/Contents/Helpers"  # For bd, which works on HOME.
RUN = """import json, sys; sys.path.insert(0, sys.argv[1]); import pipeline
run = pipeline.advance_to(pipeline.new_run(1.0), "execute", 1.0)
print(json.dumps(pipeline.pull_request_created(run, sys.argv[2], 2.0)))"""
OBSERVE = """import json, sys; sys.path.insert(0, sys.argv[1]); import streams, codex_session, manager_store
seen = []
manager_store.record_user_prompt_time = lambda db, key, prompt, now=None: seen.append([prompt, now])
cache = dict(started=1794289285.0)
with streams.database() as db:
    codex_session.observe_prompts(db, "mx-probe", sys.argv[2], cache)
    first = len(seen)
    with open(sys.argv[2], "ab") as rollout:
        rollout.write(json.dumps(dict(type="event_msg", timestamp="2026-11-10T06:00:00Z", payload=dict(type="user_message", message="Later."))).encode() + b"\\n")
    codex_session.observe_prompts(db, "mx-probe", sys.argv[2], cache)
print(json.dumps([first, seen]))"""


def processor():
    """Of all ended children and theirs, so with bd."""
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


def message(at, text, **more):
    return json.dumps(dict(dict(type="event_msg", timestamp=at, payload=dict(type="user_message", message=text)), **more))


ROLLOUT = "\n".join([
    message("2026-11-10T05:41:24.9Z", "Before this session."), message("2026-11-10T05:41:25Z", "At its start."), message("not a time", "No time."),
    message(None, "No time either."), message("2026-11-10T06:41:26+01:00", "In another zone, é😀."), "{not json}", message("2026-11-10T05:42:00Z", "Not an event.", type="other"),
    message("2026-11-10T05:43:00.250Z", "", payload=dict(type="item_completed", item=dict(type="UserMessage", content=[dict(type="text", text="In two "), dict(type="text", text="parts.")]))),
]) + "\n"


def main(home, url, runs=20):
    home, wrong = Path(home).resolve(), 0
    if home == Path.home() / "Library/Application Support/Meridian" or not (home / ".beads").is_dir():
        sys.exit("Pass a scratch home made by scratch_home.py.")
    env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=HELPERS + os.pathsep + os.environ["PATH"])
    with tempfile.TemporaryDirectory() as folder:
        sources = {}
        for name, commit in (("before", BEFORE), ("after", "HEAD"), ("copy", BEFORE)):
            (Path(folder) / name / "Helpers").mkdir(parents=True)
            archive = subprocess.run(["git", "archive", commit, "Sources"], cwd=ROOT, check=True, capture_output=True).stdout
            subprocess.run(["tar", "-x", "-C", str(Path(folder) / name)], input=archive, check=True)
            subprocess.run(["cp", str(ROOT / "core/target/release/meridian"), str(Path(folder) / name / "Helpers")], check=True)
            sources[name] = Path(folder) / name / "Sources"

        def ask(name, *arguments, code=None):
            command = ["-c", code, str(sources[name])] if code else [str(sources[name] / "streams.py")]
            started = time.monotonic()
            done = subprocess.run(["/usr/bin/python3", *command, *arguments], env=env, check=True, capture_output=True, text=True)
            return done.stdout, time.monotonic() - started

        def compare(what, old, new, shown):
            nonlocal wrong
            same = json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)
            wrong += not same
            print(f"{what}: {shown}; {'the same' if same else 'DIFFERENT'}")

        saved = home / "cache/issues.json"
        for name in sources:  # Python writes its compiled files, and bd's answer is saved.
            ask(name, "list")
        print(load())
        names, times = ("before", "copy", "after"), dict(before=[], copy=[], after=[])
        for number in range(int(runs)):
            for at in range(3):  # Each comes first, second and last as often.
                name = names[(at + number) % 3 if number % 2 else (number - at) % 3]
                answer = json.loads(saved.read_text())
                saved.write_text(json.dumps(dict(answer, read=time.time() - 61)))
                used = processor()
                spent = ask(name, "list")[1]
                times[name].append((spent, processor() - used))
                assert json.loads(saved.read_text())["read"] > time.time() - 60, "bd was not asked."
        print("list, answer over 60 s old, in seconds:")
        for number, unit in enumerate(("elapsed", "processor")):
            for name in names:
                values = [spent[number] for spent in times[name]]
                more = statistics.median(value - first[number] for value, first in zip(values, times["before"]))
                print(f"  {unit:9} {name:6} min {min(values):.2f} p50 {statistics.median(values):.2f} max {max(values):.2f}, "
                      f"median of pairs with before {more:+.3f}")
        print(load())
        del sources["copy"]

        for period in ("7d", "30d", "all"):
            old, new = (json.loads(ask(name, "workflow-summary", period, "all")[0]) for name in sources)
            compare(f"workflow-summary {period} all", old, new, f"{old['review']['rounds']} rounds, {old['review']['episodes']} episodes, {old['merged']} merged")

        polled = []
        for name in sources:
            made = ask("before", url, code=RUN)[0].strip()
            with sqlite3.connect(home / "activity.sqlite") as db:
                db.execute("INSERT OR REPLACE INTO pipeline_runs VALUES ('mx-probe',?)", (made,))
            ask(name, "pipeline-poll", "mx-probe")
            with sqlite3.connect(home / "activity.sqlite") as db:
                text, = db.execute("SELECT run FROM pipeline_runs WHERE stream='mx-probe'").fetchone()
                db.execute("DELETE FROM pipeline_runs WHERE stream='mx-probe'")
            polled.append([json.loads(made), json.loads(text, parse_float=lambda _: 0)])
        states = lambda run: ", ".join(f"{phase} {run['phases'][phase]['status']}" for phase in ("pr", "ci", "merge"))
        compare("pipeline-poll with the real gh", *(run for _, run in polled), f"{states(polled[1][0])} -> {states(polled[1][1])}")

        seen = []
        for name in sources:
            rollout = Path(folder) / "rollout.jsonl"
            rollout.write_text(ROLLOUT)
            seen.append(json.loads(ask(name, str(rollout), code=OBSERVE)[0]))
        compare("Codex observer on a made-up rollout", *seen, f"{seen[0][0]} prompts at the first look, {len(seen[0][1])} after a line was added")
    return bool(wrong)


if __name__ == "__main__":
    if not 3 <= len(sys.argv) <= 4:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
