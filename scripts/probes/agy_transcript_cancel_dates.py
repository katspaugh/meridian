#!/usr/bin/env python3
"""Checks Meridian's transcript cancel rule against transcripts the real agy wrote.

For each ~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl whose last step is
canceled, it takes the turn's start as that turn's USER_INPUT time and asks agy_session.canceled_since whether
the cancel belongs to a turn started then (expected yes) and to one started a minute later (expected no).
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[2] / "Sources"))
import agy_session

failed = checked = 0
for path in sorted(Path.home().glob(".gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl")):
    found = agy_session.steps(path)
    if not found or found[-1].get("status") != "CANCELED":
        continue
    prompts = [step for step in found if step.get("type") == "USER_INPUT"]
    if not prompts:
        continue
    began = datetime.fromisoformat(prompts[-1]["created_at"].replace("Z", "+00:00")).timestamp()
    this_turn = agy_session.canceled_since(path, began + 0.9)
    next_turn = agy_session.canceled_since(path, began + 60)
    ok = this_turn and not next_turn
    checked += 1
    failed += not ok
    print(("PASS " if ok else "FAIL ") + path.parts[-4], "prompt", prompts[-1]["created_at"],
          "canceled", found[-1]["type"], found[-1]["created_at"], "this turn:", this_turn, "a minute later:", next_turn)
print(checked, "checked,", failed, "failed")
sys.exit(1 if failed or not checked else 0)
