"""Live check of the transcript cancel fallback with the real agy CLI: Meridian's supervisor cannot read agy's log,
so a turn the owner cancels is read from the transcript alone, by the turn marker Meridian injects.

Usage: python3 scripts/probes/agy_cancel_fallback.py [path/to/streams.py]
Runs in a throwaway repository and MERIDIAN_HOME; removes the trust entries it adds.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Tests"))
import agy_live as live  # noqa: E402  (its BRIDGE comes from argv[1], as here)

sys.path.insert(0, str(live.BRIDGE.resolve().parent))
import agy_session  # noqa: E402


def transcript_tail(path, marker):
    """The marker step's index and the last step, as the supervisor reads them."""
    steps = agy_session.steps(path)
    last = steps[-1] if steps else {}
    return agy_session.injected_index(path, marker), last.get("step_index"), last.get("type"), last.get("status")


def turn(home, key):
    launch, turns, started = live.database(home, "SELECT launch,turns,started FROM agy_terminals WHERE id=?", key)[0]
    return launch, turns, started


def main():
    with tempfile.TemporaryDirectory(prefix="meridian-agy-cancel-") as temp:
        root = Path(temp)
        home, repository = root / "home", root / "repository"
        repository.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        (repository / "README.md").write_text("Antigravity cancel check\n")
        subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repository), "-c", "user.name=Meridian", "-c",
                        "user.email=meridian@example.invalid", "commit", "-qm", "Initial commit"], check=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k != "BEADS_DIR"}
        env["MERIDIAN_HOME"] = str(home)
        env["PATH"] = os.pathsep.join([str(live.HELPERS), env.get("PATH", "")])
        key = None
        log = None
        try:
            key = live.bridge("create", "Antigravity cancel check", str(repository), "", "agy", env=env)
            live.bridge("open", key, env=env)
            socket = live.terminal(key, env)["terminalSocket"]
            live.accept_trust(socket, key, env)
            log = home / "agy-logs" / (key + ".log")
            # The supervisor checks os.access(log, R_OK) on every poll: a write-only log sends it to the fallback,
            # while agy, which only appends, keeps logging.
            os.chmod(log, 0o200)
            live.check("the supervisor cannot read agy's log", not os.access(log, os.R_OK), oct(log.stat().st_mode))
            esc = lambda: subprocess.run([live.DTACH, "-p", socket], input=b"\x1b", check=True)
            long = "Write the numbers from 1 to 3000 as English words, one per line. Do not use any tools."

            def esc_while_answering():
                """Wait until agy writes the turn's first model step after Meridian's marker, then press Esc. agy
                writes a canceled step only for a model step it has begun; see the early Esc below."""
                launch, turns, _ = turn(home, key)
                marker = agy_session.turn_marker(launch, turns)
                deadline = time.time() + 30
                while time.time() < deadline:
                    path = live.database(home, "SELECT transcript FROM activity WHERE id=?", key)[0][0]
                    mark, last, kind, status = transcript_tail(path, marker) if path else (None, None, None, None)
                    if mark is not None and last is not None and last > mark and kind == "PLANNER_RESPONSE":
                        break
                    time.sleep(0.2)
                esc()
                return path, marker

            def recover(what):
                """Make agy's log readable again so the supervisor's main path can see the cancel, then hide it."""
                os.chmod(log, 0o600)
                try:
                    item = live.wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=30)
                except SystemExit as stuck:
                    item = live.terminal(key, env)
                    print("  ", stuck)
                if item.get("state") == "Review":
                    print(f"  {what}: agy had finished its answer before the Esc landed (Review); no cancel to mark")
                else:
                    live.check(f"with agy's log readable, the supervisor marks {what}",
                               (item.get("state"), item.get("detail")) == ("Ready", "Turn interrupted."),
                               {k: str(v)[:120] for k, v in item.items()})
                os.chmod(log, 0o200)

            def show_tail(path):
                for line in Path(path).read_text().splitlines()[-3:]:
                    record = json.loads(line)
                    print("   step", record.get("step_index"), record.get("type"), record.get("status"),
                          repr(str(record.get("content"))[-60:]))

            print("== Esc while agy is answering")
            live.bridge("manager-tell", key, long, env=env)
            live.wait_for(key, env, ("Working",), timeout=60)
            transcript, marker = esc_while_answering()
            pressed = time.time()
            try:
                item = live.wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=60)
            except SystemExit as stuck:
                item = live.terminal(key, env)
                print("  ", stuck)
            show_tail(transcript)
            tail = transcript_tail(transcript, marker)
            print(f"  marker step, last step: {tail}; read {time.time() - pressed:.1f} s after Esc")
            # What Meridian controls: a canceled step after this turn's marker ends the turn. Whether agy writes one
            # is agy's: it writes none when the Esc lands before its first model step, or during its own error retry.
            if tail[3] == "CANCELED" and tail[0] is not None and tail[1] > tail[0]:
                live.check("a canceled step after the turn's marker marks it interrupted from the transcript alone",
                           (item["state"], item["detail"]) == ("Ready", "Turn interrupted."), item)
            else:
                print("  agy wrote no canceled step for this Esc; the transcript has nothing to read (agy's gap)")
                recover("this Esc")

            print("== Esc while agy is answering, then the next prompt at once: the earlier cancel must not end the new turn")
            for attempt in range(3):
                live.bridge("manager-tell", key, long, env=env)
                live.wait_for(key, env, ("Working",), timeout=60)
                esc_while_answering()
                launch, turns, _ = turn(home, key)
                before_marker = agy_session.turn_marker(launch, turns)
                time.sleep(1.5)
                tail = transcript_tail(transcript, before_marker)
                if tail[3] == "CANCELED" and tail[0] is not None and tail[1] > tail[0]:
                    break
                print(f"  attempt {attempt + 1}: agy wrote no canceled step for this Esc ({tail}); agy's gap, again")
                recover("that Esc")
            sent = False
            for _ in range(20):  # manager-tell waits for agy's prompt box, as the app's Tell does.
                try:
                    live.bridge("manager-tell", key, "Reply with only the word next-ok. Do not use any tools.", env=env)
                    sent = True
                    break
                except SystemExit:
                    time.sleep(0.25)
            live.check("the next prompt was typed after a cancel read from the transcript", sent)
            if not sent:
                recover("the Esc before the next prompt")
                live.bridge("manager-tell", key, "Reply with only the word next-ok. Do not use any tools.", env=env)
            seen = []
            deadline = time.time() + 120
            while time.time() < deadline:
                item = live.terminal(key, env)
                seen.append((round(time.time() % 1000, 1), item.get("state"), item.get("detail", "")[:40]))
                if item.get("state") in ("Review", "Needs you"):
                    break
                time.sleep(0.5)
            launch, turns, started = turn(home, key)
            show_tail(transcript)
            print(f"  turn {turns}; states seen: {sorted(set(s[1:] for s in seen))}")
            print(f"  this turn's marker step, last step: {transcript_tail(transcript, agy_session.turn_marker(launch, turns))};"
                  f" the turn before: {transcript_tail(transcript, before_marker)}")
            earlier = [json.loads(line) for line in Path(transcript).read_text().splitlines()]
            mark_before = agy_session.injected_index(transcript, before_marker)
            print("  the turn before ended in a canceled step:", any(
                r.get("status") == "CANCELED" and isinstance(r.get("step_index"), int) and mark_before is not None
                and r["step_index"] > mark_before for r in earlier))
            live.check("the next turn was never marked interrupted",
                       ("Ready", "Turn interrupted.") not in [s[1:] for s in seen], seen[-6:])
            live.check("the next turn finished with its reply", item.get("state") == "Review"
                       and "next-ok" in item.get("detail", ""), item)

            print("== Esc half a second into a turn")
            live.bridge("manager-tell", key, long, env=env)
            time.sleep(0.5)
            esc()
            pressed = time.time()
            try:
                item = live.wait_for(key, env, ("Ready", "Review", "Needs you"), timeout=45)
            except SystemExit as stuck:
                item = live.terminal(key, env)
                print("  ", stuck)
            launch, turns, started = turn(home, key)
            tail = transcript_tail(transcript, agy_session.turn_marker(launch, turns))
            print(f"  turn {turns}; marker step, last step: {tail};"
                  f" state {item.get('state')} · {item.get('detail')} after {time.time() - pressed:.1f} s")
            # Known gap: if agy cancels before it writes any step after the marker, the transcript holds no
            # canceled step at all, for this rule or e0b2ce1's date rule alike; only agy's log records it.
            fallback = (item.get("state"), item.get("detail")) == ("Ready", "Turn interrupted.")
            print("  the transcript alone marked it:", fallback,
                  "| the last step is a canceled one:", tail[3] == "CANCELED")
            if not fallback:
                recover("the early Esc")
                os.chmod(log, 0o600)
                logged = [line.strip()[:140] for line in log.read_text(errors="replace").splitlines()
                          if "Cancelling in-progress response" in line]
                print("  agy's log:", *logged, sep="\n    ")
        finally:
            if log and log.exists():
                os.chmod(log, 0o600)
            if key:
                subprocess.run([live.PYTHON, str(live.BRIDGE), "close-terminal", key], env=env, capture_output=True)
            time.sleep(2)
            for worktree in (home / "worktrees").glob("*"):
                subprocess.run(["git", "-C", str(repository), "worktree", "remove", "--force", str(worktree)],
                               capture_output=True)
            live.forget_trust(root)
    print(f"{len(live.FAILURES)} failed" + (": " + "; ".join(live.FAILURES) if live.FAILURES else ""))
    sys.exit(1 if live.FAILURES else 0)


if __name__ == "__main__":
    main()
