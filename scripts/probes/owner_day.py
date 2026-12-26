#!/usr/bin/env python3
"""Sends every recorded event through the core as the owner, and compares the rows with those Python left.

Usage: owner_day.py MERIDIAN REPLAY EVENTS…     (both binaries built; EVENTS: private copies of events/*.jsonl)

A running `meridian serve` owns a new database in a temporary home. For each line of the log:

1. the event goes to the core's socket as `meridian hook` sends it;
2. where the core leaves it to Python, the real `streams._hook` handles it, with the decision, the captured turn and the
   time that the log recorded in place of asking a model, git, bd or a transcript. What it writes goes to the core;
3. all rows of the terminal, and of the subagent, are compared with the line's `after`;
4. at the end the event log that the core wrote must hold one line for each event sent, in that order, with the event as
   it was sent, the rows before and after it, and the decision and handoff that Python took.

The rows a line found (`before`) are the ones of the line that was written before it, except where another process wrote
in between; those rows are written first, as that process did, and counted by what `replay` says of them. Changes that
Meridian recorded itself are such writes too, and so are the events of other agents, which owner_replay sends.

Two hooks that ran at the same time each logged what both had written, which no order of the lines gives. Such a
difference is explained only when another hook of the terminal ran at that time, `replay` explains the line, by running
the reducer for both, and each value that differs is the one that the core writes for that other line, which is named.
The rows that `replay` calls unrecorded are listed apart: no line says who wrote them. To hide nothing, the rows that the core made are also written as a log of single events,
and `replay` must find them equal to the reducer's.

Every event is sent as one of this moment, in the order of the log: the core takes an event that is older than what it
last wrote for the terminal as late. What it does with those is in owner_replay, which keeps the times.

Prints counts, and for a difference the line, the terminal, the event's name and the fields: no text of an event. Exits
with 1 unless every difference is explained.
"""
import collections
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

CUT = "…[cut]"
FIELDS = dict(activity=("session", "state", "detail", "transcript"), reason=("reason detail", "reason"),
              tool=("tool session", "tool"), agent=("role", "agent state", "path", "result"))


def same(one, other):
    """Whether two values are the same as far as the event log kept them."""
    if one == other:
        return True
    if not isinstance(one, str) or not isinstance(other, str) or CUT not in (one[-len(CUT):], other[-len(CUT):]):
        return False
    one, other = (text[:-len(CUT)] if text.endswith(CUT) else text for text in (one, other))
    return one.startswith(other) or other.startswith(one)


def differing(one, other):
    found = []
    for name, columns in FIELDS.items():
        mine, theirs = one.get(name), other.get(name)
        if (mine is None) != (theirs is None):
            found.append(name)
        elif mine is not None:
            found += [column for column, a, b in zip(columns, mine, theirs) if not same(a, b)]
    return found


def value(rows, field):
    """What the rows have for a field as `differing` names it."""
    for name, columns in FIELDS.items():
        if field == name:
            return rows.get(name) is not None
        if field in columns:
            return rows[name][columns.index(field)] if rows.get(name) else None


def write(db, line, rows):
    """Give the terminal these rows, as a process of the previous version does: directly."""
    key, agent = line["terminal"], line["event"].get("agent_id")
    with db:
        for table, column in (("activity", "id"), ("activity_reasons", "id"), ("manager_tools", "terminal")):
            db.execute(f"DELETE FROM {table} WHERE {column}=?", (key,))
        if rows.get("activity"):
            db.execute("INSERT INTO activity VALUES (?,?,?,?,?)", (key, *rows["activity"]))
        if rows.get("reason"):
            db.execute("INSERT INTO activity_reasons (id,detail,reason) VALUES (?,?,?)", (key, *rows["reason"]))
        if rows.get("tool"):
            db.execute("INSERT INTO manager_tools VALUES (?,?,?,0)", (key, *rows["tool"]))
        if agent:
            db.execute("DELETE FROM agents WHERE stream=? AND session=? AND agent=?", (key, line["session"], agent))
            if rows.get("agent"):
                role, state, path, result = rows["agent"]
                db.execute("INSERT INTO agents (stream,session,agent,role,state,path,result) VALUES (?,?,?,?,?,?,?)",
                           (key, line["session"], agent, role, state, path, result))


def judged(replay, files):
    """The lines whose rows `replay` cannot explain, those it calls unrecorded, and what it says at the end."""
    said = subprocess.run([replay, *files], capture_output=True, text=True).stdout.splitlines()
    lines = {True: set(), False: set()}
    for text in said:
        if found := re.match(r"(\S+\.jsonl):(\d+) \S+ \S+: (unrecorded )?", text):
            lines[bool(found[3])].add((found[1], int(found[2])))
    return lines[False], lines[True], said[-1]


def together(files):
    """The lines during which other hooks of the same terminal ran, and those."""
    spans, found = collections.defaultdict(list), collections.defaultdict(set)
    for file in files:
        for number, text in enumerate(open(file), 1):
            line = json.loads(text)
            spans[line["terminal"]].append((line["time"], line["time"] + (line.get("seconds") or 0), (Path(file).name, number)))
    for lines in spans.values():
        lines.sort()
        for index, (_, end, place) in enumerate(lines):
            for start, _, other in lines[index + 1:]:
                if start > end:
                    break
                found[place].add(other)
                found[other].add(place)
    return found


def main(meridian, replay, *files):
    meridian, replay = str(Path(meridian).resolve()), str(Path(replay).resolve())
    files = [str(Path(file).resolve()) for file in files]
    counts, left, nobodys, others_made, started = collections.Counter(), [], [], [], time.monotonic()
    unlike, unrecorded, _ = judged(replay, files)
    beside = together(files)
    with tempfile.TemporaryDirectory(prefix="owner-day-") as home:
        os.environ.update(HOME=home, MERIDIAN_HOME=home)
        for name in ("MERIDIAN_TERMINAL", "MERIDIAN_EVENT_LOG"):
            os.environ.pop(name, None)
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
        import activity_writes
        import core_client
        import event_log
        import manager
        import streams
        home, silent, seen, last, sent, wrote = Path(home), [], set(), {}, [], {}
        with contextlib.closing(streams.database()):
            pass  # Version 3, as Python makes it.
        core = subprocess.Popen([meridian, "serve"], stdin=subprocess.PIPE)
        while not (home / "core.sock").exists():
            assert core.poll() is None, "The core has ended."
            time.sleep(0.02)
        line = {}

        def captured(key, sid, detail, *_, **__):
            found = line.get("handoff") or {}
            return found.get("state") or "Review", found.get("detail", detail)
        stands = [patch.object(streams, "capture_handoff", captured), patch.object(streams, "agent_context", lambda *_: ""),
                  patch.object(streams.checkpoints, "boundary"), patch.object(streams.links, "tool_result"),
                  patch.object(streams.tracker, "guarded"), patch.object(streams.linear, "remember_stopped_question"),
                  patch.object(streams.scoped_rules, "claude_output", lambda *args: args[-1]),
                  patch.object(activity_writes.trace, "record",
                               lambda text: silent.append(text) if text.startswith("the core did not") else None)]
        single = home / "single.jsonl"
        try:
            with contextlib.closing(streams.database()) as db, open(single, "w") as made:
                for stand in stands:
                    stand.start()
                for file in files:
                    for number, text in enumerate(open(file), 1):
                        line.clear()
                        line.update(json.loads(text))
                        counts["lines"] += 1
                        key, event, place = line["terminal"], line["event"], (Path(file).name, number)
                        about = key, line["session"], event.get("agent_id")
                        if "before" not in line or line.get("failed"):
                            counts["without rows, or failed in Python"] += 1
                            continue
                        found = event_log.rows(db, *about)
                        if differing(found, line["before"]):
                            if place in unrecorded:
                                nobodys.append((place, differing(found, line["before"])))
                            else:
                                counts["found rows that are not those of the line before it"] += 1
                            others = [field for field in differing(found, line["before"]) if field not in FIELDS["agent"] + ("agent",)]
                            why = (None if place in unrecorded else
                                   "the terminal's rows from before the log" if key not in last else
                                   "the subagent's row from before the log" if not others and about not in seen else
                                   "Python's rows after an explained difference" if not differing(last[key], dict(line["before"], agent=None)) else
                                   "another hook ran at the same time" if place in beside else "UNKNOWN")
                            if why:
                                counts["... " + why] += 1
                            if why == "UNKNOWN":
                                left.append(place)
                                print(f"{place[0]}:{number} {key} found rows that no line explains")
                            write(db, line, line["before"])
                            found = event_log.rows(db, *about)
                        seen.add(about)
                        last[key] = dict(line["after"], agent=None)
                        if line["provider"] != "claude":
                            counts["not a Claude hook, written as it was"] += 1
                            wrote[place] = line["after"]
                            write(db, line, line["after"])
                            continue
                        now = time.time()
                        name = f"{now:.6f}-{os.getpid()}"
                        hook = {field: line[field] for field in ("version", "provider", "terminal", "session", "event")}
                        hook["time"] = now
                        expected = {field: hook[field] for field in ("version", "provider", "terminal", "session", "event")}
                        sent.append(((Path(file).name, number), dict(expected, version=event_log.VERSION, before=found)))
                        # A gate's decision is made before the core is asked; of these the log does not tell them apart.
                        answer = core_client._exchange(home / "core.sock", dict(id=name, hook=hook), time.monotonic() + 10)
                        if "done" in answer:
                            counts["settled by the core alone"] += 1
                        else:
                            assert answer == {"python": True, "kept": True}, answer
                            counts["answered by Python, written by the core"] += 1
                            taken = line.get("decision") or {}
                            held = manager.Outcome(taken.get("output"), taken.get("state"), taken.get("detail"))
                            os.environ["MERIDIAN_HOOK"] = f"{name} {now} 1.0"
                            with activity_writes.handling(key), contextlib.redirect_stdout(None), \
                                 event_log.Entry(streams, "claude", key, line["session"], dict(event), event_log.CLAUDE) as entry:
                                streams._hook(key, line["session"], dict(event), held)
                            sent[-1][1].update({field: entry.line[field] for field in ("decision", "handoff") if field in entry.line})
                        db.commit()
                        rows = event_log.rows(db, *about)
                        sent[-1][1]["after"] = wrote[place] = rows
                        fields = differing(rows, line["after"])
                        # Alone at its time, so that `replay` explains nothing by another event.
                        made.write(json.dumps(dict(line, time=counts["lines"], seconds=0, after=rows)) + "\n")
                        if not fields:
                            counts["the same rows as Python's"] += 1
                        elif place in beside and place not in unlike:
                            others_made.append((place, key, event["hook_event_name"], fields, line["after"]))
                        else:
                            left.append(place)
                            print(f"{place[0]}:{number} {key} {event['hook_event_name']}: {', '.join(fields)} NOT EXPLAINED")
                owner = db.execute("SELECT owner FROM activity_owner").fetchone()[0]
                turns = db.execute("SELECT count(*), sum(whole=2), sum(whole=1) FROM core_applied").fetchone()
        finally:
            for stand in stands:
                stand.stop()
            core.stdin.close()
            core.wait(10)
        logged = [json.loads(text) for path in sorted((home / "events").glob("*.jsonl")) for text in open(path)]
        unlogged = abs(len(logged) - len(sent))
        for (place, expected), found in zip(sent, logged):
            # The core settled it, and says that nobody took a decision.
            expected.setdefault("decision", dict(state=None, detail=None, output=None))
            took = found.pop("time", None), found.pop("seconds", None)
            if found != expected or None in took:
                unlogged += 1
                fields = sorted(field for field in {*found, *expected} if found.get(field) != expected.get(field))
                print(f"{place[0]}:{place[1]} {expected['terminal']}: the core's line differs in {', '.join(fields) or 'its time'}")
        alone, _, _ = judged(replay, [str(single)])
        spooled = list((home / "spool").glob("*")) if (home / "spool").exists() else []
    for place, key, name, fields, after in others_made:
        makers = {field: sorted(other for other in beside[place] if other in wrote
                                and same(value(wrote[other], field), value(after, field))) for field in fields}
        if all(makers.values()):
            counts["other rows, each value the one of a hook at the same time"] += 1
        else:
            left.append(place)
        said = "; ".join(f"{field} is that of line {found[0][1]}" if found else f"{field} NOT EXPLAINED" for field, found in makers.items())
        print(f"{place[0]}:{place[1]} {key} {name}: {said}")
    for place, fields in nobodys:
        print(f"{place[0]}:{place[1]} found {', '.join(fields)} that no line shows being written")
    print(f"{len(nobodys)} unrecorded changes, as `replay` calls them: no line shows who wrote them, and nothing here explains them. "
          "Their rows were written first, so the lines after them are compared all the same.")
    for what, count in sorted(counts.items(), key=lambda item: item[0].startswith("...")):
        print(f"{count:7} {what}")
    print(f"owner at the end: {owner}; {turns[0]} ids applied, {turns[1]} events told, {turns[2]} whole; "
          f"{len(silent)} commands without an answer, {len(spooled)} left in the spool")
    print(f"{len(logged)} lines in the core's event log for {len(sent)} events sent, {unlogged} missing, too many or different")
    print(f"{len(alone)} lines whose rows are not the reducer's")
    print(f"{len(left)} differences between the core's rows and Python's that no hook at the same time accounts for, {time.monotonic() - started:.0f} s")
    return bool(left or alone or unlogged or silent or spooled or owner != "core")


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
