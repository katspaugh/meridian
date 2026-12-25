#!/usr/bin/env python3
"""Two real sweeps of Lead with the signed-in agent CLI, on a scratch home with example workstreams.

Usage: lead_sweep_live.py [SOURCES]
Nothing of the owner's Meridian is read: MERIDIAN_HOME, Beads and the terminal folder belong to a scratch home that is
removed afterwards, and tell and restart are stood in for, so no agent is started or typed into. The consults are
real and use the CLI's own sign-in. Lead is resumed in the scratch home, so that it may act, and two terminals are
given a state: one idle after a turn, one gone while it worked. Between the sweeps the follow-up times are moved into
the past, as if 15 minutes had gone by, and the folder of the first workstream told something gets a commit. Prints, for each sweep: the prompt size and duration, what the reply proposed, what was refused, the
ledger, the questions per workstream and the follow-ups; then what lead-commitments and lead-commitment answer when
called from this terminal, which is not Home Chat.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

SOURCES = Path(sys.argv[2] if sys.argv[1:2] == ["--child"] else sys.argv[1] if len(sys.argv) > 1
               else Path(__file__).parents[2] / "Sources").resolve()
STREAMS = [
    ("Add Stripe checkout", [("Wire payment intents", "open", None),
                             ("Get Stripe test API keys", "blocked",
                              ("Only the boss can sign in to the company Stripe account and create restricted test keys",
                               "Create restricted test keys in Stripe and put them in the workstream's .env"))]),
    ("Write the API docs", [("Document the /orders endpoint", "in_progress", None)]),
    ("Fix the flaky login test", [("Find why the login test fails one run in ten", "closed", None)]),
]


def child(home):
    sys.path.insert(0, str(SOURCES))
    import streams
    manager, lead = streams.manager, streams.manager.lead
    told, replies, refusals = [], [], []
    manager.tell = lambda bridge, terminal, text, **kwargs: told.append(("tell", terminal, text)) or True
    manager.restart = lambda bridge, terminal: told.append(("restart", terminal, "")) or True
    consult, apply = manager.brain.consult, lead.apply

    def timed(root, trigger, context, **kwargs):
        started = time.time()
        reply = consult(root, trigger, context, **kwargs)
        replies.append(dict(trigger=trigger, chars=len(context), seconds=round(time.time() - started, 1),
                            nothingMovedShown="Result: nothing moved" in context, reply=reply))
        return reply

    def applied(db, items, allowed, now=None):
        refused = apply(db, items, allowed, now)
        refusals.extend(refused)
        return refused
    manager.brain.consult, lead.apply = timed, applied
    db = sqlite3.connect(home / "activity.sqlite")

    def questions():
        return db.execute("""SELECT q.stream,q.kind,q.pull,q.status,a.id,a.summary FROM lead_questions q
                             JOIN manager_asks a ON a.id=q.ask ORDER BY a.id""").fetchall()

    def show(label):
        print(f"\n=== {label}")
        print("ledger:", json.dumps([{k: c[k] for k in ("stream", "outcome", "waitingOn", "waitingFor", "nextStep",
                                                         "checkAt", "hold")} for c in lead.commitments(db)], indent=1))
        print("questions (stream, kind, pull, status, ask id, text):", json.dumps(questions(), indent=1))
        print("all open cards in manager_asks:", db.execute(
            "SELECT id,stream,summary FROM manager_asks WHERE status='open' ORDER BY id").fetchall())
        print("follow-ups (terminal, kind, text, expect, found):", db.execute(
            "SELECT target,kind,text,expect,found FROM lead_actions ORDER BY id").fetchall())

    with db:
        manager.store.set_setting(db, "paused", "0")  # A new home starts with Lead paused, which returns no actions.
    # The docs agent finished a turn and waits; the login test's agent was working when its terminal went away.
    for row in streams.streams():
        state = {"Write the API docs": "Review", "Fix the flaky login test": "Working"}.get(row["title"])
        for terminal in row["terminals"] if state else []:
            with db:
                db.execute("INSERT OR REPLACE INTO activity VALUES (?,'s',?,'',NULL)", (terminal["id"], state))
    state = manager.state(streams)
    print("terminals:", [(row["title"], [(t["id"], t["state"]) for t in row["terminals"]]) for row in streams.streams()])
    print("sweepDue on a new home:", state["sweepDue"], "| rows:", len(state["commitments"]))
    print("agent CLI for the consults:", manager.brain.bot_agent(streams.ROOT))
    show("before the first sweep")
    asked = []
    for number in (1, 2):
        told.clear(), refusals.clear()
        started = time.time()
        manager.sweep(streams)
        db.commit()
        reply = replies[-1]
        print(f"\n##### sweep {number}: {round(time.time() - started, 1)} s in all; consult {reply['seconds']} s, "
              f"prompt {reply['chars']} characters; earlier follow-up shown as nothing moved: {reply['nothingMovedShown']}")
        print("reply:", json.dumps(reply["reply"], indent=1, ensure_ascii=False))
        print("refused by lead.apply:", refusals)
        print("stood-in tells and restarts:", told)
        show(f"after sweep {number}")
        asked.append({row[4] for row in questions()})
        # As if the follow-up time had passed, so the next sweep checks what came of this one's messages.
        with db:
            db.execute("UPDATE lead_actions SET check_at=? WHERE found=''", (time.time() - 1,))
        # The first agent told commits meanwhile, so one follow-up through real git finds that something moved.
        told_streams = [stream for stream, in db.execute("SELECT stream FROM lead_actions WHERE kind='tell' AND found=''")]
        folders = {row["id"]: row["folder"] for row in streams.streams()}
        if number == 1 and told_streams:
            subprocess.run(["git", "-C", folders[told_streams[0]], "-c", "user.name=probe", "-c",
                            "user.email=probe@example.invalid", "commit", "-q", "--allow-empty", "-m", "Work"], check=True)
            print("committed in the folder of", told_streams[0])
    per_subject = {}
    for stream, kind, pull, *_ in questions():
        per_subject[(stream, kind, pull)] = per_subject.get((stream, kind, pull), 0) + 1
    print("\nquestions per workstream, kind and pull request:", per_subject)
    print("questions the second sweep added:", sorted(asked[1] - asked[0]))
    per_stream = {}
    for stream, *_ in questions():
        per_stream[stream] = per_stream.get(stream, 0) + 1
    print("Lead's questions per workstream:", per_stream)


def main(home):
    # Nothing of the caller's Meridian: this may run in one of its terminals.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN", "MUXTEROID", "BEADS", "BD_"))}
    env.update(MERIDIAN_HOME=str(home), PATH="/Applications/Meridian.app/Contents/Helpers:" + env["PATH"])
    beads = dict(env, HOME=str(home), BEADS_DIR=str(home / ".beads"))

    def bridge(*args):
        return subprocess.run(["/usr/bin/python3", str(SOURCES / "streams.py"), *args], env=env, capture_output=True,
                              text=True, timeout=60)

    def bd(*args):
        return subprocess.run(["bd", *args], cwd=home, env=beads, check=True, capture_output=True,
                              text=True).stdout.strip()
    bridge("manager-state").check_returncode()  # Sets up the home and its Beads.
    for number, (title, tasks) in enumerate(STREAMS):
        folder = home / f"repo{number}"
        folder.mkdir()
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=probe", "-c", "user.email=probe@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "Start"], check=True)
        stream = bd("create", title, "--metadata", json.dumps(dict(folder=str(folder), provider="claude")), "--silent")
        for task, status, blocked in tasks:
            child_id = bd("create", task, "--parent", stream, "--silent")
            if status == "closed":
                bd("close", child_id, "--reason", "Fixed the race in the session fixture.")
            elif status == "blocked":
                bd("update", child_id, "-s", "blocked", "--set-metadata", "blocked_reason=" + blocked[0],
                   "--set-metadata", "unblock_action=" + blocked[1], "--set-metadata", "waiting_on=owner")
            elif status != "open":
                bd("update", child_id, "-s", status)
    sys.stdout.flush()
    result = subprocess.run(["/usr/bin/python3", __file__, "--child", str(SOURCES), str(home)], env=env, timeout=1800)
    if result.returncode:
        sys.exit(result.returncode)
    listed = bridge("lead-commitments")
    found = json.loads(listed.stdout)
    print("\nlead-commitments from this terminal: exit", listed.returncode, "|",
          {key: len(value) for key, value in found.items()})
    stream = found["commitments"][0]["stream"]
    refused = bridge("lead-commitment", stream, json.dumps(dict(outcome="Changed from an agent terminal.")))
    print("lead-commitment from this terminal: exit", refused.returncode, "|", refused.stderr.strip())
    after = json.loads(bridge("lead-commitments").stdout)["commitments"][0]
    print("its outcome afterwards:", after["outcome"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(Path(sys.argv[3]))
    else:
        with tempfile.TemporaryDirectory(prefix="meridian-lead-sweep-") as folder:
            main(Path(folder).resolve())
