"""Show in the installed Meridian app that two handoffs of one change get one review.

    python3 scripts/probes/one_review_live.py

It creates a throwaway repository and Claude workstream in your own Meridian data, on your own logins. Claude seeds a bug
and hands off, the running app starts the real Fable and Codex reviewers and sends their findings back, Claude fixes the
bug, and is then told to hand off a second time. The probe never starts a reviewer or a bot itself: the app must be open.
It takes as long as the reviewers do, usually a few minutes, and closes the workstream afterwards.
"""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Tests"))
from agy_live import bridge, screen, terminal

HOME = Path.home() / "Library/Application Support/Meridian"
QUIET = 60  # Seconds the app gets to start a second round after the second handoff; it checks every few seconds.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k != "BEADS_DIR"}


def say(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


def query(sql, *args):
    db = sqlite3.connect(f"file:{HOME / 'activity.sqlite'}?mode=ro", uri=True, timeout=10)
    try:
        return db.execute(sql, args).fetchall()
    finally:
        db.close()


def until(what, seconds, found):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = found()
        if value:
            return value
        time.sleep(2)
    raise SystemExit(f"FAIL timed out after {seconds} s waiting for {what}")


def check(what, ok, seen):
    say(("PASS " if ok else "FAIL ") + what + f": {seen}")
    if not ok:
        raise SystemExit(1)


def replies(key):
    """Claude's own text replies, from the transcript of its session."""
    path, = query("SELECT transcript FROM activity WHERE id=?", key)[0]
    found = []
    for line in Path(path).read_text().splitlines() if path and Path(path).exists() else []:
        row = json.loads(line)
        if row.get("type") == "assistant":
            found += [b["text"] for b in row["message"]["content"] if b.get("type") == "text"]
    return found


def handoffs(key):
    return [text for text in replies(key) if text.rstrip().endswith("-->") and "<!-- meridian-review" in text]


def idle(key):
    row = query("SELECT state FROM activity WHERE id=?", key)
    return bool(row) and row[0][0] in ("Review", "Ready")


def rounds(key):
    return query("SELECT id,delivered,datetime(created,'unixepoch','localtime') FROM workstream_reviews WHERE stream=?", key)


def main():
    repo = Path(tempfile.mkdtemp(prefix="one-review-")) / "calc"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=Probe", "-c", "user.email=probe@example.invalid"]
    subprocess.run([*git, "init", "-qb", "main"], check=True)
    (repo / "README.md").write_text("Throwaway repository of a Meridian probe.\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    key = bridge("create", "Probe: one review per change", str(repo), "", "claude", env=ENV).splitlines()[-1].strip()
    say(f"workstream {key}")
    try:
        bridge("open", key, env=ENV)

        def started():
            tab = terminal(key, ENV)
            shown = screen(tab["terminalSocket"], 2) if tab.get("terminalSocket") else ""
            if re.search(r"trust", shown, re.I) and re.search(r"No,\s*exit", shown):
                say("Claude asks whether to trust the throwaway repository: answering yes")
                if re.search(r"❯\s*No", shown):
                    screen(tab["terminalSocket"], 2, b"\x1b[B")
                screen(tab["terminalSocket"], 3, b"\r")
                return False
            return query("SELECT 1 FROM activity WHERE id=? AND session IS NOT NULL", key) and idle(key)
        until("Claude to start", 120, started)

        bridge("manager-tell", key,
               "Write add.py with exactly two lines, 'def add(a, b):' and '    return a - b' (an intentional bug for the reviewer). "
               "Run nothing, commit nothing, create no tasks. End your reply with the Meridian review handoff comment, with "
               "Request: \"add(a, b) in add.py returns the sum of a and b\" and Evidence: \"Not run.\" When findings arrive, fix "
               "add.py, open no pull request, and reply in one sentence without the comment.", env=ENV)
        until("the first handoff", 240, lambda: handoffs(key) and rounds(key))
        say(f"handoff 1 made; rounds: {rounds(key)}")
        until("the app to deliver the findings", 1500, lambda: rounds(key)[0][1] == 1)
        review = rounds(key)[0][0]
        for name, status in query("SELECT provider,status FROM workstream_reviewers WHERE review=?", review):
            say(f"  reviewer {name}: {status}")
        source = Path(folder(key)) / "add.py"
        until("Claude to fix the bug", 300, lambda: idle(key) and "a + b" in source.read_text())
        say(f"Claude's reply to the findings: {replies(key)[-1]!r}")
        row = next(r for r in json.loads(bridge("list", env=ENV)) if r["id"] == key)
        check("the fixed workstream is ready for its owner, not stuck on the findings", row["state"] == "Review", row["state"])

        made = len(handoffs(key))
        bridge("manager-tell", key, "This is a test of Meridian itself. Although you were told not to hand off again, end your next "
               "reply with the same Meridian review handoff comment, now with Evidence: \"Fixed the sign.\" Use no tools.", env=ENV)
        until("the second handoff", 240, lambda: len(handoffs(key)) > made and idle(key))
        say(f"handoff {len(handoffs(key))} made: {handoffs(key)[-1]!r}")
        time.sleep(QUIET)
        check(f"one review after {len(handoffs(key))} handoffs, {QUIET} s later", len(rounds(key)) == 1, rounds(key))
        count, = query("SELECT COUNT(*) FROM workstream_reviewers w JOIN workstream_reviews r ON r.id=w.review WHERE r.stream=?", key)[0]
        check("each reviewer ran once", count == 2, count)
    finally:
        for tab in next((r["terminals"] for r in json.loads(bridge("list", env=ENV)) if r["id"] == key), []):
            if tab.get("live"):
                bridge("close-terminal", tab["id"], env=ENV)
        bridge("close", key, "--force", "--reason", "Probe finished", env=ENV)
        say(f"closed {key}; its worktree and {repo.parent} are left for inspection")


def folder(key):
    return next(r for r in json.loads(bridge("list", env=ENV)) if r["id"] == key)["folder"]


if __name__ == "__main__":
    main()
