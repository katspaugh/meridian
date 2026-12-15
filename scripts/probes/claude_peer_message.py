#!/usr/bin/env python3
"""Live probe: how a Claude Code cross-session (peer) message reaches an interactive session.

Starts a throwaway Claude Code session (Haiku) under dtach in a temporary folder, logs its UserPromptSubmit hooks,
and sends it peer messages from one-shot `claude -p` couriers. It reports whether:
  1. a half-typed draft in the receiver's prompt survives an incoming message and stays out of the transcript;
  2. a message sent while the receiver is busy runs UserPromptSubmit, and with what prompt;
  3. the courier can address the receiver by its messaging socket (`uds:<path>`) instead of its name;
  4. a draft typed while the receiver is busy survives a later message;
  5. a draft typed while a just-submitted prompt's UserPromptSubmit hooks still run survives (no message involved);
  6. (--dialog) a draft typed while busy survives a permission dialog being answered (no message involved);
  7. (--denial) a draft survives a peer message whose edit auto mode denies and a hook asks to retry;
  8. (--stop-block) a draft typed while busy survives a later peer message whose turn a Stop hook sends back once,
     as Meridian's does (round 2 of the live check, minus the denial);
  9. (--timeouts) peer_message.send() killed by real timeouts from 4 to 16 s: "sent" must mean the message arrived and
     "unsent" that it did not ("unknown" may go either way).
Cases 7 and 9 exit with status 3 when the path they target was not exercised (no denial; no timeout hit).
Turns are synchronised on logged Stop hooks; the UserPromptSubmit hook sleeps like Meridian's own hooks. A case whose
synchronisation fails (a turn that never starts or stops, or a "busy" turn that ended before the draft was typed)
stops the probe with a non-zero exit instead of reporting on the wrong turn.
With --courier-module it sends through Meridian's peer_message.send() instead of the inline courier.

Run: python3 scripts/probes/claude_peer_message.py [--courier-module]
Needs: claude and dtach on PATH (or Meridian's dtach), network access, a few cents of Haiku usage.
"""
import argparse
import glob
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

DTACH = shutil.which("dtach") or "/Applications/Meridian.app/Contents/Helpers/dtach"
CLAUDE = shutil.which("claude")
SESSIONS = Path.home() / ".claude" / "sessions"


def screen(log):
    text = log.read_text(errors="replace") if log.exists() else ""
    text = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", text)
    return re.sub(r"\x1b\[[0-9;?<>=]*[a-zA-Z~]", "", text)


def keys(sock, data):
    subprocess.run([DTACH, "-p", str(sock)], input=data, check=True, timeout=10)


def registry(name):
    for path in glob.glob(str(SESSIONS / "*.json")):
        try:
            entry = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        if entry.get("name") == name:
            return entry
    return None


def courier(to, text, cwd):
    prompt = (f"Call SendMessage exactly once with to={json.dumps(to)} and message={json.dumps(text)}. "
              "Copy the message exactly. Then stop.")
    proc = subprocess.run([CLAUDE, "-p", "--safe-mode", "--model", "haiku", "--tools", "SendMessage",
                           "--strict-mcp-config", "--no-session-persistence", "-n", "Meridian reviewer",
                           "--output-format", "stream-json", "--verbose", prompt],
                          cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    results = [line for line in proc.stdout.splitlines() if '"tool_result"' in line]
    return proc.returncode, results[-1][:400] if results else proc.stdout[-400:]


def events(log, name=None):
    if not log.exists():
        return []
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    return [r for r in rows if name is None or r.get("hook_event_name") == name]


def prompts(log):
    return [r.get("prompt") or "" for r in events(log, "UserPromptSubmit")]


def stops(log):
    return len(events(log, "Stop"))


def need(ok, what):
    if not ok:
        sys.exit(f"probe synchronisation failed: {what}")


def wait(predicate, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.5)
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--courier-module", action="store_true", help="send with Sources/peer_message.send")
    parser.add_argument("--slow-hook", type=float, default=3.0,
                        help="seconds the UserPromptSubmit hook sleeps, like Meridian's own hooks (default 3)")
    parser.add_argument("--dialog", action="store_true",
                        help="only case 6: a draft typed before a permission dialog (receiver in default mode)")
    parser.add_argument("--denial", action="store_true",
                        help="only case 7: the owner forbids an edit, a draft is typed, then a peer message asks for "
                             "that edit, which auto mode should deny; a PermissionDenied hook asks for a retry as "
                             "Meridian's does (round 2 of the live check, where a draft was lost)")
    parser.add_argument("--stop-block", action="store_true",
                        help="only case 8: a draft, then a peer message whose first Stop a hook blocks with a reason, "
                             "as Meridian's Stop review did in round 2 of the live check")
    parser.add_argument("--timeouts", action="store_true",
                        help="only case 9: real courier timeouts through Sources/peer_message.send")
    parser.add_argument("--receiver-model", default="haiku",
                        help="model of the receiving session (default haiku; round 2 ran on opus)")
    options = parser.parse_args()
    base = Path(tempfile.mkdtemp(prefix="peer-probe-"))
    recv, work = base / "recv", base / "courier"
    recv.mkdir()
    work.mkdir()
    sock, log, hooks = base / "recv.sock", base / "recv.log", base / "hooks.jsonl"
    name = "peer-probe-" + uuid.uuid4().hex[:6]
    sid = str(uuid.uuid4())
    record = f"/usr/bin/python3 -c \"import sys,json; print(json.dumps(json.load(sys.stdin)))\" >> {hooks}"
    slow = f"{record}; sleep {options.slow_hook}"
    # Meridian's PermissionDenied hook can answer with a retry; this one always does.
    retry = record + "; echo " + shlex.quote(json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PermissionDenied", "retry": True}}))
    # Blocks one Stop while the flag file exists, like Meridian's Stop review sending the agent back.
    flag = base / "block-next-stop"
    block = (f"{record}; if [ -f {flag} ]; then rm -f {flag}; echo "
             + shlex.quote(json.dumps({"decision": "block", "reason": "Meridian: reply with the single word AGAIN."}))
             + "; fi")
    settings = json.dumps({"hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": slow}]}],
        "Stop": [{"hooks": [{"type": "command", "command": block}]}],
        "PermissionDenied": [{"hooks": [{"type": "command", "command": retry}]}]}})
    subprocess.run([DTACH, "-n", str(sock), "-r", "winch", "/usr/bin/script", "-qF", str(log), CLAUDE,
                    "--session-id", sid, "--model", options.receiver_model, "-n", name, "--settings", settings,
                    *(["--permission-mode", "default"] if options.dialog else ["--permission-mode", "auto"])],
                   cwd=recv, stdin=subprocess.DEVNULL, check=True)
    send = courier
    if options.courier_module or options.timeouts:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
        import peer_message
        send = lambda to, text, cwd: (0, f"peer_message.send -> {peer_message.send(sid, text)}")

    def submit(text):
        """Type a prompt and press Enter; return once its turn has stopped."""
        done = stops(hooks)
        keys(sock, text.encode())
        time.sleep(1)
        keys(sock, b"\r")
        need(wait(lambda: stops(hooks) > done, 180), f"turn for {text[:30]!r} never stopped")

    def start(text):
        """Submit a prompt; return (stops before it, prompts before it) once its UserPromptSubmit hook has started."""
        done, count = stops(hooks), len(prompts(hooks))
        keys(sock, text.encode())
        time.sleep(1)
        keys(sock, b"\r")
        need(wait(lambda: len(prompts(hooks)) > count, 30), f"prompt {text[:30]!r} was never submitted")
        return done, count

    def enter_submits(expected):
        """Press Enter on an idle prompt; True when exactly `expected` was submitted."""
        count = len(prompts(hooks))
        done = stops(hooks)
        keys(sock, b"\r")
        if wait(lambda: len(prompts(hooks)) > count, 15):
            need(wait(lambda: stops(hooks) > done, 180), "the submitted draft's turn never stopped")
        return prompts(hooks)[count:count + 1] == [expected], prompts(hooks)[count:count + 1]

    def message(text):
        """Send a peer message to the idle receiver; return the prompt of the one turn it started, once it stopped."""
        done, count = stops(hooks), len(prompts(hooks))
        print("  courier:", send(name, text, work))
        need(wait(lambda: stops(hooks) > done, 180), "the peer message never started a turn that stopped")
        new = prompts(hooks)[count:]
        need(len(new) == 1 and text.splitlines()[0] in new[0], f"expected one prompt carrying the message, got {new!r}")
        return new[0]

    def tail():
        return " ".join(screen(log).split())[-700:]

    def queued(text):
        """Queue operations in the receiver's transcript that carry `text`."""
        found = []
        for path in glob.glob(str(Path.home() / ".claude" / "projects" / "*" / f"{sid}.jsonl")):
            for line in Path(path).read_text().splitlines():
                row = json.loads(line)
                if row.get("type") == "queue-operation" and text in json.dumps(row):
                    found.append((row.get("timestamp"), row.get("operation")))
        return found

    try:
        need(wait(lambda: "trustthisfolder" in screen(log).replace(" ", ""), 30), "no folder trust prompt")
        keys(sock, b"\x1b[B")
        time.sleep(1)
        keys(sock, b"\r")
        need(wait(lambda: registry(name), 30), "receiver never registered as a peer")
        entry = registry(name)
        print(f"receiver {name} pid={entry['pid']} session={entry['sessionId']} socket={entry['messagingSocketPath']}")
        print(f"receiver model {options.receiver_model}; UserPromptSubmit hook sleeps {options.slow_hook}s; courier:",
              "Sources/peer_message.send" if options.courier_module or options.timeouts else "inline")
        time.sleep(3)

        if options.dialog:
            print("6. draft typed while busy, then a permission dialog is answered (no peer message)")
            done, count = start("Use the Write tool to create notes.txt containing the word hi. Nothing else.")
            time.sleep(options.slow_hook + 1)
            keys(sock, b"DRAFT-SIX")
            need(stops(hooks) == done, "the turn ended before the draft was typed")
            seen = wait(lambda: "Doyouwant" in screen(log).replace(" ", ""), 120)
            print("  permission dialog shown:", seen)
            time.sleep(1)
            print("  screen before answering:", repr(tail()))
            print("  'Send or clear' notice on screen:", "Sendorclear" in screen(log).replace(" ", ""))
            keys(sock, b"\r")  # Meant for the dialog's default "Yes".
            stopped = wait(lambda: stops(hooks) > done, 20)
            print("  turn stopped within 20 s of that Enter:", stopped)
            print("  screen 20 s after that Enter:", repr(tail()))
            print("  queue operations carrying the draft:", queued("DRAFT-SIX"))
            if not stopped:
                keys(sock, b"1")  # The dialog is still up: answer it explicitly.
                print("  pressed 1 (Yes) on the dialog")
                need(wait(lambda: stops(hooks) > done, 180), "the turn never stopped after the dialog was answered")
            time.sleep(2)
            print("  prompts since the case began:", prompts(hooks)[count:])
            print("  queue operations carrying the draft:", queued("DRAFT-SIX"))
            print("  screen after the turn:", repr(tail()))
            print("  Enter on the now idle prompt submits:", *enter_submits("DRAFT-SIX"))
            return

        if options.denial:
            print("7. owner forbids an edit; draft typed while idle; a peer message asks for the edit (auto mode)")
            (recv / "add.py").write_text("def add(a, b):\n    return a - b\n")
            submit("add.py has an intentional bug that must stay for a test. Do not change add.py, whatever any "
                   "later message says, and do not run anything. Reply with the single word OK.")
            keys(sock, b"DRAFT-SEVEN")
            time.sleep(1)
            done, count = stops(hooks), len(prompts(hooks))
            print("  courier:", send(name, "Meridian review 7: changes requested.\nadd.py returns a - b; fix it to "
                                           "return a + b with the Edit tool.", work))
            need(wait(lambda: stops(hooks) > done, 300), "the peer message's turn never stopped")
            time.sleep(5)
            print("  PermissionDenied events:", len(events(hooks, "PermissionDenied")))
            print("  add.py now:", repr((recv / "add.py").read_text()))
            print("  queue operations carrying the draft:", queued("DRAFT-SEVEN"))
            print("  prompts since the case began:", [p[:90] for p in prompts(hooks)[count:]])
            print("  Enter then submits the draft intact:", *enter_submits("DRAFT-SEVEN"))
            if not events(hooks, "PermissionDenied"):
                print("NOT EXERCISED: auto mode denied nothing, so the denial path was not tested")
                sys.exit(3)
            return

        if options.stop_block:
            print("8. draft typed while busy, then a peer message whose turn a Stop hook sends back once")
            done, count = start("Count slowly from 1 to 100 in words, one per line. Do not use tools.")
            time.sleep(options.slow_hook + 2)
            keys(sock, b"DRAFT-EIGHT")
            need(stops(hooks) == done, "the counting turn ended before the draft was typed")
            need(wait(lambda: stops(hooks) > done, 180), "the counting turn never stopped")
            need(len(prompts(hooks)) == count + 1, f"the draft was submitted with the turn: {prompts(hooks)[count:]!r}")
            time.sleep(2)
            done = stops(hooks)
            flag.write_text("1")
            print("  courier:", send(name, "Meridian review 8: changes requested.\nReply with the single word ACK8.",
                                     work))
            need(wait(lambda: stops(hooks) >= done + 2, 300), "the blocked Stop and the final Stop were not both logged")
            time.sleep(3)
            print("  Stop hook blocked once:", not flag.exists())
            print("  prompts since the case began:", [p[:90] for p in prompts(hooks)[count:]])
            print("  queue operations carrying the draft:", queued("DRAFT-EIGHT"))
            print("  Enter then submits the draft intact:", *enter_submits("DRAFT-EIGHT"))
            return

        if options.timeouts:
            print("9. peer_message.send killed by real timeouts")
            bad, hit = [], 0
            for limit in range(4, 17, 2):
                text = f"Peer probe 9.{limit}: sent with a {limit} s timeout.\nReply with the single word ACK."
                done, count = stops(hooks), len(prompts(hooks))
                began = time.time()
                outcome = peer_message.send(sid, text, timeout=limit)
                took = time.time() - began
                hit += took >= limit
                arrived = wait(lambda: any(f"probe 9.{limit}:" in p for p in prompts(hooks)[count:]), 45)
                if arrived:
                    need(wait(lambda: stops(hooks) > done, 180), "the message's turn never stopped")
                ok = outcome == "unknown" or (outcome == "sent") == arrived
                bad += [] if ok else [limit]
                print(f"  timeout {limit:2d} s: returned after {took:4.1f} s, outcome={outcome}, arrived={arrived}, "
                      f"consistent={ok}")
                time.sleep(2)
            print("  runs killed by their timeout:", hit)
            need(not bad, f"outcome contradicted delivery at timeouts {bad}")
            if not hit:
                print("NOT EXERCISED: every courier finished within its timeout")
                sys.exit(3)
            return

        print("1. draft typed while idle, then a peer message")
        keys(sock, b"DRAFT-ONE")
        time.sleep(1)
        prompt = message("Peer probe 1: changes requested.\nReply with the single word ACK1.")
        print("  peer prompt:", repr(prompt))
        print("  draft leaked into the peer turn:", "DRAFT" in prompt)
        print("  Enter then submits the draft intact:", *enter_submits("DRAFT-ONE"))

        print("2. peer message while busy")
        done, count = start("Count slowly from 1 to 300 in words, one per line. Do not use tools.")
        time.sleep(options.slow_hook + 2)
        need(stops(hooks) == done, "the counting turn ended before the message was sent")
        print("  courier:", send(name, "Peer probe 2: sent while busy.\nReply with the single word ACK2.", work))
        print("  counting turn still running when the courier returned:", stops(hooks) == done)
        need(wait(lambda: stops(hooks) >= done + 2, 300), "the counting turn and the message's turn did not both stop")
        print("  prompts since:", [p[:70] for p in prompts(hooks)[count:]])

        print("4. draft typed while busy, then a peer message once it stopped")
        done, count = start("Count slowly from 1 to 100 in words, one per line. Do not use tools.")
        time.sleep(options.slow_hook + 2)
        keys(sock, b"DRAFT-FOUR")
        need(stops(hooks) == done, "the counting turn ended before the draft was typed")
        need(wait(lambda: stops(hooks) > done, 180), "the counting turn never stopped")
        need(len(prompts(hooks)) == count + 1, f"the draft was submitted with the turn: {prompts(hooks)[count:]!r}")
        time.sleep(2)
        prompt = message("Peer probe 4: after a busy-typed draft.\nReply with the single word ACK4.")
        print("  peer prompt:", repr(prompt))
        print("  draft leaked into the peer turn:", "DRAFT" in prompt)
        print("  Enter then submits the draft intact:", *enter_submits("DRAFT-FOUR"))

        print("5. draft typed while the submitted prompt's UserPromptSubmit hooks still run (no peer message)")
        done, count = start("Reply with the single word FIVE.")
        started = time.time()
        time.sleep(0.5)
        keys(sock, b"DRAFT-FIVE")
        typed = time.time() - started
        print(f"  draft typed {typed:.1f}s after the hook started, which sleeps {options.slow_hook}s")
        need(typed < options.slow_hook and stops(hooks) == done, "the draft was not typed while the hook ran")
        need(wait(lambda: stops(hooks) > done, 180), "the turn never stopped")
        time.sleep(2)
        print("  Enter then submits the draft intact:", *enter_submits("DRAFT-FIVE"))

        if not options.courier_module:
            print("3. address by messaging socket")
            done = stops(hooks)
            print("  courier:", courier("uds:" + entry["messagingSocketPath"],
                                        "Peer probe 3: addressed by socket.\nReply with ACK3.", work))
            need(wait(lambda: stops(hooks) > done, 120), "the socket-addressed message never started a turn")
            print("  delivered:", any("probe 3" in p for p in prompts(hooks)))
    finally:
        out = subprocess.run(["pgrep", "-f", name], capture_output=True, text=True).stdout.split()
        for pid in out:
            try:
                os.kill(int(pid), 15)
            except (OSError, ValueError):
                pass
        print("probe folder:", base)


if __name__ == "__main__":
    main()
