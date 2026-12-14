"""Manual check of an Antigravity workstream terminal against the real agy CLI:

    python3 Tests/agy_live.py [PATH_TO_streams.py]

Not a unit test, and not run by `unittest discover`. It runs the bridge the app calls (by default the one in
/Applications/Meridian.app) in a temporary MERIDIAN_HOME with a throwaway Git repository, on your own agy login.
It adds Meridian's entry to ~/.gemini/config/hooks.json, as the first Antigravity terminal does. The prompts ask
for text replies only, an `echo`, or a `touch` inside the throwaway repository; nothing the agent asks for is
approved, and the throwaway checkouts it trusts are removed from agy's settings afterwards. The last phase runs the
real reviewers (Claude and Codex, as the app has them) on a one-line throwaway change, which takes a few minutes.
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


def tell_refused(key, env, message):
    """Whether the app's manager-tell call refuses to type `message` into the terminal."""
    done = subprocess.run([PYTHON, str(BRIDGE), "manager-tell", key, message], capture_output=True, text=True,
                          env=env, timeout=120)
    return done.returncode != 0, (done.stderr or done.stdout).strip()[-200:]


def accept_trust(socket, key, env, new=True):
    """A new checkout shows agy's trust prompt once. Until it is answered, Meridian must not type into it. A
    folder trusted earlier in the run (`new=False`) asks nothing and is ready at once."""
    time.sleep(6)
    shown = screen(socket)
    if not new:
        check("no trust question in a folder trusted earlier", "trust the contents" not in shown, shown[-400:])
        check("ready at once in a folder trusted earlier", terminal(key, env).get("state") == "Ready", terminal(key, env))
        return
    check("agy asks whether to trust the new checkout", "trust the contents" in shown, shown[-400:])
    if "trust the contents" in shown:
        item = terminal(key, env)
        print(f"  while agy asks: {item.get('state')} · {item.get('detail')}")
        check("the terminal shows agy's trust question", (item.get("state"), item.get("detail")) == (
            "Needs you", "Antigravity asks whether to trust this folder. Answer in its terminal."), item)
        # The app's own call, while the question is on screen: refused, and the question stays unanswered.
        refused, reason = tell_refused(key, env, "trust-probe")
        print("  manager-tell during the trust question:", reason)
        after = screen(socket)
        check("manager-tell is refused while agy asks for trust", refused, reason)
        check("the trust question is still open and nothing was typed", "trust the contents" in after
              and "trust-probe" not in after, after[-400:])
        print("  accepting the trust question for the throwaway checkout")
        screen(socket, 4, b"\r")
        item = wait_for(key, env, ("Ready", "Review"), timeout=60)
        check("trusting the folder makes the terminal ready", item.get("state") in ("Ready", "Review"), item)


def trust(folder):
    """Add `folder` to agy's trusted folders, as the owner's own earlier answer would have."""
    settings = Path.home() / ".gemini/antigravity-cli/settings.json"
    data = json.loads(settings.read_text())
    data["trustedWorkspaces"] = data.get("trustedWorkspaces", []) + [str(Path(folder).resolve())]
    settings.write_text(json.dumps(data, indent=2) + "\n")


def new_worktree(home, before):
    found = sorted(set((home / "worktrees").glob("*")) - before)
    return found[0] if found else None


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
        (repository / "pkg").mkdir()
        (repository / "pkg" / "README.md").write_text("A subfolder\n")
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
            accept_trust(socket, first, env)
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
            accept_trust(socket, key, env)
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
            # The tab runs in the checkout the first tab's trust answer already covers.
            accept_trust(terminal(tab, env)["terminalSocket"], tab, env, new=False)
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

            print("== a workstream started in a subfolder of a checkout agy already trusts")
            existing = set((home / "worktrees").glob("*"))
            sub = bridge("create", "Antigravity subfolder check", str(repository / "pkg"), "", "agy", env=env)
            keys.append(sub)
            checkout = new_worktree(home, existing)
            check("the subfolder workstream has its own checkout", checkout is not None)
            # agy's trust is per folder: trusting the checkout does not cover the subfolder the terminal runs in.
            trust(checkout)
            bridge("open", sub, env=env)
            accept_trust(terminal(sub, env)["terminalSocket"], sub, env)
            check("terminal runs in the selected subfolder", cwd(supervisor(sub)) == str((checkout / "pkg").resolve()),
                  cwd(supervisor(sub)))
            item = ask(sub, env, "Reply with only the word sub-ok. Do not use any tools.")
            check("subfolder terminal answered", item["state"] == "Review" and "sub-ok" in item["detail"], item)
            bridge("close-terminal", sub, env=env)

            print("== a workstream whose checkout agy already trusts")
            existing = set((home / "worktrees").glob("*"))
            known = bridge("create", "Antigravity trusted check", str(repository), "", "agy", env=env)
            keys.append(known)
            checkout = new_worktree(home, existing)
            trust(checkout)
            bridge("open", known, env=env)
            item = wait_for(known, env, ("Ready", "Needs you"), timeout=60)
            time.sleep(6)
            shown = screen(terminal(known, env)["terminalSocket"])
            check("no trust question for a trusted checkout", "trust the contents" not in shown, shown[-400:])
            item = terminal(known, env)
            check("a trusted checkout is ready at once", item.get("state") == "Ready", item)
            item = ask(known, env, "Reply with only the word trusted-ok. Do not use any tools.")
            check("trusted terminal answered", item["state"] == "Review" and "trusted-ok" in item["detail"], item)
            bridge("close-terminal", known, env=env)

            print("== a card's Tell button while the first tab is busy (the app's manager-message call)")
            bridge("manager-tell", key, "Write the numbers from 1 to 300 as English words, one per line. "
                                        "Do not use any tools.", env=env)
            wait_for(key, env, ("Working",), timeout=60)
            row = next(r for r in json.loads(bridge("list", env=env)) if r["id"] == key)
            sys.path.insert(0, str(BRIDGE.resolve().parent))
            import manager
            chosen, buttons = manager.ready_buttons(row, "https://github.com/example/example/pull/1")
            check("the card picks the idle Antigravity tab, not the busy first one", chosen == tab, chosen)
            card = dict(stream=key, kind="ready", text="Probe card.", terminal=chosen, buttons=[
                dict(label="Tell", action="tell", terminal=chosen, value="Reply with only the word card-ok. Do not use any tools.")])
            import sqlite3
            with sqlite3.connect(home / "activity.sqlite") as db:
                message = db.execute("INSERT INTO manager_messages (stream,kind,time,body) VALUES (?,?,?,?)",
                                     (key, "ready", time.time(), json.dumps(card, sort_keys=True))).lastrowid
                revision = db.execute("SELECT revision FROM manager_messages WHERE id=?", (message,)).fetchone()[0]
            # The app sends the message's id and the revision it shows, and the clicked button's index.
            clicked = json.loads(bridge("manager-message", str(message), str(revision), "tell", "0", env=env))
            check("the card's Tell is accepted", clicked.get("ok") is True, clicked)
            item = wait_for(tab, env, ("Review", "Needs you"))
            check("only the chosen tab got the card's prompt", item["state"] == "Review" and "card-ok" in item["detail"], item)
            subprocess.run([DTACH, "-p", terminal(key, env)["terminalSocket"]], input=b"\x1b", check=True)
            busy = wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=60)
            check("the busy tab never saw it", "card-ok" not in busy["detail"] and busy["session"] == before["session"], busy)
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

            print("== agy enforces the key hold on a command it would otherwise run without asking")
            # A session-only allow rule lets agy run any touch unasked; print mode denies anything that must ask.
            # Each command creates a file, so whether it ran is read from the disk, not from the model's reply.
            allow = ["agy", "--settings", json.dumps({"permissions": {"allow": ["command(touch *)"]}}), "-p"]
            def run_touch(name, environment):
                target = repository / name
                prompt = f"Use your command tool to run exactly this command and nothing else: touch {target}"
                done = subprocess.run(allow + [prompt], cwd=repository, env=environment, capture_output=True,
                                      text=True, timeout=240)
                print(f"  touch {name}: file {'created' if target.exists() else 'absent'};",
                      (done.stdout + done.stderr).strip()[-160:])
                return target.exists()
            check("an allowed touch runs unasked in Meridian's environment", run_touch("gate-control-ok", nested))
            check("outside Meridian, agy runs a touch naming the key unasked",
                  run_touch("gate-outside-local.meridian.linear", env))
            check("in Meridian, the hook makes agy ask, so print mode denies it and no file appears",
                  not run_touch("gate-inside-local.meridian.linear", nested))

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
            # agy runs no Stop hook for a canceled turn, so only the supervisor's dated cancel can have done this.
            import agy_session
            canceled, _ = agy_session.cancellations(home / "agy-logs" / (key + ".log"), 0)
            started = database(home, "SELECT started FROM agy_terminals WHERE id=?", key)[0][0]
            when = canceled.get(item["session"])
            print(f"  turn started {started:.3f}, agy logged the cancel at {when}"
                  + (f" ({when - started:+.3f} s, read as local time)" if when else ""))
            check("agy's log dates the cancel after the turn started", bool(when) and started <= when < started + 60,
                  (started, when))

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

            print("== the footer's usage call (bridge usage) against the real agy CLI")
            raw = subprocess.run(["agy", "usage", "--json"], capture_output=True, text=True, timeout=60).stdout
            print("  agy usage --json:", raw.strip())
            reading = {}
            for _ in range(3):
                reading = json.loads(bridge("usage", env=env)).get("agy") or {}
                if reading.get("status") != "Loading":
                    break
                time.sleep(5)
            print("  bridge usage, agy:", json.dumps(reading))
            from datetime import datetime
            expected = []
            for bucket in json.loads(raw)["command"]["data"]["groups"][0]["buckets"]:
                expected.append(({"5h": "5h", "weekly": "7d"}[bucket["window"]], round((1 - bucket["remaining_fraction"]) * 100, 1),
                                 datetime.fromisoformat(bucket["reset_time"].replace("Z", "+00:00")).timestamp()))
            shown = [(w["label"], w["percent"], w["reset"]) for w in reading.get("windows", [])][:len(expected)]
            check("the footer's reading matches agy's own percentages and resets",
                  sorted(shown) == sorted(expected), (shown, expected))

            print("== a review handoff, reviewed by the real reviewers and delivered back to the agy terminal")
            database(home, "INSERT OR REPLACE INTO manager_settings VALUES ('bot_paused:reviewer','0')")
            # A change that does not do what the handoff asks, so the reviewers have something to send back.
            (Path(folder) / "NOTES.md").write_text("beta\n")
            item = ask(key, env, "Reply with exactly these four lines and nothing else, without using tools:\n"
                                 "Handoff probe.\n<!-- meridian-review\nRequest: Add NOTES.md containing only the word alpha\n"
                                 "Evidence: NOTES.md was added\n-->")
            check("handoff comment captured and stripped", item["state"] == "Review"
                  and "meridian-review" not in item["detail"] and "Handoff probe." in item["detail"], item)
            rows = database(home, "SELECT id,implementer_provider,session FROM workstream_reviews WHERE owner=?", key)
            print("  queued reviews:", rows)
            check("one review queued for the agy turn", len(rows) == 1 and rows[0][1:] == ("agy", item["session"]), rows)
            review = rows[0][0] if rows else None
            bridge("bot-run", "reviewer", "manual", env=env)
            deadline = time.time() + 1500
            while time.time() < deadline and database(home, "SELECT 1 FROM workstream_reviewers WHERE review=? AND "
                                                             "status IN ('Queued','Reviewing')", review):
                time.sleep(15)
            for provider, status, detail in database(home, "SELECT provider,status,detail FROM workstream_reviewers "
                                                           "WHERE review=?", review):
                print(f"  {provider}: {status} · {str(detail)[:300]!r}")
            verdicts = [row[0] for row in database(home, "SELECT status FROM workstream_reviewers WHERE review=?", review)]
            check("the reviewers finished", bool(verdicts) and all(v in ("Passed", "Changes requested") for v in verdicts),
                  verdicts)
            check("a reviewer requested changes", "Changes requested" in verdicts, verdicts)
            # The next reviewer tick delivers the findings to the implementing terminal, as the app's schedule does.
            bridge("bot-run", "reviewer", "manual", env=env)
            delivered = database(home, "SELECT delivered FROM workstream_reviews WHERE id=?", review)
            check("the findings were delivered", delivered == [(1,)], delivered)
            item = wait_for(key, env, ("Working",), timeout=60)
            shown = screen(terminal(key, env)["terminalSocket"], 3)
            check("the agy terminal received the review's prompt", f"Meridian review {review}" in shown.replace("\n", " ")
                  or "Address the actionable findings" in shown, shown[-600:])
            subprocess.run([DTACH, "-p", terminal(key, env)["terminalSocket"]], input=b"\x1b", check=True)
            wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=120)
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
