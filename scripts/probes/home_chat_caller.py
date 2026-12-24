#!/usr/bin/env python3
"""Who may save Lead's standing instructions, proved with real terminal sessions in a scratch MERIDIAN_HOME.

Usage: home_chat_caller.py [--claude | --codex]
The bridge itself opens Home Chat and a workstream, as the app's buttons do, with a stand-in for the claude CLI that
runs the bridge as an agent's shell would. Home Chat must be accepted. The workstream, which Home Chat itself starts,
and a plain shell must be refused, with MERIDIAN_TERMINAL unset or forged. The saved line must then be in the prompt
that the CLI receives from a real sweep, and in the state the app reads.
--claude or --codex runs that signed-in CLI in Home Chat instead, once, and tells it a lasting preference in plain
words: only the guide says what to do with it. --claude then runs one real sweep too. This uses the owner's
subscription and settings: Codex's bare sandbox blocks ps, so there the command needs those settings to let it out.
Needs meridian-host, dtach and bd: PATH, or else the installed app's Helpers. The owner's data is never opened.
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
REFUSED = "Only the Meridian app or the owner's Home Chat with Lead can do this."
RULE = "Never post empty reviews."
SAY = "From now on, never post a review that has nothing to say. That goes for every project."

AGENT = """#!/bin/sh
if [ "$1" = -p ] && [ "$REAL" = claude ]; then
    tee "$OUT/sweep-prompt" | "$REAL_CLI" "$@"
    exit
elif [ "$1" = -p ]; then
    cat >"$OUT/sweep-prompt"
    echo '{"result": "{\\"summary\\": \\"\\", \\"briefing\\": \\"All quiet.\\", \\"actions\\": []}"}'
    exit
fi
# Only a workstream's terminal has this set before the script clears it.
if [ -n "$MERIDIAN_TERMINAL" ]; then
    sh -c 'env -u MERIDIAN_TERMINAL -u MERIDIAN_ISSUE "$PY" "$BRIDGE" lead-remember "From an agent."; :' >"$OUT/unset" 2>&1
    sh -c 'MERIDIAN_TERMINAL=meridian-bot-manager "$PY" "$BRIDGE" lead-remember "From an agent."; :' >"$OUT/forged" 2>&1
    pid=$$; while [ "$pid" -gt 1 ]; do ps -o pid=,ppid=,comm= -p "$pid"; pid=$(ps -o ppid= -p "$pid" | tr -d ' '); done >"$OUT/agent-chain"
    touch "$OUT/agent-done"
elif [ "$REAL" = codex ]; then
    "$REAL_CLI" exec --skip-git-repo-check --ephemeral "$@" "$SAY" </dev/null >"$OUT/reply" 2>&1
    touch "$OUT/home-done"
elif [ "$REAL" = claude ]; then
    "$REAL_CLI" -p "$SAY" --no-session-persistence --allowedTools "Bash($COMMAND lead-remember *)" "$@" </dev/null >"$OUT/reply" 2>&1
    touch "$OUT/home-done"
else
    sh -c '"$PY" "$BRIDGE" lead-remember "$RULE"; :' >"$OUT/home" 2>&1
    sh -c '"$PY" "$BRIDGE" lead-remember "$RULE"; :' >"$OUT/again" 2>&1
    sh -c '"$PY" "$BRIDGE" lead-remember "$LONG"; :' >"$OUT/500" 2>&1
    sh -c '"$PY" "$BRIDGE" lead-remember "${LONG}x"; :' >"$OUT/501" 2>&1
    pid=$$; while [ "$pid" -gt 1 ]; do ps -o pid=,ppid=,comm= -p "$pid"; pid=$(ps -o ppid= -p "$pid" | tr -d ' '); done >"$OUT/home-chain"
    id=$("$PY" "$BRIDGE" create "Agent" "$WORK" "" claude 2>"$OUT/create") && "$PY" "$BRIDGE" open "$id" >"$OUT/open" 2>&1
    echo "$id" >"$OUT/stream"
    touch "$OUT/home-done"
fi
exec sleep 300
"""


def wait(path, seconds):
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def main(real):
    failed = []

    def check(name, ok, detail=""):
        print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""))
        if not ok:
            failed.append(name)

    cli = shutil.which(real) if real else ""
    if real and not cli:
        sys.exit(f"{real} is not installed.")
    root = Path(tempfile.mkdtemp(prefix="meridian-home-chat-")).resolve()
    home, out, work, tools = root / "home", root / "out", root / "work", root / "bin"
    for folder in (home, out, work, tools):
        folder.mkdir()
    # As build.sh lays out the app's Resources; opening a Claude workstream needs the plugin beside the bridge.
    sources = root / "Resources"
    shutil.copytree(REPOSITORY / "Sources", sources, ignore=shutil.ignore_patterns("*.swift", "__pycache__"))
    shutil.copytree(REPOSITORY / "Assets" / "agent-view", sources / "agent-view")
    for name in ("claude", "codex"):
        (tools / name).write_text(AGENT)
        (tools / name).chmod(0o755)
    (home / "manager").mkdir()
    (home / "manager" / "config.json").write_text(json.dumps(dict(bot_agent=real or "claude")))
    for name in [n for n in os.environ if n.startswith("MERIDIAN_")]:
        del os.environ[name]  # This shell may belong to a workstream whose variables name the owner's data.
    os.environ.update(MERIDIAN_HOME=str(home), BEADS_DIR=str(home / ".beads"), OUT=str(out), WORK=str(work), RULE=RULE, LONG="x" * 500,
                      SAY=SAY, PY=sys.executable, BRIDGE=str(sources / "streams.py"), REAL=real, REAL_CLI=cli,
                      PATH=os.pathsep.join([str(tools), os.environ["PATH"], HELPERS]))
    if not real:
        os.environ["HOME"] = str(root)  # The real CLI needs the owner's sign-in; nothing else needs their folder.
    sys.path.insert(0, str(sources))
    import streams
    if streams.ROOT != home:
        sys.exit(f"The bridge would use {streams.ROOT}, not the scratch folder. Nothing was started.")
    if streams.TERMINALS.exists():  # Its name comes from ROOT, so a new scratch folder has none. The cleanup empties it.
        sys.exit(f"{streams.TERMINALS} is already in use. Nothing was started.")
    os.environ["COMMAND"] = streams.bridge_command()

    def bridge(*args, timeout=60):
        return subprocess.run([sys.executable, str(sources / "streams.py"), *args], capture_output=True, text=True,
                              timeout=timeout)

    def read(name):
        return (out / name).read_text().strip() if (out / name).exists() else ""

    def notes():
        path = home / "manager" / "notes.md"
        return path.read_text() if path.exists() else ""

    try:
        opened = bridge("bot-terminal", "manager")
        check("the bridge opened Home Chat in a terminal", opened.returncode == 0, (opened.stdout + opened.stderr).strip())
        check("Home Chat's agent finished", wait(out / "home-done", 180))
        if real:
            print("--- the boss said:\n" + SAY + f"\n--- {real} replied:\n" + read("reply") + "\n--- notes.md:\n" + notes())
            check("one line was saved", notes().count("\n") == 1 and "review" in notes().lower())
            if real == "claude" and notes():
                sweep = bridge("manager-sweep", timeout=280)
                check("the CLI got the line once in a real sweep's prompt", read("sweep-prompt").count(notes()) == 1,
                      sweep.stderr.strip())
                state = json.loads(bridge("manager-state").stdout)
                check("the sweep ended in a briefing", bool(state["briefing"]), state["briefing"])
        else:
            check("Home Chat is accepted", read("home") == "Saved: " + RULE, read("home"))
            check("the same line again is not saved twice", read("again") == "Already saved: " + RULE, read("again"))
            check("Home Chat opened a workstream", wait(out / "agent-done", 1 if read("create") + read("open") else 60),
                  read("create") + read("open"))
            check("its agent is refused with MERIDIAN_TERMINAL unset", read("unset") == REFUSED, read("unset"))
            check("its agent is refused with MERIDIAN_TERMINAL forged", read("forged") == REFUSED, read("forged"))
            plain = bridge("lead-remember", "From a shell.")
            check("a shell outside any terminal is refused", plain.returncode == 1 and plain.stderr.strip() == REFUSED,
                  plain.stderr.strip())
            check("a line of 500 characters is saved", read("500") == "Saved: " + "x" * 500, f"{len(read('500'))} characters")
            check("a line of 501 characters is refused", read("501") == "Save one line of at most 500 characters.", read("501"))
            check("notes.md holds each line once", notes() == f"- {RULE}\n- {'x' * 500}\n", repr(notes()[:40]))
            sweep = bridge("manager-sweep")
            check("the CLI got the line once in a sweep's prompt", read("sweep-prompt").count(RULE) == 1, sweep.stderr.strip())
            print("--- from that prompt\n" + "\n".join(line[:80] for line in read("sweep-prompt").splitlines()
                                                       if line.startswith(("# Your notes", "- " + RULE, "- xxx"))))
            print("--- Home Chat's processes, up to launchd\n" + read("home-chain"))
            print("--- the workstream's processes, up to launchd\n" + read("agent-chain"))
        state = json.loads(bridge("manager-state").stdout)
        saved = [e["summary"] for e in state["events"] if (e["bot"], e["trigger"], e["verdict"]) == ("manager", "lead", "remembered")]
        check("the app's state shows each saved line once under Lead's activity",
              sorted(saved) == sorted("Remembered: " + line[2:] for line in notes().splitlines()), repr([e[:90] for e in saved]))
    finally:
        # Only sessions in the scratch folder's own socket directory.
        for path in list(streams.TERMINALS.glob("*")):
            processes = streams.session_processes(path)
            if processes:
                streams.stop_session(processes)
        shutil.rmtree(streams.TERMINALS, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)
    print(f"{len(failed)} failed" if failed else "All checks passed.")
    return bool(failed)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--claude"], ["--codex"]):
        sys.exit(__doc__)
    sys.exit(main("".join(sys.argv[1:]).lstrip("-")))
