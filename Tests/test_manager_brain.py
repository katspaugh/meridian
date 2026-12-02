import contextlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import manager_brain as brain


def reply(output):
    return Mock(returncode=0, stdout=json.dumps({"type": "result", "exit_code": 0, "text": json.dumps(output)}))


def ascii_locale():
    """Makes files opened without an explicit encoding decode as ASCII, as under a C locale."""
    stack = contextlib.ExitStack()
    stack.enter_context(patch("locale.getpreferredencoding", return_value="ascii"))
    try:
        import _bootlocale  # Python 3.9 reads the default encoding from here.
    except ImportError:
        pass
    else:
        stack.enter_context(patch.object(_bootlocale, "getpreferredencoding", return_value="ascii"))
    return stack


class ManagerBrainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        run = patch.object(brain.subprocess, "run")
        which = patch.object(brain.shutil, "which", return_value="/usr/local/bin/hermes")
        record = patch.object(brain.workstream_log, "record")
        self.run, self.which, self.record = run.start(), which.start(), record.start()
        route = patch.object(brain, "_model_route", return_value={"provider": "nous", "default": "hermes-model"})
        self.route = route.start()
        for p in (run, which, record, route):
            self.addCleanup(p.stop)
        self.run.return_value = reply({"verdict": "allow", "summary": "Fine.", "message": ""})

    def args(self):
        return self.run.call_args.args[0]

    def test_returns_structured_output_and_builds_the_command(self):
        with patch.dict(brain.os.environ, {"LINEAR_API_KEY": "private", "HERMES_YOLO_MODE": "1"}):
            result = brain.consult(self.root, "permission", "CONTEXT")
        self.assertEqual(result["verdict"], "allow")
        args, options = self.args(), self.run.call_args.kwargs
        self.assertEqual(args[:3], ["/usr/local/bin/hermes", "--cli", "chat"])
        self.assertEqual(args[args.index("--model") + 1], "hermes-model")
        self.assertEqual(args[args.index("--provider") + 1], "nous")
        self.assertEqual(args[args.index("--toolsets") + 1], "")
        self.assertIn("--safe-mode", args)
        self.assertIn("--query-file", args)
        self.assertNotIn("CONTEXT", args)
        self.assertIn("CONTEXT", options["input"])
        self.assertIn(json.dumps(brain.schema("permission")), options["input"])
        self.assertNotIn("LINEAR_API_KEY", options["env"])
        self.assertNotIn("HERMES_YOLO_MODE", options["env"])

    def test_only_a_complete_final_verdict_can_reach_the_manager(self):
        for result in (
            reply({"verdict": "allow"}),
            reply({"verdict": "bogus", "summary": "x", "message": ""}),
            reply({"verdict": "allow", "summary": [], "message": ""}),
            Mock(returncode=0, stdout='{"type":"text","text":"allow"}'),
            Mock(returncode=1, stdout=reply({"verdict": "allow", "summary": "x", "message": ""}).stdout),
            Mock(returncode=0, stdout=""),
        ):
            self.run.return_value = result
            self.assertIsNone(brain.consult(self.root, "permission", "secret context"))
            self.assertTrue(brain.consult_error(self.root))
            self.assertNotIn("secret", brain.consult_error(self.root))
        self.which.return_value = None
        self.run.reset_mock()
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.run.assert_not_called()

    def test_unknown_trigger_and_timeout(self):
        self.assertIsNone(brain.consult(self.root, "nonsense", "CONTEXT"))
        self.run.assert_not_called()
        self.run.side_effect = subprocess.TimeoutExpired("hermes", 150)
        self.assertIsNone(brain.consult(self.root, "stop", "CONTEXT"))

    def test_usage_limit_retries_only_the_configured_fallback(self):
        (self.root / "manager").mkdir()
        (self.root / "manager/config.json").write_text(json.dumps({"hermes_fallback_model": "backup"}))
        limited = Mock(
            returncode=1, stdout=json.dumps({"type": "result", "exit_code": 1, "error": "429 token=secret"})
        )
        self.run.side_effect = [limited, reply({"verdict": "allow", "summary": "ok", "message": ""})]
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT")["verdict"], "allow")
        self.assertEqual(self.args()[self.args().index("--model") + 1], "backup")
        self.assertEqual(brain.consult_error(self.root), "")
        self.run.side_effect = [limited, limited]
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertNotIn("secret", brain.consult_error(self.root))

    def test_lookup_reads_only_the_requested_project(self):
        project = self.root / "project"
        project.mkdir()
        (project / "src.txt").write_text("implementation")
        (self.root / "private.txt").write_text("private")
        (project / "outside").symlink_to(self.root / "private.txt")
        request = {"op": "read", "folder": 0, "value": "outside"}
        self.assertNotIn("private", brain._lookup(request, self.root, [project], True))
        self.assertEqual(brain._lookup({"op": "gh pr view"}, self.root, [], False), "Unsupported lookup.")
        self.run.side_effect = [
            reply({"lookup": dict(request, value="src.txt")}),
            reply({"verdict": "stop", "message": "", "summary": "ok"}),
        ]
        self.assertEqual(brain.consult(self.root, "stop", "CONTEXT", True, folders=[project])["verdict"], "stop")
        self.assertIn("implementation", self.run.call_args.kwargs["input"])
        self.assertEqual(self.args()[self.args().index("--toolsets") + 1], "web")

    def test_lookup_never_runs_model_supplied_options(self):
        for request in (
            {"op": "gh api", "repo": "o/r"},
            {"op": "gh pr view", "repo": "o/r", "value": "--web"},
            {"op": "bd show", "value": "--output"},
            {"op": "gh run list", "repo": ["o/r"]},
        ):
            brain._lookup(request, self.root, [], True)
        self.run.assert_not_called()

    def test_pr_lookup_requests_checks_and_the_head_commit_together(self):
        self.run.return_value = Mock(returncode=0)
        brain._lookup({"op": "gh pr view", "repo": "example/project", "value": "42"}, self.root, [], True)
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[:6], ["gh", "pr", "view", "42", "--repo", "example/project"])
        fields = cmd[cmd.index("--json") + 1].split(",")
        self.assertIn("headRefOid", fields)
        self.assertIn("statusCheckRollup", fields)

    def test_notes_and_settings_are_utf8(self):
        (self.root / "manager").mkdir()
        (self.root / "manager/config.json").write_text('{"hermes_model":"my-model","effort":"high"}')
        with ascii_locale():
            brain.remember(self.root, ["Prefer café."])
            brain.consult(self.root, "permission", "CONTEXT")
        self.assertIn("Prefer café.", self.run.call_args.kwargs["input"])
        self.assertEqual(self.args()[self.args().index("--model") + 1], "my-model")

    def test_role_covers_background_work_and_honest_briefings(self):
        role = brain.ROLE.read_text(encoding="utf-8")
        background = (
            "If an agent stops while background work it started is still running, it is probably waiting "
            "for that work, not stuck. Let it stop."
        )
        honest = (
            "A briefing describes where the work stands. Never say in a briefing or a chat reply that you have "
            "done something: the app carries out the actions you return and records the ones that succeeded. "
            "Say what you are asking for instead."
        )
        self.assertLess(role.index(background), role.index(honest))
        self.assertLess(role.index(honest), role.index("You direct; you do not do the work."))

    def test_schema_verdicts(self):
        expected = {"permission": ["allow", "deny", "ask"], "denied": ["approve", "uphold", "ask"],
                    "question": ["answer", "ask"], "plan": ["approve", "revise", "ask"],
                    "stop": ["stop", "continue", "ask"]}
        for trigger, verdicts in expected.items():
            s = brain.schema(trigger)
            self.assertEqual(s["type"], "object")
            self.assertEqual(s["properties"]["verdict"]["enum"], verdicts)
            self.assertEqual(sorted(s["required"]), ["message", "summary", "verdict"])
            self.assertTrue({"ask", "decisions"} <= set(s["properties"]))
            self.assertNotIn("remember", s["properties"])
        self.assertIn("answers", brain.schema("question")["properties"])
        self.assertNotIn("answers", brain.schema("stop")["properties"])

    def test_sweep_and_chat_schemas(self):
        sweep, chat = brain.schema("sweep"), brain.schema("chat")
        self.assertEqual(sorted(sweep["required"]), ["actions", "briefing", "summary"])
        self.assertEqual(sorted(chat["required"]), ["actions", "reply"])
        action = sweep["properties"]["actions"]["items"]
        self.assertEqual(action["properties"]["action"]["enum"], ["tell", "restart"])
        self.assertEqual(chat["properties"]["actions"], sweep["properties"]["actions"])
        self.assertIn("asks", sweep["properties"])
        self.assertIn("remember", chat["properties"])
        self.assertNotIn("remember", sweep["properties"])
        self.assertNotIn("verdict", sweep["properties"])

    def test_required_keys_follow_the_trigger(self):
        self.run.return_value = reply({"reply": "Done.", "actions": []})
        self.assertEqual(brain.consult(self.root, "chat", "CONTEXT"), {"reply": "Done.", "actions": []})
        self.assertIsNone(brain.consult(self.root, "sweep", "CONTEXT"))


if __name__ == "__main__":
    unittest.main()
