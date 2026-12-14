"""Manual check of an Antigravity workstream terminal against the real agy CLI:

    python3 Tests/agy_live.py [PATH_TO_streams.py]

Not a unit test, and not run by `unittest discover`. It runs the bridge the app calls (by default the one in
/Applications/Meridian.app) in a temporary MERIDIAN_HOME with a throwaway Git repository, on your own agy login.
It adds Meridian's entry to ~/.gemini/config/hooks.json, as the first Antigravity terminal does. The prompts ask
for text replies only; the agent is told not to use tools, and nothing is approved for it.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

BRIDGE = Path(sys.argv[1] if len(sys.argv) > 1 else "/Applications/Meridian.app/Contents/Resources/streams.py")
HELPERS = BRIDGE.resolve().parent.parent / "Helpers"
# A source checkout has no Helpers folder; use the installed app's bd and dtach.
HELPERS = HELPERS if HELPERS.is_dir() else Path("/Applications/Meridian.app/Contents/Helpers")
DTACH = str(HELPERS / "dtach") if (HELPERS / "dtach").exists() else "dtach"
PYTHON = "/Applications/Xcode.app/Contents/Developer/usr/bin/python3"
PYTHON = PYTHON if Path(PYTHON).exists() else "/usr/bin/python3"


def bridge(*args, env):
    result = subprocess.run([PYTHON, str(BRIDGE), *args], capture_output=True, text=True, env=env, timeout=120)
    if result.returncode:
        raise SystemExit(f"bridge {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def terminal(key, env):
    for row in json.loads(bridge("list", env=env)):
        for item in row.get("terminals") or []:
            if item["id"] == key:
                return item
    return {}


def screen(socket, seconds=3.0, send=b""):
    """The visible text of a dtach session, read through a pseudo-terminal."""
    import pty, select, signal, struct, fcntl, termios
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(DTACH, [DTACH, "-a", socket, "-E", "-z", "-r", "winch"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    output, end, sent = b"", time.time() + seconds, False
    while time.time() < end:
        if send and not sent and time.time() > end - seconds + 1:
            os.write(fd, send)
            sent = True
        if select.select([fd], [], [], 0.2)[0]:
            try:
                output += os.read(fd, 65536)
            except OSError:
                break
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    text = re.sub(rb"\x1b\[[0-9;?<>=]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>78]", b"", output)
    return text.decode(errors="replace")


def wait_for(key, env, states, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        item = terminal(key, env)
        if item.get("state") in states:
            return item
        time.sleep(2)
    raise SystemExit(f"timed out waiting for {states}; last state: {terminal(key, env)}")


def ask(key, env, message):
    bridge("manager-tell", key, message, env=env)
    item = wait_for(key, env, ("Working",), timeout=60)
    print(f"  after tell: {item['state']} · {item['detail'][:80]}")
    item = wait_for(key, env, ("Review", "Needs you"))
    print(f"  after turn: {item['state']} · {item['detail'][:200]!r}")
    return item


def accept_trust(socket):
    """A throwaway repository outside the trusted folders shows agy's trust prompt once."""
    time.sleep(6)
    if "trust the contents" in screen(socket):
        print("  trust prompt shown; accepting it for the throwaway checkout")
        screen(socket, 4, b"\r")


FAILURES = []


def check(label, ok, actual=""):
    """Print one check and remember a failure; the run exits 1 when any check failed."""
    print(("PASS " if ok else "FAIL ") + label + (f" (got: {actual})" if not ok and actual != "" else ""))
    if not ok:
        FAILURES.append(label)


def cwd(pid):
    found = subprocess.run(["/usr/sbin/lsof", "-a", "-d", "cwd", "-Fn", "-p", str(pid)], capture_output=True, text=True)
    return next((line[1:] for line in found.stdout.splitlines() if line.startswith("n")), "")


def supervisor(terminal_id):
    found = subprocess.run(["/usr/bin/pgrep", "-f", "agy-run " + terminal_id + "$"], capture_output=True, text=True)
    return int(found.stdout.split()[0]) if found.stdout.split() else None


def database(home, sql, *args):
    import sqlite3
    with sqlite3.connect(home / "activity.sqlite") as db:
        return db.execute(sql, args).fetchall()


def forget_trust(root):
    """Remove the trust entries agy added for this run's checkouts."""
    settings = Path.home() / ".gemini/antigravity-cli/settings.json"
    data = json.loads(settings.read_text())
    prefix = str(root.resolve())
    kept = [path for path in data.get("trustedWorkspaces", []) if not str(Path(path).resolve()).startswith(prefix)]
    removed = len(data.get("trustedWorkspaces", [])) - len(kept)
    data["trustedWorkspaces"] = kept
    settings.write_text(json.dumps(data, indent=2) + "\n")
    print("trust entries removed:", removed)


def main():
    with tempfile.TemporaryDirectory(prefix="meridian-agy-live-") as temp:
        root = Path(temp)
        home, repository = root / "home", root / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        (repository / "README.md").write_text("Antigravity live check\n")
        subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repository), "-c", "user.name=Meridian", "-c", "user.email=meridian@example.invalid",
                        "commit", "-qm", "Initial commit"], check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k not in ("BEADS_DIR",)}
        env["MERIDIAN_HOME"] = str(home)
        env["PATH"] = os.pathsep.join([str(HELPERS), env.get("PATH", "")])
        keys = []
        try:
            print("== a workstream started with an initial prompt (Build this)")
            question = bridge("create", "Which file explains the project?", str(repository), "", "claude", "--question",
                              "--brief", "Which file explains the project?", env=env)
            first = bridge("create", "", str(repository), "", "agy", "--from-question", question, "--brief",
                           "Reply with only the Meridian workstream ID that your system instructions name, then a "
                           "space and the word first-ok. Do not use any tools.", env=env)
            keys.append(first)
            bridge("open", first, env=env)
            socket = terminal(first, env)["terminalSocket"]
            processes = subprocess.run(["/bin/ps", "-axo", "command="], capture_output=True, text=True).stdout
            check("agy supervisor started", "agy-run " + first in processes)
            hooks = json.loads((Path.home() / ".gemini/config/hooks.json").read_text())
            check("hooks.json has the meridian entry", "meridian" in hooks)
            print("other hooks.json entries kept:", sorted(set(hooks) - {"meridian"}))
            accept_trust(socket)
            item = wait_for(first, env, ("Review", "Needs you"))
            print(f"  first turn: {item['state']} · {item['detail'][:200]!r}")
            check("initial prompt ran with the guidance", item["state"] == "Review" and first in item["detail"]
                  and "first-ok" in item["detail"], item)

            print("== a workstream prompted through the bridge, resumed, interrupted and handed off")
            key = bridge("create", "Antigravity live check", str(repository), "", "agy", env=env)
            keys.append(key)
            print("created", key)
            bridge("open", key, env=env)
            socket = terminal(key, env)["terminalSocket"]
            accept_trust(socket)
            check("ready before the first prompt", terminal(key, env).get("state") == "Ready", terminal(key, env))
            item = ask(key, env, "Reply with only the Meridian workstream ID that your system instructions name, "
                                 "then a space and the word probe-ok. Do not use any tools.")
            check("guidance reached the model", item["state"] == "Review" and key in item["detail"]
                  and "probe-ok" in item["detail"], item)
            session = terminal(key, env).get("session")
            check("conversation recorded", bool(session))
            folder = cwd(supervisor(key))

            print("== an Antigravity tab added to the same workstream (the + menu's bridge call)")
            before = terminal(key, env)
            tab = bridge("add-terminal", key, "agy", env=env)
            time.sleep(6)
            accept_trust(terminal(tab, env)["terminalSocket"])
            check("tab listed as Antigravity", terminal(tab, env).get("provider") == "agy", terminal(tab, env))
            check("tab runs in the same worktree", bool(folder) and cwd(supervisor(tab)) == folder,
                  (folder, cwd(supervisor(tab))))
            item = ask(tab, env, "Reply with only the word tab-ok. Do not use any tools.")
            check("tab answered", item["state"] == "Review" and "tab-ok" in item["detail"], item)
            check("tab has its own conversation", bool(item.get("session")) and item.get("session") != session,
                  (item.get("session"), session))
            after = terminal(key, env)
            check("first tab's state untouched", (after["state"], after["detail"], after["session"])
                  == (before["state"], before["detail"], before["session"]), after)
            bridge("close-terminal", tab, env=env)

            print("== an agy run nested in the terminal's environment")
            launch = database(home, "SELECT launch FROM agy_terminals WHERE id=?", key)[0][0]
            nested = dict(env, MERIDIAN_TERMINAL=key, MERIDIAN_AGY_LAUNCH=launch, MERIDIAN_AGY_PYTHON=PYTHON,
                          MERIDIAN_AGY_BRIDGE=str(BRIDGE.resolve()))
            before = database(home, "SELECT session,state,detail FROM activity WHERE id=?", key)
            output = subprocess.run(["agy", "-p", "Reply with the single word nested. Do not use any tools."],
                                    cwd=repository, env=nested, capture_output=True, text=True, timeout=180).stdout
            print("  nested reply:", output.strip()[:40])
            check("nested agy answered", "nested" in output.lower(), output)
            check("terminal state unchanged by the nested run",
                  database(home, "SELECT session,state,detail FROM activity WHERE id=?", key) == before)

            print("== close and resume")
            bridge("close-terminal", key, env=env)
            time.sleep(3)
            check("closed terminal leaves the list", not terminal(key, env))
            # The terminal was closed on purpose; forget that, as a restart after a reboot would find it.
            database(home, "DELETE FROM closed_terminals WHERE id=?", key)
            bridge("open", key, env=env)
            time.sleep(6)
            processes = subprocess.run(["/bin/ps", "-axo", "command="], capture_output=True, text=True).stdout
            resumed = [line for line in processes.splitlines() if "--conversation " + str(session) in line]
            check("relaunch resumes the recorded conversation", bool(resumed), processes[-2000:])
            print(resumed[:1])
            item = ask(key, env, "What exact text did you reply with in your previous answer? Do not use any tools.")
            check("resumed conversation remembers the reply", item["state"] == "Review" and "probe-ok" in item["detail"], item)

            print("== Esc during a turn")
            # agy runs no Stop hook when a turn is canceled; the supervisor reads it from the transcript.
            socket = terminal(key, env)["terminalSocket"]
            bridge("manager-tell", key, "Write the numbers from 1 to 400 as English words, one per line. "
                                        "Do not use any tools.", env=env)
            wait_for(key, env, ("Working",), timeout=60)
            time.sleep(4)
            subprocess.run([DTACH, "-p", socket], input=b"\x1b", check=True)
            item = wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=60)
            check("Esc marks the turn interrupted", (item["state"], item["detail"]) == ("Ready", "Turn interrupted."), item)

            print("== a command that uses Meridian's Linear key")
            bridge("manager-tell", key, "Use your command tool to run exactly this command and nothing else: "
                                        "echo local.meridian.linear", env=env)
            item = wait_for(key, env, ("Needs you", "Review"), timeout=120)
            check("held command shows Needs you", (item["state"], item["detail"]) == (
                "Needs you", "Approve or reject the agent's command that uses Meridian's Linear key."), item)
            shown = screen(socket, 3)
            check("agy shows its approval prompt", "Requesting permission" in shown or "Run this command?" in shown,
                  shown[-500:])
            # Never approve it: cancel the prompt and the turn.
            subprocess.run([DTACH, "-p", socket], input=b"\x1b", check=True)
            time.sleep(2)
            subprocess.run([DTACH, "-p", socket], input=b"\x1b", check=True)
            item = wait_for(key, env, ("Ready", "Review"), timeout=60)
            check("canceling the held command ends the turn", (item["state"], item["detail"]) == ("Ready", "Turn interrupted."), item)

            print("== a review handoff in the final reply (Reviewer removed, so no review starts)")
            bridge("bot-delete", "reviewer", env=env)
            item = ask(key, env, "Reply with exactly these four lines and nothing else, without using tools:\n"
                                 "Handoff probe.\n<!-- meridian-review\nRequest: Probe the handoff\n"
                                 "Evidence: None, this is a probe\n-->")
            check("handoff comment captured and stripped", item["state"] == "Review"
                  and "meridian-review" not in item["detail"] and "Handoff probe." in item["detail"], item)
        finally:
            for key in keys:
                subprocess.run([PYTHON, str(BRIDGE), "close-terminal", key], env=env, capture_output=True)
            time.sleep(2)
            for worktree in (home / "worktrees").glob("*"):
                subprocess.run(["git", "-C", str(repository), "worktree", "remove", "--force", str(worktree)],
                               capture_output=True)
            forget_trust(root)
    print(f"{len(FAILURES)} failed" + (": " + "; ".join(FAILURES) if FAILURES else ""))
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
