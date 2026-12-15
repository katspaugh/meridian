#!/usr/bin/env python3
"""Show what the manager reads from a real Claude transcript: manager.conversation_tail() from the installed app.

    python3 scripts/probes/manager_tail.py TRANSCRIPT [RESOURCES]

Prints the transcript's raw peer rows (origin.kind == "peer": delivered messages and subagent hand-backs), then every
excerpt line that starts with "Peer message from", and whether any hand-back text reached the excerpt.
RESOURCES defaults to /Applications/Meridian.app/Contents/Resources.
"""
import json
import sys

transcript = sys.argv[1]
sys.path.insert(0, sys.argv[2] if len(sys.argv) > 2 else "/Applications/Meridian.app/Contents/Resources")
import manager  # noqa: E402

print("manager module:", manager.__file__)
for line in open(transcript):
    row = json.loads(line)
    origin = row.get("origin")
    if isinstance(origin, dict) and origin.get("kind") == "peer":
        print("raw peer row:", json.dumps(dict(timestamp=row.get("timestamp"), isMeta=row.get("isMeta"),
                                              name=origin.get("name"), handback=origin.get("handback", False),
                                              body=origin.get("body")), ensure_ascii=False)[:400])
excerpt = manager.conversation_tail(transcript, limit=10 ** 9)
for line in excerpt.split("\n"):
    if line.startswith("Peer message from"):
        print("excerpt line:", line[:400])
print("hand-back text in the excerpt:", "[Subagent hand-back]" in excerpt)
