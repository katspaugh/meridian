#!/usr/bin/env python3
"""Whether an agent that "Needs you" takes a message, with a real Claude session in a scratch MERIDIAN_HOME.

Usage: asked_agent_live.py [RESOURCES]
The bridge opens a workstream as the app does, with the signed-in Claude Code (Haiku), Meridian's own hooks and this
checkout's core, which owns the terminals' states (build it first: cargo build -p meridian-cli in core). The
agent ends its turn, and Lead (a stand-in that always asks) puts a question to the owner. A message sent with
manager-tell, with manager-message, the call behind a card's button, and with github-handoff, the call behind "Address
with agent", must reach the agent, and Lead's question must stay open. Then the agent
opens a real AskUserQuestion dialog: neither call may type into it, and it must stay open. Last, a subagent in the
background asks for a permission after the agent's own turn has ended: that dialog must stay open too.
RESOURCES is another folder of Python sources to try, such as an older commit's Sources. About two minutes and a few cents
of Haiku. Needs meridian-host or dtach, and bd: PATH, or else the installed app's Helpers. The owner's Meridian data is
never opened, and nothing is sent to GitHub.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

REPOSITORY = Path(__file__).resolve().parents[2]
HELPERS = "/Applications/Meridian.app/Contents/Helpers"
PULL = "https://github.com/example/project/pull/1"
# Stands in for claude: Lead's consult gets a question for the owner, and every session is the real one.
CLAUDE = """#!/usr/bin/python3
import json, os, sys
args = sys.argv[1:]
if "-p" in args:
    ask = {"verdict": "ask", "summary": "Which host?", "message": "", "ask": {"summary": "Which host?", "options": [],
                                                                               "recommendation": ""}}
    print(json.dumps({"result": json.dumps(ask), "is_error": False}))
    sys.exit()
os.execv(os.environ["REAL_CLI"], [os.environ["REAL_CLI"], "--model", "haiku", *args])
"""


def wait(condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return bool(condition())


def main(sources):
    failed = []

    def check(name, ok, detail=""):
        print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""), flush=True)
        if not ok:
            failed.append(name)

    real = shutil.which("claude")
    if not real:
        sys.exit("claude is not installed.")
    root = Path(tempfile.mkdtemp(prefix="meridian-asked-agent-")).resolve()
    home, work, tools, resources = root / "home", root / "work", root / "bin", root / "Resources"
    for folder in (home, work, tools):
        folder.mkdir()
    (work / ".claude").mkdir()  # Whatever the owner's own settings allow, this command opens a dialog.
    (work / ".claude/settings.json").write_text(json.dumps(dict(permissions=dict(ask=["Bash(touch:*)"]))))
    shutil.copytree(sources, resources, ignore=shutil.ignore_patterns("*.swift", "__pycache__"))
    shutil.copytree(REPOSITORY / "Assets" / "agent-view", resources / "agent-view")
    core = root / "Helpers" / "meridian"  # Beside Resources, as in the app.
    core.parent.mkdir()
    shutil.copy2(REPOSITORY / "core/target/debug/meridian", core)
    (tools / "claude").write_text(CLAUDE)
    (tools / "claude").chmod(0o755)
    for name in [n for n in os.environ if n.startswith(("MERIDIAN_", "CLAUDE"))]:
        del os.environ[name]
    os.environ.update(MERIDIAN_HOME=str(home), BEADS_DIR=str(home / ".beads"), REAL_CLI=real,
                      PATH=os.pathsep.join([str(tools), os.environ["PATH"], HELPERS]))
    sys.path.insert(0, str(resources))
    import streams
    from streams import manager_store as store
    import peer_message
    if streams.ROOT != home or streams.TERMINALS.exists():
        sys.exit("The bridge would not use a new scratch folder. Nothing was started.")

    def bridge(*args):
        return subprocess.run([sys.executable, str(resources / "streams.py"), *args], capture_output=True, text=True, timeout=90)

    def done(*args):
        result = bridge(*args)
        if result.returncode:
            sys.exit(f"{args[0]} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def press(keys):
        host = shutil.which("meridian-host") or shutil.which("dtach")
        subprocess.run([host, "-p", str(streams.TERMINALS / key)], input=keys, check=True, timeout=10)
        time.sleep(1)

    def shown():
        with streams.database() as db:
            return db.execute("SELECT state, detail FROM activity WHERE id=?", (key,)).fetchone()

    def transcript():
        with streams.database() as db:
            path, = db.execute("SELECT transcript FROM activity WHERE id=?", (key,)).fetchone()
        return [json.loads(line) for line in Path(path).read_text().splitlines()] if path and Path(path).is_file() else []

    def said(text):
        """Whether the agent itself wrote text: its transcript, not its screen."""
        return any(row.get("type") == "assistant" and text in json.dumps(row) for row in transcript())

    def dialog():
        """"open" while the agent's question dialog has no answer, "answered" after it, None before."""
        blocks = [block for row in transcript() for block in (row.get("message") or {}).get("content") or []
                  if isinstance(block, dict)]
        calls = {b["id"] for b in blocks if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion"}
        if not calls:
            return None
        return "answered" if any(b.get("tool_use_id") in calls for b in blocks) else "open"

    def asked():
        return wait(lambda: shown() == ("Needs you", "Which host?"), 60)

    def handoff(word):
        return bridge("github-handoff", key, key, "thread", PULL, "a.py:1", f"Reviewer\nReply with only the word {word}.",
                      PULL + "#discussion_r1")

    def question():
        """Lead's one question and when the owner last spoke: neither may change with a message that is no answer."""
        with streams.database() as db:
            return (db.execute("SELECT ask, status FROM lead_questions ORDER BY ask").fetchall(),
                    db.execute("SELECT user_prompt_time FROM manager_terminals WHERE terminal=?", (key,)).fetchone()[0])

    def last(result):
        return f"exit {result.returncode} {(result.stderr.strip().splitlines() or [''])[-1]}".strip()

    streams.database().close()
    serving = subprocess.Popen([core, "serve"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        def owner():
            with streams.database() as db:
                return db.execute("SELECT owner FROM activity_owner").fetchone()
        wait(lambda: subprocess.run([core, "status"], capture_output=True).stdout == b"Running\n", 10)
        check("the core owns the terminals' states", owner() == ("core",), repr(owner()))
        key = done("create", "Asked agent", str(work), "", "claude").split()[-1]
        with streams.database() as db:
            store.set_setting(db, "paused", "0")
        done("open", key)
        with streams.database() as db:
            session, = db.execute("SELECT session FROM activity WHERE id=?", (key,)).fetchone()
        if not wait(lambda: peer_message.address(session), 8):  # It asks whether to trust the new folder.
            press(b"\x1b[B")
            press(b"\r")
            if not wait(lambda: peer_message.address(session), 30):
                sys.exit("The session never started.")
        time.sleep(4)

        press(b"Reply with only the word ALPHA.")
        press(b"\r")
        check("the agent ended its turn and Needs you", asked(), repr(shown()))
        row = next(t for r in json.loads(done("list")) for t in r["terminals"] if t["id"] == key)
        check("the app's row says it takes a message", row["state"] == "Needs you" and row.get("takesPrompt") is True,
              f"state={row['state']} takesPrompt={row.get('takesPrompt')}")

        waiting = question()
        check("Lead's question is open", [status for _, status in waiting[0]] == ["open"], repr(waiting))

        sent = bridge("manager-tell", key, "Reply with only the word BRAVO.")
        check("manager-tell is accepted", sent.returncode == 0, last(sent))
        check("the agent answered it", sent.returncode == 0 and wait(lambda: said("BRAVO"), 60) and asked(), repr(shown()))

        button = dict(label="Go on", action="tell", terminal=key, value="Reply with only the word ECHO.")
        with streams.database() as db:
            streams.manager.accept_messages(db, dict(messages=[dict(stream=key, terminal=key, kind="next", text="Go on?",
                                                                    newSubject=False, buttons=[button])]),
                                            json.loads(done("list")), "sweep", key)
            card, = store.messages(db)
        sent = bridge("manager-message", str(card["id"]), str(card["revision"]), "tell", "0")
        accepted = sent.returncode == 0 and json.loads(sent.stdout) == {"ok": True}
        check("the card's button is accepted", accepted, sent.stdout.strip() or last(sent))
        check("the agent answered the card", accepted and wait(lambda: said("ECHO"), 60) and asked(), repr(shown()))
        check("the question is still open", question() == waiting, repr(question()))

        sent = handoff("CHARLIE")
        check("the pull request handoff is accepted", sent.returncode == 0, last(sent))
        check("the agent took it up", sent.returncode == 0 and wait(lambda: shown()[0] == "Working" or said("CHARLIE"), 20),
              repr(shown()))
        check("the question is open after it too", question() == waiting, repr(question()))
        if sent.returncode == 0:
            # Reading the reference file outside the workstream may open a permission dialog. Escape ends either way.
            wait(lambda: said("CHARLIE") or shown()[1] != "Which host?" and shown()[0] == "Needs you", 40)
            if not said("CHARLIE"):
                press(b"\x1b")
                time.sleep(2)

        press(b"Use the AskUserQuestion tool now to ask me: Tea or coffee? Do nothing else.")
        press(b"\r")
        opened = wait(lambda: dialog() == "open" and shown()[0] == "Needs you", 60)
        check("a real dialog is open and Needs you", opened, repr(shown()))
        for name, sent in (("manager-tell", bridge("manager-tell", key, "Reply with only the word DELTA.")),
                           ("the pull request handoff", handoff("DELTA"))):
            check(f"{name} is refused at the dialog", sent.returncode != 0, last(sent))
        time.sleep(3)
        check("the dialog is still open", dialog() == "open", f"{dialog()}, {shown()}")

        press(b"\x1b")
        time.sleep(2)
        outside = root / "outside.txt"
        press(b"Call the Agent tool once, with run_in_background true and this prompt: Run the Bash command "
              b"'sleep 12; touch " + str(outside).encode() + b"' once, then stop. Then end your turn at once with the word FOXTROT.")
        press(b"\r")

        def subagents():
            with streams.database() as db:
                return [state for state, in db.execute("SELECT state FROM agents WHERE stream=?", (key,))]
        works = wait(lambda: "Working" in subagents() and said("FOXTROT") and shown() == ("Needs you", "Which host?"), 40)
        sent = bridge("manager-tell", key, "Reply with only the word GOLF.")
        check("manager-tell is refused while the subagent works", works and sent.returncode != 0,
              f"{last(sent)}, {subagents()}, {shown()}")
        opened = wait(lambda: "Needs you" in subagents() and said("FOXTROT") and shown()[0] == "Needs you", 60)
        check("a background subagent's dialog is open", opened, f"{subagents()}, {shown()}")
        sent = bridge("manager-tell", key, "Reply with only the word GOLF.")
        check("manager-tell is refused at the subagent's dialog", sent.returncode != 0, f"{last(sent)}, {shown()}")
        time.sleep(3)
        check("the subagent's dialog is still open", "Needs you" in subagents() and not outside.exists(), f"{subagents()}, {shown()}")
    finally:
        for socket in list(streams.TERMINALS.glob("*")):  # Only the scratch folder's own sessions.
            processes = streams.session_processes(socket)
            if processes:
                streams.stop_session(processes)
        serving.stdin.close()
        serving.wait(timeout=10)
        shutil.rmtree(streams.TERMINALS, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)
    print(f"{len(failed)} failed" if failed else "All checks passed.")
    return bool(failed)


if __name__ == "__main__":
    if len(sys.argv) > 2 or sys.argv[1:2] and sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]).resolve() if sys.argv[1:] else REPOSITORY / "Sources"))
