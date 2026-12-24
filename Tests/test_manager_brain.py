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


def claude_reply(output):
    return Mock(returncode=0, stdout=json.dumps({"type": "result", "is_error": False, "result": json.dumps(output)}))


reply = claude_reply


def installed(*tools):
    return lambda tool: f"/usr/local/bin/{tool}" if tool in tools else None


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
        which = patch.object(brain.shutil, "which", side_effect=lambda tool: f"/usr/local/bin/{tool}")
        record = patch.object(brain.workstream_log, "record")
        self.run, self.which, self.record = run.start(), which.start(), record.start()
        for p in (run, which, record):
            self.addCleanup(p.stop)
        self.run.return_value = reply({"verdict": "allow", "summary": "Fine.", "message": ""})

    def args(self):
        return self.run.call_args.args[0]

    def configure(self, **settings):
        (self.root / "manager").mkdir(exist_ok=True)
        (self.root / "manager/config.json").write_text(json.dumps(settings))

    def codex_answers(self, *outputs):
        """Each codex exec run writes its final message to the file after -o."""
        answers = list(outputs)

        def run(args, **options):
            Path(args[args.index("-o") + 1]).write_text(json.dumps(answers.pop(0)), encoding="utf-8")
            return Mock(returncode=0, stdout="", stderr="")
        self.run.side_effect = run

    def test_claude_runner_builds_a_toolless_command(self):
        with patch.dict(brain.os.environ, {"LINEAR_API_KEY": "private", "CLAUDECODE": "1",
                                           "CLAUDE_CODE_ENTRYPOINT": "cli", "ANTHROPIC_API_KEY": "key",
                                           "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "token"}):
            result = brain.consult(self.root, "permission", "CONTEXT")
        self.assertEqual(result["verdict"], "allow")
        args, options = self.args(), self.run.call_args.kwargs
        self.assertEqual(args[0], "/usr/local/bin/claude")
        for flag in ("-p", "--safe-mode", "--no-session-persistence"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--output-format") + 1], "json")
        self.assertEqual(args[args.index("--setting-sources") + 1], "project")
        self.assertNotIn("--model", args)
        self.assertNotIn("CONTEXT", args)
        self.assertIn("CONTEXT", options["input"])
        self.assertIn(json.dumps(brain.schema("permission")), options["input"])
        for key in ("LINEAR_API_KEY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            self.assertNotIn(key, options["env"])
        # Users who sign in with an API key, Bedrock or Vertex keep that access, as Home Chat does.
        self.assertEqual(options["env"]["ANTHROPIC_API_KEY"], "key")
        self.assertEqual(options["env"]["CLAUDE_CODE_USE_BEDROCK"], "1")
        self.assertEqual(options["env"]["CLAUDE_CODE_OAUTH_TOKEN"], "token")

    def test_codex_runner_reads_the_last_message(self):
        self.configure(bot_agent="codex", effort="high")
        verdict = {"verdict": "deny", "summary": "Risky.", "message": "No."}
        self.codex_answers(verdict)
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT"), verdict)
        args, options = self.args(), self.run.call_args.kwargs
        self.assertEqual(args[:2], ["/usr/local/bin/codex", "exec"])
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertIn("--skip-git-repo-check", args)
        self.assertIn("--ephemeral", args)
        self.assertIn('model_reasoning_effort="high"', args)
        self.assertNotIn('web_search="live"', args)
        self.assertIn('web_search="disabled"', args)
        # User config can add MCP servers that run outside the sandbox, so assessments skip it.
        self.assertIn("--ignore-user-config", args)
        disabled = {args[i + 1] for i, arg in enumerate(args) if arg == "--disable"}
        self.assertLessEqual({"shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use",
                              "in_app_browser", "image_generation"}, disabled)
        self.assertEqual(args[-1], "-")
        self.assertIn("CONTEXT", options["input"])
        self.assertFalse(Path(args[args.index("-o") + 1]).exists())
        self.assertEqual(brain.consult_error(self.root), "")

    def test_codex_runner_falls_back_when_only_codex_is_installed(self):
        self.which.side_effect = installed("codex")
        self.codex_answers({"verdict": "allow", "summary": "Fine.", "message": ""})
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT")["verdict"], "allow")
        self.assertTrue(self.args()[0].endswith("codex"))
        self.which.side_effect = installed("claude")
        self.configure(bot_agent="codex")
        self.assertEqual(brain.bot_agent(self.root), "claude")

    def test_codex_limit_and_failures_are_reported_by_name(self):
        self.configure(bot_agent="codex", codex_fallback_model="backup")
        limited = Mock(returncode=1, stdout="", stderr="user\nsecret\nERROR: You\u2019ve hit your usage limit. Visit x")
        self.run.side_effect = [limited, limited]
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertEqual(self.args()[self.args().index("-m") + 1], "backup")
        self.assertEqual(brain.consult_error(self.root), "Codex reached its usage limit.")
        # The prompt echo can mention limits; only Codex's own error lines count.
        self.run.side_effect = [Mock(returncode=1, stdout="", stderr="user\nusage limit\nERROR: boom")]
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(brain.consult_error(self.root),
                         "Codex could not complete the assessment. Check that it is signed in.")

    def test_no_agent_installed_sets_a_plain_error(self):
        self.which.side_effect = installed()
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertEqual(brain.consult_error(self.root),
                         "Install Claude Code or Codex and sign in to enable bot assessments.")
        self.run.assert_not_called()

    def test_only_a_complete_final_verdict_can_reach_the_manager(self):
        for result in (
            reply({"verdict": "allow"}),
            reply({"verdict": "bogus", "summary": "x", "message": ""}),
            reply({"verdict": "allow", "summary": [], "message": ""}),
            Mock(returncode=0, stdout='{"type":"result","is_error":true,"result":"allow"}'),
            Mock(returncode=1, stdout=reply({"verdict": "allow", "summary": "x", "message": ""}).stdout),
            Mock(returncode=0, stdout=""),
        ):
            self.run.return_value = result
            self.assertIsNone(brain.consult(self.root, "permission", "secret context"))
            self.assertTrue(brain.consult_error(self.root))
            self.assertNotIn("secret", brain.consult_error(self.root))
        self.assertIn("Claude Code", brain.consult_error(self.root))

    def test_a_fenced_reply_is_read(self):
        verdict = {"verdict": "allow", "summary": "Fine.", "message": ""}
        self.run.return_value = Mock(returncode=0, stdout=json.dumps(
            {"type": "result", "result": "```json\n" + json.dumps(verdict) + "\n```"}))
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT"), verdict)
        self.assertEqual(self.run.call_count, 1)

    def test_a_reply_outside_the_schema_is_asked_again_once(self):
        verdict = {"verdict": "allow", "summary": "Fine.", "message": ""}
        prose = Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "Here it is: " + json.dumps(verdict)}))
        self.run.side_effect = [prose, reply(verdict)]
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT"), verdict)
        self.assertEqual(self.run.call_count, 2)
        self.assertIn("did not match the schema", self.run.call_args.kwargs["input"])
        # A second off-schema reply ends the assessment rather than spending the whole round limit.
        self.run.reset_mock()
        self.run.side_effect = [reply({"verdict": "allow"}), prose, reply(verdict)]
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertEqual(self.run.call_count, 2)

    def test_unknown_trigger_and_timeout(self):
        self.assertIsNone(brain.consult(self.root, "nonsense", "CONTEXT"))
        self.run.assert_not_called()
        self.run.side_effect = subprocess.TimeoutExpired("claude", 150)
        self.assertIsNone(brain.consult(self.root, "stop", "CONTEXT"))

    def test_usage_limit_retries_only_the_configured_fallback(self):
        self.configure(fallback_model="backup")
        limited = Mock(returncode=1, stdout=json.dumps(
            {"type": "result", "is_error": True, "result": "You've hit your usage limit token=secret"}))
        self.run.side_effect = [limited, reply({"verdict": "allow", "summary": "ok", "message": ""})]
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT")["verdict"], "allow")
        self.assertEqual(self.args()[self.args().index("--model") + 1], "backup")
        self.assertEqual(brain.consult_error(self.root), "")
        self.run.side_effect = [limited, limited]
        self.assertIsNone(brain.consult(self.root, "permission", "CONTEXT"))
        self.assertNotIn("secret", brain.consult_error(self.root))
        self.assertEqual(brain.consult_error(self.root), "Claude Code reached its usage limit.")
        # An assessment that mentions limits is still an assessment.
        self.run.side_effect = None
        self.run.return_value = reply({"verdict": "allow", "summary": "Raise the usage limit.", "message": ""})
        self.assertEqual(brain.consult(self.root, "permission", "CONTEXT")["verdict"], "allow")

    def test_models_are_per_agent(self):
        self.configure(model="opus", codex_model="gpt-x")
        self.assertEqual(brain.models(self.root, "claude"), ["opus"])
        self.assertEqual(brain.models(self.root, "codex"), ["gpt-x"])
        self.configure(claude_model="sonnet", model="opus", claude_fallback_model="sonnet", codex_fallback_model="b")
        self.assertEqual(brain.models(self.root, "claude"), ["sonnet"])
        self.assertEqual(brain.models(self.root, "codex"), [None, "b"])
        self.configure(model="opus", bot_agent="codex")
        self.assertEqual(brain.models(self.root, "codex"), [None])
        self.codex_answers({"verdict": "allow", "summary": "Fine.", "message": ""})
        brain.consult(self.root, "permission", "CONTEXT")
        self.assertNotIn("-m", self.args())
        self.assertNotIn("opus", self.args())

    def test_investigations_get_web_tools_only(self):
        brain.consult(self.root, "permission", "CONTEXT", investigate=True)
        args = self.args()
        self.assertEqual(args[args.index("--tools") + 1], "WebFetch,WebSearch")
        allowed = args[args.index("--allowedTools") + 1:args.index("--allowedTools") + 3]
        self.assertEqual(allowed, ["WebFetch", "WebSearch"])
        self.configure(bot_agent="codex")
        self.codex_answers({"verdict": "allow", "summary": "Fine.", "message": ""})
        brain.consult(self.root, "permission", "CONTEXT", investigate=True)
        args = self.args()
        self.assertIn('web_search="live"', args)
        self.assertNotIn('web_search="disabled"', args)
        self.assertIn("--ignore-user-config", args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")

    def test_scheduled_runs_keep_user_permissions_with_bridge_rules(self):
        self.run.return_value = Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "Done."}))
        text = brain.agent_reply("claude", "PROMPT", timeout=5, cwd=self.root, env={}, system="GUIDE",
                                 mode="user", allow=("Bash(bridge *)",), writable=(str(self.root),))
        self.assertEqual(text, "Done.")
        args = self.args()
        self.assertNotIn("--safe-mode", args)
        self.assertNotIn("--tools", args)
        self.assertEqual(args[args.index("--allowedTools") + 1], "Bash(bridge *)")
        self.assertEqual(args[args.index("--append-system-prompt") + 1], "GUIDE")
        self.codex_answers("Done.")
        brain.agent_reply("codex", "PROMPT", timeout=5, cwd=self.root, env={}, system="GUIDE",
                          mode="user", allow=("Bash(bridge *)",), writable=(str(self.root),))
        args = self.args()
        self.assertEqual(args[args.index("--sandbox") + 1], "workspace-write")
        self.assertIn("sandbox_workspace_write.writable_roots=" + json.dumps([str(self.root)]), args)
        self.assertEqual(self.run.call_args.kwargs["input"], "GUIDE\n\nPROMPT")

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
        self.assertEqual(self.args()[self.args().index("--tools") + 1], "WebFetch,WebSearch")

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
        (self.root / "manager/config.json").write_text('{"model":"my-model","effort":"high"}')
        with ascii_locale():
            brain.remember(self.root, ["Prefer café."])
            brain.consult(self.root, "permission", "CONTEXT")
        self.assertIn("Prefer café.", self.run.call_args.kwargs["input"])
        self.assertEqual(self.args()[self.args().index("--model") + 1], "my-model")
        self.assertEqual(self.args()[self.args().index("--effort") + 1], "high")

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

    def test_schema_accepts_replies_with_and_without_ledger_fields(self):
        sweep, stop = brain.schema("sweep"), brain.schema("stop")
        plain = {"summary": "Looked.", "briefing": "All moving.", "actions": [
            {"terminal": "t1", "action": "tell", "message": "Run the tests."}],
            "asks": [{"stream": "w1", "terminal": "", "summary": "Which host?", "options": [], "recommendation": ""}]}
        ledger = dict(plain, actions=[dict(plain["actions"][0], expect="The tests pass.", check_minutes=20)],
                      asks=[dict(plain["asks"][0], kind="approve", pull="https://github.com/o/r/pull/12")],
                      commitments=[{"stream": "w1"}, {"stream": "w2", "outcome": "Checkout is live.", "waiting_on": "ci",
                                                      "waiting_for": "checks", "next_step": "Merge.", "check_minutes": 30,
                                                      "hold": ""}])
        verdict = {"verdict": "stop", "summary": "Done.", "message": ""}
        for spec, reply in ((sweep, plain), (sweep, ledger), (stop, verdict),
                            (stop, dict(verdict, commitment={"stream": "w1", "waiting_on": "agent"},
                                        ask={"summary": "Approve?", "options": [], "recommendation": "", "kind": "approve"})),
                            (stop, dict(verdict, commitment={"waiting_for": "CI on PR 12"}))):
            self.assertTrue(brain._matches(reply, spec), reply)
        for spec, reply in ((sweep, dict(plain, commitments=[{"outcome": "No stream."}])),
                            (sweep, dict(plain, commitments=[{"stream": "w1", "check_minutes": "20"}])),
                            (stop, dict(verdict, commitment=[{"stream": "w1"}]))):
            self.assertFalse(brain._matches(reply, spec), reply)

    def test_required_keys_follow_the_trigger(self):
        self.run.return_value = reply({"reply": "Done.", "actions": []})
        self.assertEqual(brain.consult(self.root, "chat", "CONTEXT"), {"reply": "Done.", "actions": []})
        self.assertIsNone(brain.consult(self.root, "sweep", "CONTEXT"))


if __name__ == "__main__":
    unittest.main()
