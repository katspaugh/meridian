"""Checkpoints through the bridge calls the app makes, with real Beads, dtach, Git and agent CLIs:

    /usr/bin/python3 scripts/probes/checkpoints_live.py PATH_TO/Meridian.app/Contents/Resources/streams.py

It uses a temporary MERIDIAN_HOME and a throwaway repository. One short Claude turn runs on your own login, in a
folder whose trust question the probe accepts. The other agents are only started. Antigravity starts with a
temporary HOME, so its global hooks file is not touched and it is not signed in.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Tests"))
from agy_live import HELPERS, PYTHON, bridge, screen, terminal, wait_for


def check(name, passed, seen=""):
    print(("PASS " if passed else "FAIL ") + name + ("" if passed else f": {seen}"), flush=True)
    if not passed:
        raise SystemExit(1)


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*")
            if p.is_file() and p.name != ".git"}


def main():
    temp = Path(tempfile.mkdtemp(prefix="mx-checkpoints-")).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE", "BEADS_", "GIT_"))}
    env.update(MERIDIAN_HOME=str(temp / "home"), PATH=f"{HELPERS}:{env['PATH']}")
    repo = temp / "repo"
    (repo / ".claude").mkdir(parents=True)
    (repo / ".claude/settings.json").write_text('{"permissions": {"defaultMode": "acceptEdits"}}\n')
    (repo / "a.txt").write_text("good\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    call = lambda *args, env=env: json.loads(bridge(*args, env=env))
    row = lambda key: next(r for r in call("list") if r["id"] == key)
    opened = []
    try:
        started = call("start", "create", "Checkpoint probe", str(repo), "", "claude")
        source = started["id"]
        opened.append(source)
        check("Claude starts", not started.get("error"), started)
        work = Path(row(source)["folder"])
        listed = call("checkpoint-list", source)
        check("the launch recorded the start", [r["summary"] for r in listed] == ["Start of the workstream"], listed)
        before = files(work)
        socket, shown = row(source)["terminalSocket"], ""
        for _ in range(8):  # The question is drawn once, whenever Claude gets to it.
            shown += screen(socket)
            if "Yes, I trust" in shown:
                screen(socket, 2.5, b"\x0e")  # Ctrl+N: "No, exit" is selected first.
                screen(socket, 4, b"\r")
                break
        ready = wait_for(source, env, ("Ready",), timeout=20)
        check("Claude is ready", ready["detail"] == "Claude is ready for a prompt.", (ready, shown[-500:]))
        index = git(work, "ls-files", "-s"), git(work, "rev-parse", "HEAD")
        bridge("manager-tell", source, "Use the Write tool to replace a.txt with the word broken and to create bad.txt "
               "with the word junk. Do nothing else: no tasks, commits or checks. Then reply: Broke the files.", env=env)
        wait_for(source, env, ("Working",), timeout=30)
        refused = subprocess.run([PYTHON, sys.argv[1], "checkpoint-rewind", source, "1"], env=env, capture_output=True, text=True)
        check("rewind is refused while Claude works", "still working" in refused.stderr, refused)
        wait_for(source, env, ("Review",))
        after = files(work)
        listed = call("checkpoint-list", source)
        print("  " + json.dumps(listed))
        check("Claude's real Stop hook recorded its turn", len(listed) == 2 and "bad.txt" in after, (listed, after))
        result = call("checkpoint-rewind", source, "1")
        check("rewind undid the turn", files(work) == before, files(work))
        call("checkpoint-rewind", source, str(result["safety"]))
        check("the rewind was undone", files(work) == after, files(work))
        check("the index and HEAD never changed", (git(work, "ls-files", "-s"), git(work, "rev-parse", "HEAD")) == index)
        print("  " + git(work, "for-each-ref", "refs/meridian").replace("\n", "\n  "))
        forks = {}
        for provider in ("codex", "opencode", "claude", "agy"):
            own = dict(env, HOME=str(temp / "agy-home")) if provider == "agy" else env
            (temp / "agy-home").mkdir(exist_ok=True)
            fork = call("start", "checkpoint-fork", source, "2", provider, env=own)
            opened.append(fork["id"])
            check(f"{provider} fork starts", not fork.get("error"), fork)
            forks[provider] = fork["id"]
        time.sleep(2)
        rows = {r["id"]: r for r in call("list")}
        for provider, key in forks.items():
            tab, folder = rows[key]["terminals"][0], Path(rows[key]["folder"])
            check(f"{provider} runs in a new worktree with the checkpoint's files",
                  tab["live"] and tab["provider"] == provider and folder != work and files(folder) == after, (tab, files(folder)))
        check("the source is untouched by its forks", files(work) == after)
    finally:
        for key in opened:
            subprocess.run([PYTHON, sys.argv[1], "close-terminal", key], env=env, capture_output=True)
        print("Left for inspection:", temp)


if __name__ == "__main__":
    main()
