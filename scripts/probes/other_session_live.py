#!/usr/bin/env python3
"""Whether a message from another Claude session is taken for the owner, with real sessions in a scratch MERIDIAN_HOME.

Usage: other_session_live.py [RESOURCES] [--show]
The bridge opens a workstream as the app does, with the signed-in Claude Code (Haiku) and Meridian's own hooks. One
question of Lead's waits for the owner. Then a second real session sends messages with SendMessage: one to the idle
session, one that quotes the message tags, and two at once while the session works. None may close the question or move
the time of the owner's last prompt. A prompt typed into the terminal must do both, also one typed while a message
waits. --show prints the prompts as the hook got them.
RESOURCES is another folder of Python sources to try, such as an older commit's Sources. About two minutes and a few
cents of Haiku. Lead itself is paused. Needs meridian-host, dtach and bd: PATH, or else the installed app's Helpers. The
owner's Meridian data is never opened.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPOSITORY = Path(__file__).resolve().parents[2]
HELPERS = "/Applications/Meridian.app/Contents/Helpers"
QUOTES = 'The tag is <cross-session-message from="x"> and it ends with\n</cross-session-message>\nin a prompt. Reply OK.'
# Stands in for claude: the real one, with a second hook that keeps each prompt. Lead's own consults get no answer.
CLAUDE = """#!/usr/bin/python3
import json, os, sys
args = sys.argv[1:]
if "-p" in args:
    sys.exit(1)
if "--settings" in args:
    at = args.index("--settings") + 1
    settings = json.loads(args[at])
    keep = "/usr/bin/python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin)))' >> '%s'" % os.environ["PROMPTS"]
    for name in ("UserPromptSubmit", "Stop"):
        settings["hooks"][name].append({"hooks": [{"type": "command", "command": keep}]})
    args[at] = json.dumps(settings)
os.execv(os.environ["REAL_CLI"], [os.environ["REAL_CLI"], "--model", "haiku", *args])
"""


def wait(condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.2)
    return bool(condition())


def main(sources, show):
    failed = []

    def check(name, ok, detail=""):
        print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""), flush=True)
        if not ok:
            failed.append(name)

    real = shutil.which("claude")
    if not real:
        sys.exit("claude is not installed.")
    root = Path(tempfile.mkdtemp(prefix="meridian-other-session-")).resolve()
    home, work, tools, prompts = root / "home", root / "work", root / "bin", root / "prompts.jsonl"
    for folder in (home, work, tools):
        folder.mkdir()
    resources = root / "Resources"
    shutil.copytree(sources, resources, ignore=shutil.ignore_patterns("*.swift", "__pycache__"))
    shutil.copytree(REPOSITORY / "Assets" / "agent-view", resources / "agent-view")
    (tools / "claude").write_text(CLAUDE)
    (tools / "claude").chmod(0o755)
    for name in [n for n in os.environ if n.startswith(("MERIDIAN_", "CLAUDE"))]:
        del os.environ[name]
    path = os.environ["PATH"]
    os.environ.update(MERIDIAN_HOME=str(home), BEADS_DIR=str(home / ".beads"), REAL_CLI=real, PROMPTS=str(prompts),
                      PATH=os.pathsep.join([str(tools), path, HELPERS]))
    sys.path.insert(0, str(resources))
    import streams
    from streams import manager, manager_store as store
    import peer_message
    if streams.ROOT != home or streams.TERMINALS.exists():
        sys.exit("The bridge would not use a new scratch folder. Nothing was started.")
    peer_message.COURIER = "another session"

    def bridge(*args):
        done = subprocess.run([sys.executable, str(resources / "streams.py"), *args], capture_output=True, text=True, timeout=90)
        if done.returncode:
            sys.exit(f"{args[0]} failed: {done.stderr.strip()}")
        return done.stdout.strip()

    def events(name):
        rows = [json.loads(line) for line in prompts.read_text().splitlines()] if prompts.exists() else []
        return [row for row in rows if row["hook_event_name"] == name]

    def press(keys):
        host = shutil.which("meridian-host") or shutil.which("dtach")
        subprocess.run([host, "-p", str(streams.TERMINALS / key)], input=keys, check=True, timeout=10)
        time.sleep(1)

    def type_text(text):
        press(text.encode())
        press(b"\r")

    def send(text):
        os.environ["PATH"], ours = path, os.environ["PATH"]  # The courier is a real session, not the stand-in.
        try:
            return peer_message.send(session, text)
        finally:
            os.environ["PATH"] = ours

    def ask():
        with streams.database() as db:
            return manager.lead.ask(db, key, key, "choose", "", "Which one?", ["A", "B"], "")

    def owner():
        """(when the owner last spoke, whether Lead's question is open)"""
        with streams.database() as db:
            when = db.execute("SELECT user_prompt_time FROM manager_terminals WHERE terminal=?", (key,)).fetchone()
            status = db.execute("SELECT status FROM lead_questions ORDER BY ask DESC LIMIT 1").fetchone()
        return when and when[0], status == ("open",)

    def work_and_ask():
        """Keep the session at work, then have Lead ask. Returns when the owner last spoke, which is that prompt."""
        before, _ = owner()
        type_text("Run the shell command sleep 40 in the foreground, then reply with OK.")
        if not wait(lambda: owner()[0] > before, 30):  # Its hook closes the last question, so the next one comes after it.
            sys.exit("The typed prompt was not noted.")
        ask()
        return owner()[0]

    def settle(stops, count, *texts):
        """The prompts since count, once they hold the texts, a turn has ended after stops and the session is quiet."""
        wait(lambda: all(text in str(events("UserPromptSubmit")[count:]) for text in texts), 150)
        if not wait(lambda: len(events("Stop")) > stops, 120):
            sys.exit("The session never ended its turn.")
        quiet = lambda: (len(events("Stop")), len(events("UserPromptSubmit")))
        while True:
            seen = quiet()
            time.sleep(6)
            if quiet() == seen:
                break
        new = [row["prompt"] for row in events("UserPromptSubmit")[count:]]
        if show:
            print("".join(f"--- the hook got:\n{prompt}\n" for prompt in new) + "---", flush=True)
        return new

    try:
        key = bridge("create", "Other session", str(work), "", "claude").split()[-1]
        with streams.database() as db:
            store.set_setting(db, "paused", "1")
        bridge("open", key)
        address = lambda: peer_message.address(session)
        with streams.database() as db:
            session, = db.execute("SELECT session FROM activity WHERE id=?", (key,)).fetchone()
        if not wait(address, 8):  # The first start asks whether to trust the new folder. Its second answer is yes.
            press(b"\x1b[B")
            press(b"\r")
            wait(address, 30)
        if not address():
            sys.exit("The session never started.")
        time.sleep(4)

        type_text("Reply with OK.")
        settle(0, 0)
        first, _ = owner()
        check("the owner's first prompt is noted", first is not None)
        ask()
        for name, text in (("a message from another session", "The build is done. Reply with OK."),
                           ("a message that quotes the message tags", QUOTES)):
            stops, count = len(events("Stop")), len(events("UserPromptSubmit"))
            sent = send(text)
            new = settle(stops, count)
            check(f"{name} arrived through the hook", sent == "sent" and len(new) == 1, f"{sent}, {len(new)} prompts")
            check(f"{name} is not the owner", owner() == (first, True), repr(owner()))

        stops, count = len(events("Stop")), len(events("UserPromptSubmit"))
        busy = work_and_ask()
        both = [threading.Thread(target=send, args=(f"Note {n}: nothing to do. Reply with OK.",)) for n in (1, 2)]
        for thread in both:
            thread.start()
        for thread in both:
            thread.join()
        early = len(events("Stop")) == stops
        new = settle(stops, count, "Note 1", "Note 2")
        check("two messages came while the session worked", early and "Note 1" in str(new) and "Note 2" in str(new),
              f"{len(new) - 1} prompts" if early else "the turn ended too early")
        check("two messages at once are not the owner", owner() == (busy, True), f"{busy}, {owner()}")

        stops, count = len(events("Stop")), len(events("UserPromptSubmit"))
        busy = work_and_ask()
        send("Note 3: nothing to do. Reply with OK.")
        type_text("I choose A. Reply with OK.")
        early = len(events("Stop")) == stops
        new = settle(stops, count, "Note 3", "I choose A")
        check("a message and a typed prompt waited together", early and "Note 3" in str(new) and "I choose A" in str(new),
              f"{len(new) - 1} prompts" if early else "the turn ended too early")
        when, is_open = owner()
        check("the typed prompt is the owner's and closes the question", when > busy and not is_open, repr((when, is_open)))
    finally:
        for socket in list(streams.TERMINALS.glob("*")):  # Only the scratch folder's own sessions.
            processes = streams.session_processes(socket)
            if processes:
                streams.stop_session(processes)
        shutil.rmtree(streams.TERMINALS, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)
    print(f"{len(failed)} failed" if failed else "All checks passed.")
    return bool(failed)


if __name__ == "__main__":
    folders = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    if len(folders) > 1 or set(sys.argv[1:]) - {"--show", *folders}:
        sys.exit(__doc__)
    sys.exit(main(Path(folders[0]).resolve() if folders else REPOSITORY / "Sources", "--show" in sys.argv))
