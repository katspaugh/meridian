#!/usr/bin/env python3
"""The rows that the bridge builds, as cases for the feed (core/crates/feed), which puts the activity tables' part into
them anew.

Usage: feed_cases.py [--check] [FILE]    (FILE is core/crates/feed/tests/cases.jsonl unless given)

It runs the real `streams.streams` in a temporary home, twice for each group of workstreams: with one content of the
activity tables and then with another, while all else stays: which terminals live, the reviews, the sub-workstreams, the
subagents' files. So the feed must make the second rows from the first and the second tables. Only what is outside
the bridge is replaced: the list of workstreams, the terminals' sockets, the pipelines. All texts are made up. --check
writes nothing and exits with 1 when FILE is not what the bridge does today.

Each line of FILE is a group: "schema" makes the tables, "files" are those of the subagents with the second they were
written at, and "turns" holds the two contents, each with its "tables" and "rows". A row keeps only the fields that the
feed reads or writes. $HOME stands for the temporary home.
"""
import argparse
import itertools
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "core/crates/feed/tests/cases.jsonl"
sys.path.insert(0, str(ROOT / "Sources"))
sys.dont_write_bytecode = True
from generated_states import REVIEW_STATUSES, Reason, ReviewStatus, State  # noqa: E402  (It reads nothing from the home.)

TABLES = ("activity", "activity_reasons", "agent_errors", "manager_tools", "agents", "agent_sessions", "codex_children",
          "closed_terminals")
ROW = ("id", "state", "detail", "session", "nativeView", "live", "agents", "reviewerPaused", "queuedUpdates", "parentStream")
TERMINAL = ("id", "provider", "state", "detail", "failed", "reason", "live", "session", "nowText", "nowStarted", "nativeView",
            "agents")
REVIEW = ("status", "delivered", "awaitingDelivery", "awaits")
STATES = (State.WORKING, State.NEEDS_YOU, State.REVIEW, State.READY, State.OFFLINE)
WRITTEN = 1_700_000_000


class Group:
    """Workstreams whose rows are built together, and what the tables say of their terminals."""
    def __init__(self, name, paused=False):
        self.name, self.paused = name, paused
        self.issues, self.terminals, self.live, self.facts = [], [], set(), {}
        self.files, self.reviews, self.updates = {}, [], []

    def stream(self, *terminals, parent=None, status="open"):
        """Each terminal is (provider, whether it lives, what the tables say of it)."""
        key = f"{self.name}-{len(self.issues)}"
        self.issues.append(dict(id=key, title="Stream", status=status, metadata=dict(
            folder="/work", provider="claude", **({"parentStream": parent} if parent else {}))))
        for number, (provider, live, facts) in enumerate(terminals):
            terminal = f"{key}-t{number}" if number else key
            self.terminals.append((terminal, key, provider, "T"))
            self.facts[terminal] = facts
            if live:
                self.live.add(terminal)
        return key


def facts(state=None, detail="Text.", *, session="s", transcript=None, reason=None, about=None, error=None, tool=None, agents=(),
          children=(), closed=False, stored=()):
    """What the tables hold of a terminal. `about` is the detail that the reason was written for, else its own, and `stored`
    the transcripts of its conversations that the bridge has seen."""
    return dict(activity=state and (session, state, detail, transcript), reason=reason and (about or detail or "", reason),
                error=error, tool=tool, agents=agents, children=children, closed=closed, stored=stored)


def variants(state):
    """The ways in which a row can be read."""
    capture = "Reviewer could not capture this change: no space."
    return [facts(state), facts(state, tool=("s", "Reading a.md", 5.5)), facts(state, tool=("old", "Reading b.md", 6.0)),
            *(facts(state, reason=reason) for reason in (Reason.QUESTION, Reason.PERMISSION, Reason.ERROR, Reason.LIMIT, Reason.REVIEWING)),
            facts(state, reason=Reason.ERROR, about="Another text."), facts(state, reason=Reason.REVIEWING, about="Another text."),
            facts(state, error="Text."), facts(state, error="Another text."), facts(state, reason=Reason.QUESTION, error="Text."),
            facts(state, "Claude stopped with an error."), facts(state, "Codex encountered an error."),
            facts(state, capture), facts(state, capture, reason=Reason.ERROR), facts(state, None), facts(state, "", session=None)]


def groups():
    one = Group("one")
    for live, state in itertools.product((True, False), STATES):
        for said in variants(state):
            one.stream(("claude", live, said))
        for provider in ("codex", "agy", "opencode", "shell"):
            for number in (0, 1, 5, 7):
                one.stream((provider, live, variants(state)[number]))
    for provider, live in itertools.product(("claude", "shell"), (True, False)):
        one.stream((provider, live, facts()))
    yield one

    more = Group("more")  # Which terminal speaks for the workstream.
    more.stream()
    for first, second in itertools.product((*STATES, None), repeat=2):
        more.stream(("claude", True, facts(first, "First.")), ("codex", True, facts(second, "Second.")))
        more.stream(("shell", True, facts(first, "First.")), ("claude", False, facts(second, "Second.")))
    more.stream(("claude", True, facts(State.WORKING)), status="closed")
    yield more

    for paused in (False, True):
        review = Group("paused" if paused else "review", paused)
        stages = [(status,) for status in REVIEW_STATUSES] + [(ReviewStatus.CHANGES_REQUESTED, ReviewStatus.REVIEWING),
                                                             (ReviewStatus.CHANGES_REQUESTED, ReviewStatus.FAILED)]
        for statuses, state in itertools.product(stages, STATES):
            for delivered in (0, 1, 2) if statuses == (ReviewStatus.CHANGES_REQUESTED,) else (0,):
                review.reviews.append((review.stream(("claude", True, facts(state))), "s", statuses, delivered))
        asked = (ReviewStatus.CHANGES_REQUESTED,)
        for session, live, closed in (("s", False, False), ("old", True, False), (None, True, False), ("s", True, True)):
            key = review.stream(("claude", live, facts(State.REVIEW, closed=closed)), ("shell", True, facts(State.READY)))
            review.reviews.append((key, session, asked, 0))
        review.reviews.append((review.stream(("claude", False, facts(State.REVIEW))), "s", asked, 0))
        key = review.stream(("claude", True, facts(State.REVIEW)))  # Only the owner's newest review waits.
        review.reviews += [(key, "s", asked, 0), (key, "s", asked, 0)]
        review.reviews.append((review.stream(("claude", True, facts(State.REVIEW)), status="closed"), "s", asked, 0))
        yield review

    sub = Group("sub")
    working, ready = ("claude", True, facts(State.WORKING)), ("claude", True, facts(State.READY))
    for state in STATES:
        for children in ((), (ready,), (working,), (working, ready, working)):
            for updates in (0, 1, 2):
                parent = sub.stream(("claude", True, facts(state)))
                sub.updates += [parent] * updates
                for child in children:
                    sub.stream(child, parent=parent)
    # A parent under a parent, listed after it and before it: each is read as the row before left it.
    top = sub.stream(ready)
    sub.stream(working, parent=sub.stream(ready, parent=top))
    later = f"sub-{len(sub.issues) + 2}"
    middle = sub.stream(ready, parent=later)
    sub.stream(working, parent=middle)
    assert sub.stream(ready) == later
    sub.stream(("claude", True, facts(State.WORKING)), parent=sub.stream(ready), status="closed")
    yield sub

    agents = Group("agents")
    known = [(session, f"known-{number}", role, state, None if number % 2 else "$HOME/none.jsonl")
             for number, (session, role, state) in enumerate(itertools.product(
                 ("s", "old"), ("Explore", None), (State.WORKING, State.NEEDS_YOU, State.FINISHED)))]
    metas = dict(file_works=dict(agentType="Plan", description="Plan it", finished=False), file_done=dict(finished=True),
                 file_new=dict(agentType="", description=""), file_text=None, file_row=dict(description="From the file", agentType="Two"),
                 file_ended=dict(finished=True), file_late=dict(finished=False))
    rows = [("s", name, "One", State.NEEDS_YOU, None) for name in ("file_row", "file_ended", "file_text")] + [
        ("s", "file_late", "One", State.FINISHED, None)]
    children = [("c2", "Second", "worker", State.WORKING), ("c1", "First", None, State.NEEDS_YOU), ("c3", None, "worker", State.FINISHED)]
    for live, state in itertools.product((True, False), (State.WORKING, State.REVIEW)):
        agents.stream(("claude", live, facts(state, agents=known, tool=("s", "subagent: Reading c.md", 7.25))))
        key = f"agents-{len(agents.issues)}"
        agents.stream(("claude", live, facts(state, agents=rows, transcript=f"$HOME/{key}/s.jsonl")))
        agents.stream(("claude", live, facts(state, stored=[("s", f"$HOME/{key}/s.jsonl"), ("old", f"$HOME/{key}/s.jsonl")])))
        for name, meta in metas.items():
            agents.files[f"{key}/s/subagents/agent-{name}.jsonl"] = "{}\n"
            agents.files[f"{key}/s/subagents/agent-{name}.meta.json"] = "no JSON" if meta is None else json.dumps(meta)
        agents.files[f"{key}/s/subagents/agent-only.jsonl"] = "{}\n"
        agents.files[f"{key}/s/subagents/other.jsonl"] = "{}\n"
        agents.stream(("codex", live, facts(state, children=children)), ("agy", live, facts(state)))
        agents.stream(("claude", live, facts(state, session="viewed", agents=known)))
    agents.files["views/viewed/x"] = ""
    yield agents


def write(db, home, facts):
    """Replace what the tables hold, as another process would find it."""
    for table in TABLES:
        db.execute(f"DELETE FROM {table}")
    here = lambda text: text and text.replace("$HOME", str(home))
    for key, said in facts.items():
        if said["activity"]:
            db.execute("INSERT INTO activity VALUES (?,?,?,?,?)", (key, *said["activity"][:3], here(said["activity"][3])))
        if said["reason"]:
            db.execute("INSERT INTO activity_reasons VALUES (?,?,?)", (key, *said["reason"]))
        if said["error"]:
            db.execute("INSERT INTO agent_errors VALUES (?,?)", (key, said["error"]))
        if said["tool"]:
            db.execute("INSERT INTO manager_tools VALUES (?,?,?,?)", (key, *said["tool"]))
        for session, agent, role, state, path in said["agents"]:
            db.execute("INSERT INTO agents VALUES (?,?,?,?,?,?,NULL)", (key, session, agent, role, state, here(path)))
        db.executemany("INSERT INTO codex_children VALUES (?,?,?,?,?)", [(key, *child) for child in said["children"]])
        db.executemany("INSERT INTO agent_sessions VALUES (?,?,?)", [(key, session, here(path)) for session, path in said["stored"]])
        if said["closed"]:
            db.execute("INSERT INTO closed_terminals VALUES (?)", (key,))
    db.commit()


def kept(row):
    only = lambda fields, names: {name: fields[name] for name in names if name in fields}
    for holder in [row, *row["terminals"]]:
        # Files come in the order of their folder, which is another one on every disk.
        holder["agents"] = sorted(holder["agents"], key=lambda agent: (agent["terminalID"], agent["id"]))
    return dict(only(row, ROW), terminals=[only(terminal, TERMINAL) for terminal in row["terminals"]],
                reviewHistory=[only(review, REVIEW) for review in row["reviewHistory"]])


def case(streams, home, group):
    for name, text in group.files.items():
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (WRITTEN, WRITTEN))
    # The first content: each terminal has what the tables will say of the one after it. Those that a review's workstream
    # closed are closed in both, because the bridge leaves them out of the row.
    keys = list(group.facts)
    before = {key: dict(group.facts[keys[(at + 1) % len(keys)]], closed=group.facts[key]["closed"]) for at, key in enumerate(keys)}
    with patch.object(streams.beads, "issues", lambda bridge: json.loads(json.dumps(group.issues))), \
            patch.object(streams, "terminals", lambda: set(group.live)), \
            patch.object(streams, "legacy_sessions", set), \
            patch.object(streams.tracker, "snapshots", lambda db, rows, now: [(None, [])] * len(rows)):
        with streams.database() as db:
            db.executemany("INSERT INTO workstream_terminals VALUES (?,?,?,?)", group.terminals)
            streams.manager_store.set_setting(db, "bot_paused:reviewer", "1" if group.paused else "0")
            for number, (stream, session, statuses, delivered) in enumerate(group.reviews, 1):
                db.execute("""INSERT INTO workstream_reviews (id,stream,owner,session,revision,packet,rules,created,delivered)
                              VALUES (?,?,?,?,'r','/none','',1,?)""", (number, stream, stream, session, delivered))
                for at, status in enumerate(statuses):
                    db.execute("INSERT INTO workstream_reviewers (terminal,review,provider,model,status) VALUES (?,?,?,'m',?)",
                               (f"review-{number}-{at}", number, ("claude", "codex")[at], status))
            db.executemany("INSERT INTO substream_events (parent,stream,kind,text,created) VALUES (?,'x','x','x',1)",
                           [(parent,) for parent in group.updates])
        turns = []
        for said in before, group.facts:
            with streams.database() as db:
                write(db, home, said)
                tables = {table: [list(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")] for table in TABLES}
            turns.append(dict(rows=[kept(row) for row in streams.streams()], tables=tables))
            with streams.database() as db:
                schema = [sql for table in TABLES for sql, in db.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))]
    text = json.dumps(dict(group=group.name, schema=schema, written=WRITTEN, files=group.files, turns=turns), ensure_ascii=False,
                      separators=(",", ":"))
    return text.replace(str(home), "$HOME")


def cases():
    for group in groups():
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            with patch.dict(os.environ, MERIDIAN_HOME=str(home)):
                import streams
            with patch.object(streams, "ROOT", home), patch.object(streams, "TERMINALS", home / "sockets"):
                yield case(streams, home, group)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("file", nargs="?", type=Path, default=CASES)
    options = parser.parse_args()
    found = "".join(text + "\n" for text in cases())
    if options.check:
        if not options.file.is_file() or options.file.read_text() != found:
            sys.exit(f"{options.file.name} is not what the bridge does today. Run scripts/probes/feed_cases.py, and see what changed.")
        print(f"{options.file.name} is what the bridge does today.")
        return
    options.file.write_text(found)
    rows = [len(json.loads(line)["turns"][0]["rows"]) for line in found.splitlines()]
    print(f"{sum(rows)} workstreams in {len(rows)} groups, {len(found) // 1024} KB")


if __name__ == "__main__":
    main()
