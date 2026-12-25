#!/usr/bin/env python3
"""Whether real prompts that carried a tell as a paste are recognised as Meridian's.

Reads the live database and Claude Code's transcripts, both read-only, and replays the prompts in memory. Prints
terminal ids and counts, never text. A tell matters only while it is a terminal's latest one, so few remain to check.
  /usr/bin/python3 scripts/probes/pasted_tells.py
"""
import json
import os
import re
import sqlite3
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
import manager_store as store

LIVE = Path.home() / "Library/Application Support/Meridian/activity.sqlite"


def prompts(transcript):
    with open(transcript, errors="replace") as lines:
        for line in lines:
            if "<pasted_content" not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            content = (entry.get("message") or {}).get("content") if entry.get("type") == "user" else None
            for text in [content] if isinstance(content, str) else [b.get("text") for b in content or []
                                                                    if isinstance(b, dict)]:
                if text and text.lstrip().startswith("<pasted_content"):
                    yield text


def letters(text):
    return re.sub(r"\W", "", text)


live = sqlite3.connect(f"file:{urllib.parse.quote(str(LIVE))}?mode=ro", uri=True, timeout=5)
db = sqlite3.connect(":memory:")
store.initialize(db)
known, missed, others, others_taken = 0, [], 0, []
for terminal, tell, transcript in live.execute("""SELECT t.terminal, t.tell_text, a.transcript FROM manager_terminals t
        JOIN activity a ON a.id=t.terminal WHERE t.tell_text IS NOT NULL AND a.transcript IS NOT NULL"""):
    if not os.path.isfile(transcript):
        continue
    for prompt in set(prompts(transcript)):
        store.note_tell(db, terminal, tell, now=100)
        ours = not store.record_user_prompt_time(db, terminal, prompt, now=110)
        if letters(tell) in letters(prompt):
            known += ours
            missed += [] if ours else [terminal]
        else:
            others += 1
            others_taken += [terminal] if ours else []
print(f"latest tells found inside a paste: {known + len(missed)}, recognised: {known}, missed: {missed}")
print(f"other pasted prompts in those terminals: {others}, wrongly taken for that tell: {others_taken}")
