#!/usr/bin/env python3
"""One sweep of Lead over a copy of real data. Messages and restarts are stood in for, so no agent hears of it.

Usage: lead_sweep_copy.py HOME [SOURCES] [--size]
HOME is a copy made with scratch_home.py, plus a copy of activity.sqlite: never the live data folder. SOURCES is the
folder of the bridge to run, by default this checkout's. With --size the consult is skipped as well, and only the size
of its prompt is printed. Agents of the live app are not reachable from the copy, so every terminal shows as offline.
"""
import json
import os
from pathlib import Path
import sys
import time

LIVE = Path.home() / "Library/Application Support/Meridian"


def main(home, sources):
    if home == LIVE or not (home / "activity.sqlite").exists():
        sys.exit("Pass a copy of the data folder.")
    for name in [n for n in os.environ if n.startswith(("MERIDIAN", "MUXTEROID", "BEADS", "BD_"))]:
        del os.environ[name]
    os.environ.update(MERIDIAN_HOME=str(home), PATH="/Applications/Meridian.app/Contents/Helpers:" + os.environ["PATH"])
    sys.path.insert(0, str(sources))
    import streams
    manager = streams.manager
    acted, replies, consult = [], [], manager.brain.consult
    manager.tell = lambda bridge, terminal, text, **kwargs: acted.append(("tell", terminal, text)) or True
    manager.restart = lambda bridge, terminal: acted.append(("restart", terminal, "")) or True

    def timed(root, trigger, context, **kwargs):
        started = time.time()
        reply = None if "--size" in sys.argv else consult(root, trigger, context, **kwargs)
        print(f"prompt {len(context)} characters, consult {time.time() - started:.1f} s")
        replies.append(reply)
        return reply
    manager.brain.consult = timed

    def asks():
        with streams.database() as db:
            return {row[0]: row[1:] for row in
                    db.execute("SELECT id,stream,terminal,summary FROM manager_asks WHERE status='open'")}
    manager.state(streams)
    before, started = asks(), time.time()
    manager.sweep(streams)
    print(f"sweep {time.time() - started:.1f} s")
    if "--size" in sys.argv:
        return
    reply, after = replies[0] or {}, asks()
    print("briefing words:", len(str(reply.get("briefing")).split()))
    print("rows updated:", len(reply.get("commitments") or []), "| actions stood in for:", len(acted))
    print("open cards before:", len(before), "| closed:", len(before.keys() - after.keys()))
    print("cards added:", json.dumps([dict(card=after[i], older=[c[2] for c in before.values() if c[0] == after[i][0]])
                                      for i in sorted(after.keys() - before.keys())], indent=1, ensure_ascii=False))


if __name__ == "__main__":
    paths = [Path(a).resolve() for a in sys.argv[1:] if a != "--size"]
    if not paths:
        sys.exit(__doc__)
    main(paths[0], paths[1] if len(paths) > 1 else Path(__file__).resolve().parents[2] / "Sources")
