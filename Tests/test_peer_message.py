"""Claude Code peer messages: finding a session's socket, confirming a courier's send, and unwrapping the prompt."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import peer_message

PROMPT = ('<cross-session-message from="uds:/tmp/cc-socks/91590.sock" from-name="Meridian reviewer" '
          'from-mode="prompting">\nLine 1.\nLine 2.\n</cross-session-message>')


def stream(*calls, extra=()):
    """Courier stream-json: each call is (to, message, result text) for one SendMessage tool_use and its result."""
    lines = [dict(type="system", subtype="init", tools=["SendMessage"])]
    for n, (to, message, result) in enumerate(calls):
        lines.append(dict(type="assistant", message=dict(role="assistant", content=[dict(
            type="tool_use", id=f"toolu_{n}", name="SendMessage", input=dict(to=to, message=message, summary="s"))])))
        lines.append(dict(type="user", message=dict(role="user", content=[dict(
            type="tool_result", tool_use_id=f"toolu_{n}", content=[dict(type="text", text=result)])])))
    lines.extend(extra)
    lines.append(dict(type="result", subtype="success", is_error=False, result="Sent."))
    return "\n".join(json.dumps(line) for line in lines) + "\n"


OK = json.dumps(dict(success=True, message="in that session's inbox", msg_id="m1"))


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.dir.iterdir()] and None)

    def entry(self, file, **fields):
        (self.dir / f"{file}.json").write_text(json.dumps(fields))

    def dead_pid(self):
        proc = subprocess.Popen(["/usr/bin/true"])
        proc.wait()
        return proc.pid

    def test_address_uses_the_live_entry_for_the_session(self):
        self.entry("1", pid=os.getpid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/1.sock", name="a")
        self.entry("2", pid=os.getpid(), sessionId="s2", messagingSocketPath="/tmp/cc-socks/2.sock", name="a")
        self.assertEqual(peer_message.address("s1", self.dir), "uds:/tmp/cc-socks/1.sock")

    def test_address_ignores_dead_pids_and_refuses_duplicates(self):
        self.entry("1", pid=self.dead_pid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/1.sock")
        (self.dir / "broken.json").write_text("{not json")
        self.assertIsNone(peer_message.address("s1", self.dir))
        self.entry("2", pid=os.getpid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/2.sock")
        self.assertEqual(peer_message.address("s1", self.dir), "uds:/tmp/cc-socks/2.sock")
        self.entry("3", pid=os.getppid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/3.sock")
        self.assertIsNone(peer_message.address("s1", self.dir))  # Two live entries: never guess.

    def test_address_needs_a_socket_and_a_session(self):
        self.entry("1", pid=os.getpid(), sessionId="s1", messagingSocketPath="")
        self.assertIsNone(peer_message.address("s1", self.dir))
        self.assertIsNone(peer_message.address("", self.dir))
        self.assertIsNone(peer_message.address("s1", self.dir / "missing"))

    def test_sender_is_the_live_session_at_the_address(self):
        self.assertIsNone(peer_message.sender(PROMPT, self.dir))
        self.entry("1", pid=os.getpid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/91590.sock")
        self.assertEqual(peer_message.sender(PROMPT, self.dir), "s1")
        self.assertIsNone(peer_message.sender(PROMPT + "\nand something the owner typed", self.dir))
        self.assertIsNone(peer_message.sender("Line 1.", self.dir))
        self.entry("1", pid=self.dead_pid(), sessionId="s1", messagingSocketPath="/tmp/cc-socks/91590.sock")
        self.assertIsNone(peer_message.sender(PROMPT, self.dir))


class BodyTests(unittest.TestCase):
    def test_body_unwraps_only_a_whole_cross_session_message(self):
        self.assertEqual(peer_message.body(PROMPT), "Line 1.\nLine 2.")
        self.assertEqual(peer_message.body("\n" + PROMPT + "\n"), "Line 1.\nLine 2.")
        self.assertIsNone(peer_message.body("Line 1.\nLine 2."))
        self.assertIsNone(peer_message.body(PROMPT + "\nand something the owner typed"))
        self.assertIsNone(peer_message.body(""))


class ConfirmedTests(unittest.TestCase):
    def test_confirmed_requires_exact_text_target_and_success(self):
        to, text = "uds:/tmp/cc-socks/1.sock", "Meridian review 3: changes requested.\nRead it."
        self.assertTrue(peer_message.confirmed(stream((to, text, OK)), to, text))
        self.assertFalse(peer_message.confirmed(stream((to, "Meridian review 3: changes requested.", OK)), to, text))
        self.assertFalse(peer_message.confirmed(stream(("uds:/tmp/cc-socks/2.sock", text, OK)), to, text))
        failed = json.dumps(dict(success=False, message="no such session"))
        self.assertFalse(peer_message.confirmed(stream((to, text, failed)), to, text))
        self.assertFalse(peer_message.confirmed(stream((to, text, OK), (to, text, OK)), to, text))
        self.assertFalse(peer_message.confirmed(stream(), to, text))
        self.assertFalse(peer_message.confirmed("not json\n", to, text))


    def test_calls_need_unique_ids_matched_by_their_results(self):
        to, text = "uds:/tmp/cc-socks/1.sock", "Fix it."
        def strip_ids(line):
            row = json.loads(line)
            for block in row.get("message", {}).get("content", []):
                block.pop("id", None)
                block.pop("tool_use_id", None)
            return json.dumps(row)
        no_ids = "\n".join(strip_ids(line) for line in stream((to, text, OK)).splitlines())
        self.assertFalse(peer_message.confirmed(no_ids, to, text))
        # Two calls sharing one id: one result cannot vouch for both.
        twice = stream((to, text, OK), (to, text, OK)).replace("toolu_1", "toolu_0")
        self.assertFalse(peer_message.confirmed(twice, to, text))
        self.assertEqual(len(peer_message._calls(twice)), 2)


class SendTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "1.json").write_text(json.dumps(dict(pid=os.getpid(), sessionId="s1",
                                                         messagingSocketPath="/tmp/cc-socks/1.sock")))
        which = patch.object(peer_message.shutil, "which", return_value="/usr/local/bin/claude")
        which.start()
        self.addCleanup(which.stop)
        self.text = "Meridian review 3: changes requested.\nRead it."

    def run_with(self, result):
        with patch.object(peer_message.subprocess, "run", side_effect=result) as run:
            outcome = peer_message.send("s1", self.text, sessions=self.dir)
        return outcome, run

    def completed(self, stdout):
        return lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout, "")

    def test_send_runs_the_courier_and_classifies_outcomes(self):
        to = "uds:/tmp/cc-socks/1.sock"
        outcome, run = self.run_with(self.completed(stream((to, self.text, OK))))
        self.assertEqual(outcome, "sent")
        args, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(args[:2], ["/usr/local/bin/claude", "-p"])
        for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--verbose"):
            self.assertIn(flag, args)
        for flag, value in (("--model", "haiku"), ("--tools", "SendMessage"), ("-n", "Meridian reviewer"),
                            ("--output-format", "stream-json")):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.assertIn(json.dumps(to), args[-1])
        self.assertIn(json.dumps(self.text), args[-1])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], 60)
        self.assertTrue(Path(kwargs["cwd"]).is_absolute())

        self.assertEqual(self.run_with(self.completed(stream()))[0], "unsent")
        self.assertEqual(self.run_with(self.completed(stream((to, self.text, "not json"))))[0], "unknown")
        self.assertEqual(self.run_with(self.completed(stream((to, "paraphrased", OK))))[0], "unknown")
        self.assertEqual(self.run_with(OSError("exec failed"))[0], "unsent")
        refused = json.dumps(dict(success=False, message="no such session"))
        self.assertEqual(self.run_with(self.completed(stream((to, self.text, refused))))[0], "unsent")

    def test_timeout_before_any_send_is_unsent(self):
        to = "uds:/tmp/cc-socks/1.sock"
        nothing = subprocess.TimeoutExpired("claude", 60, output=stream().encode())
        self.assertEqual(self.run_with(nothing)[0], "unsent")
        self.assertEqual(self.run_with(subprocess.TimeoutExpired("claude", 60, output=None))[0], "unsent")
        # Killed after the call reported success: it was delivered, and sending it again would duplicate the review.
        done = subprocess.TimeoutExpired("claude", 60, output=stream((to, self.text, OK)).encode())
        self.assertEqual(self.run_with(done)[0], "sent")
        # Killed between the call and its result: it may have gone out, so it is neither sent nor safe to resend now.
        call_only = "\n".join(line for line in stream((to, self.text, OK)).splitlines() if "tool_result" not in line)
        started = subprocess.TimeoutExpired("claude", 60, output=call_only.encode())
        self.assertEqual(self.run_with(started)[0], "unknown")

    def test_send_without_an_address_or_cli_does_not_run_a_courier(self):
        with patch.object(peer_message.subprocess, "run") as run:
            self.assertEqual(peer_message.send("s2", self.text, sessions=self.dir), "unsent")
            with patch.object(peer_message.shutil, "which", return_value=None):
                self.assertEqual(peer_message.send("s1", self.text, sessions=self.dir), "unsent")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
