"""Scoped standing rules: storage beside plain-text rules, trigger matching, session deduplication and hook output."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_binary
import manager_store as store
import scoped_rules
import test_agy_session as agy_fixture
import test_workstream_terminals as fixture

streams = fixture.streams
OPENCODE = shutil.which("opencode")


def setUpModule():
    core_binary.build()


def scoped(text, paths=(), commands=(), phase="tool"):
    return dict(text=text, paths=list(paths), commands=list(commands), phase=phase)


SWIFT = scoped("Check the layout in both appearances.", paths=["Sources/*.swift"])
PUSH = scoped("Run the full suite first.", commands=[r"build\.sh|git push"])
HANDOFF = scoped("Paste the unedited test output.", phase="handoff")


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = str(self.root / "repo")

    def rules(self):
        return store.rules_summary(self.root, self.project)["rules"]

    def test_plain_rules_keep_their_file_and_context_byte_for_byte(self):
        path = store.rules_path(self.root, self.project)
        path.parent.mkdir(parents=True)
        text = "Written by hand.\n\n\n## Standing rule\n\nFirst\n\n## Standing rule   \nSecond\nline two\n\n\n"
        path.write_text(text)
        self.assertEqual(self.rules(), ["First", "Second\nline two"])
        self.assertEqual(store.project_rules(self.root, self.project), text)
        self.assertEqual(scoped_rules.session_rules(self.root, self.project, "claude"), text)

    def test_scoped_rules_round_trip_beside_plain_ones(self):
        rules = ["Plain", SWIFT, PUSH, HANDOFF, scoped("Any tool.")]
        store.save_rules(self.root, self.project, rules, previous=[])
        self.assertEqual(self.rules(), rules)
        with self.assertRaisesRegex(ValueError, "changed"):
            store.save_rules(self.root, self.project, [], previous=["Plain", dict(SWIFT, paths=["Tests/*"])])
        store.save_rules(self.root, self.project, ["Plain", SWIFT], previous=rules)
        self.assertEqual(self.rules(), ["Plain", SWIFT])

    def test_a_trigger_may_contain_a_comment_end(self):
        rule = scoped("Careful.", commands=["echo --> out"])
        store.save_rules(self.root, self.project, [rule])
        self.assertEqual(self.rules(), [rule])

    def test_always_and_unscoped_objects_become_plain_rules(self):
        store.save_rules(self.root, self.project, [dict(text="A"), scoped("B", phase="always"),
                                                   scoped("C", paths=["x"], phase="always"), scoped("  ")])
        self.assertEqual(self.rules(), ["A", "B", "C"])
        self.assertNotIn("meridian-scope", store.rules_text(self.root, self.project))

    def test_triggers_without_a_phase_apply_to_tools(self):
        store.save_rules(self.root, self.project, [dict(text="A", paths=["*.py"])])
        self.assertEqual(self.rules(), [scoped("A", paths=["*.py"])])

    def test_invalid_scopes_are_refused(self):
        for bad in (scoped("x", commands=["("]), scoped("x", phase="later"), scoped("x", paths=[1]), dict(paths=["a"]),
                    dict(text="x", paths="Sources"), scoped("x", paths=["a"], phase="handoff"), scoped("x", paths=["a\nb"])):
            with self.assertRaises(ValueError, msg=str(bad)):
                store.save_rules(self.root, self.project, [bad])
        with self.assertRaisesRegex(ValueError, r"The command pattern \(\?-x:\(\?x\)\) is not a valid regular expression: "):
            store.save_rules(self.root, self.project, [scoped("x", commands=["(?-x:(?x))"])])
        self.assertFalse(store.rules_path(self.root, self.project).exists())

    def test_an_unreadable_scope_keeps_the_rule_always_on(self):
        # A hand edit that breaks the scope must not make the rule disappear.
        store.save_rules(self.root, self.project, [SWIFT])
        path = store.rules_path(self.root, self.project)
        others = path.read_text()
        for header in ("<!-- meridian-scope: {oops -->", '<!-- meridian-scope: {"commands":["("]} -->',
                       '<!-- meridian-scope: {"commands":["(?-x:(?x))"]} -->', '<!-- meridian-scope: [] -->'):
            block = header + "\n\nStill applies."
            path.write_text(others + "\n## Standing rule\n\n" + block + "\n")
            self.assertEqual(self.rules(), [SWIFT, block])
            self.assertIn("Still applies.", scoped_rules.session_rules(self.root, self.project, "claude"))

    def test_only_agents_with_hooks_start_without_the_scoped_rules(self):
        store.save_rules(self.root, self.project, ["Global", SWIFT, HANDOFF])
        for provider in ("claude", "agy", "opencode"):
            text = scoped_rules.session_rules(self.root, self.project, provider)
            self.assertIn("Global", text)
            self.assertNotIn(SWIFT["text"], text)
            self.assertNotIn(HANDOFF["text"], text)
        # Codex has no tool hooks, and reviewers read project_rules: they get each rule with its scope in words.
        for text in (scoped_rules.session_rules(self.root, self.project, "codex"), store.project_rules(self.root, self.project)):
            self.assertIn("Applies only when touching files matching Sources/*.swift.\n\n" + SWIFT["text"], text)
            self.assertIn("Applies only when handing off finished work.\n\n" + HANDOFF["text"], text)
            self.assertNotIn("meridian-scope", text)

    def test_a_project_with_only_scoped_rules_adds_nothing_at_start(self):
        store.save_rules(self.root, self.project, [SWIFT])
        self.assertEqual(scoped_rules.session_rules(self.root, self.project, "claude"), "")
        self.assertEqual(scoped_rules.session_rules(self.root, "", "claude"), "")


class MatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Meridian's own worktrees live under "Application Support", so the root has a space.
        self.root = Path(temp.name).resolve() / "Application Support" / "repo"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "Sources" / "deep").mkdir(parents=True)

    def hits(self, rule, tool_input, cwd=None):
        return scoped_rules.matches(rule, tool_input, [str(cwd or self.root)])

    def path(self, glob, name, cwd=None):
        return self.hits(scoped("r", paths=[glob]), dict(file_path=name), cwd)

    def test_path_globs(self):
        absolute = str(self.root / "Sources/App.swift")
        for glob, name, expected in (
                ("Sources/*.swift", absolute, True), ("Sources/*.swift", "Sources/App.swift", True),
                ("./Sources/*.swift", absolute, True), ("Sources/*.swift", str(self.root / "Sources/deep/A.swift"), False),
                ("Sources/**/*.swift", absolute, True), ("Sources/**/*.swift", str(self.root / "Sources/deep/A.swift"), True),
                ("Sources/", str(self.root / "Sources/deep/A.swift"), True), ("Sources/**", absolute, True),
                ("*.swift", absolute, True), ("*.swift", str(self.root / "Sources/a.py"), False),
                ("*.{py,swift}", absolute, True), ("*.{py,js}", absolute, False), ("App.swif?", absolute, True),
                ("[A-B]pp.swift", absolute, True), ("[!A]pp.swift", absolute, False), ("a{b", str(self.root / "a{b"), True),
                ("sources/*.swift", absolute, False), (absolute, absolute, True),
                ("Sources/*.swift", "/elsewhere/Sources/App.swift", False)):
            self.assertEqual(self.path(glob, name), expected, (glob, name))

    def test_paths_are_relative_to_the_repository_not_the_current_folder(self):
        self.assertTrue(self.path("Sources/*.swift", "App.swift", cwd=self.root / "Sources"))
        self.assertTrue(self.path("Sources/*.swift", str(self.root / "Sources/App.swift"), cwd=self.root / "Sources/deep"))

    def test_a_symlinked_folder_still_matches(self):
        link = self.root.parent / "link"
        link.symlink_to(self.root)
        self.assertTrue(self.path("Sources/*.swift", str(link / "Sources/App.swift")))
        self.assertTrue(self.path("Sources/*.swift", str(self.root / "Sources/App.swift"), cwd=link))

    def test_every_agents_tool_arguments_are_read(self):
        rule = scoped("r", paths=["Sources/*.swift"])
        name = str(self.root / "Sources/App.swift")
        for arguments in (dict(notebook_path=name), dict(filePath=name), dict(AbsolutePath=name), dict(TargetFile=name),
                          dict(path=name), dict(edits=[dict(file_path=name)]), dict(files=[name]),
                          dict(patchText="*** Begin Patch\n*** Update File: Sources/App.swift\n@@"),
                          dict(command="sed -i '' s/a/b/ Sources/App.swift"), dict(CommandLine=f"cat '{name}'"),
                          dict(command=f"cat > {name.replace(' ', chr(92) + ' ')} <<'E'\nx\nE"),
                          dict(command="echo it's; cat Sources/App.swift")):
            self.assertTrue(self.hits(rule, arguments), arguments)
        for arguments in (dict(content="Sources/App.swift"), dict(description="Edit Sources/App.swift"), {}, None, "x",
                          dict(command="curl https://example.com/Sources/App.swift"), dict(path=None)):
            self.assertFalse(self.hits(rule, arguments), arguments)

    def test_a_command_that_only_prints_a_name_touches_nothing(self):
        rule = scoped("r", paths=["Sources/*.swift"])
        for command in ("echo Sources/App.swift", "printf '%s\\n' Sources/App.swift", "true && echo Sources/App.swift | wc -l",
                        "echo it's Sources/App.swift"):
            self.assertFalse(self.hits(rule, dict(command=command)), command)
        for command in ("echo x > Sources/App.swift", "echo x\ncat Sources/App.swift", "echo x; rm Sources/App.swift"):
            self.assertTrue(self.hits(rule, dict(command=command)), command)

    def test_a_command_is_read_from_the_folder_it_changes_to(self):
        rule = scoped("r", paths=["Sources/*.swift"])
        for command in ("cd Sources && cat App.swift", "cd Sources/deep; cat ../App.swift", "cd Sources\ncat App.swift",
                        f"cd '{self.root}/Sources' && cat App.swift", 'cd "$HOME"; cat Sources/App.swift'):
            self.assertTrue(self.hits(rule, dict(command=command)), command)
        for command in ("cat App.swift", "cd Sources/deep && cat App.swift", "cd /elsewhere && cat Sources/App.swift"):
            self.assertFalse(self.hits(rule, dict(command=command)), command)

    def test_command_regexes(self):
        for command, expected in (("./build.sh", True), ("cd x && git push origin", True), ("git status", False),
                                  ("buildXsh", False)):
            self.assertEqual(self.hits(PUSH, dict(command=command)), expected, command)
        self.assertFalse(self.hits(PUSH, dict(file_path="build.sh")))  # Editing a file runs nothing.

    def test_paths_and_commands_are_alternatives(self):
        rule = scoped("r", paths=["*.py"], commands=["git push"])
        self.assertTrue(self.hits(rule, dict(file_path="a.py")))
        self.assertTrue(self.hits(rule, dict(command="git push")))
        self.assertFalse(self.hits(rule, dict(command="ls")))

    def test_phases(self):
        self.assertTrue(self.hits(scoped("r"), dict(query="x")))  # No path or command: any tool call.
        self.assertFalse(self.hits(HANDOFF, dict(command="ls")))
        self.assertFalse(self.hits("Plain", dict(command="ls")))

    def test_a_runaway_regex_gives_up(self):
        rule = scoped("r", commands=["(a+)+$"])
        start = time.monotonic()
        self.assertFalse(self.hits(rule, dict(command="a" * 60 + "!")))
        self.assertLess(time.monotonic() - start, 5)

    def test_a_pattern_that_cannot_be_read_never_hides_the_other_rules(self):
        self.assertFalse(self.path("a[]b", "Sources/App.swift"))
        self.assertTrue(self.path("a[]b", "a[]b"))

    def test_brace_groups_that_multiply_stay_cheap(self):
        glob = "{a,b,c,d,e,f,g,h}" * 12  # 8^12 alternatives.
        start = time.monotonic()
        self.assertFalse(self.path(glob, "Sources/App.swift"))
        self.assertTrue(self.path(glob, "aaaaaaaaaaaa"))
        self.assertLess(time.monotonic() - start, 5)

    def test_slow_path_matching_gives_up(self):
        start = time.monotonic()
        self.assertFalse(self.path("**a" * 30 + "x", "a" * 3000))
        self.assertLess(time.monotonic() - start, 5)


# As many and as long triggers as a rule may have, and a text longer than one message.
HUGE = scoped("Start. " + "x" * 9000 + " End.", paths=[f"{n:02}" + "p" * 498 for n in range(49)] + ["Sources/*.swift"],
              commands=[f"{n:02}" + "c" * 498 for n in range(50)])


def expect_no_open_write(case):
    """The core writes from another process: a call while this one has written and not committed waits, then fails."""
    call, late = scoped_rules.core_client.call, []

    def checked(root, group, command, *args, **options):
        path = streams.ROOT / "activity.sqlite"
        if path.exists():
            other = sqlite3.connect(path, timeout=0, isolation_level=None)
            try:
                other.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                late.append(command)
            other.close()
        return call(root, group, command, *args, **options)
    changed = patch.object(scoped_rules.core_client, "call", side_effect=checked)
    changed.start()
    case.addCleanup(lambda: case.assertEqual(late, [], "called while a write was open"))
    case.addCleanup(changed.stop)


class HookCase(unittest.TestCase):
    provider = "claude"

    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.root = streams.ROOT
        self.folder = self.root / "checkout"
        (self.folder / ".git").mkdir(parents=True)
        self.key = self.env.register(provider=self.provider, state="Working", sid="sid")
        self.project = store.project_key(self.env.parent["metadata"])
        with streams.database() as db:
            store.set_setting(db, "project:" + self.env.parent["id"], self.project)
            store.set_setting(db, "paused", "1")  # No manager consult.
        store.save_rules(self.root, self.project, ["Global rule.", SWIFT, PUSH, HANDOFF])
        expect_no_open_write(self)


class ClaudeHookTests(HookCase):
    def hook(self, name, **event):
        out = self.env.run_hook(self.key, "sid", hook_event_name=name, cwd=str(self.folder), **event)
        return json.loads(out) if out.strip() else None  # One JSON document at most, or Claude ignores it.

    def tool(self, tool_input, name="PreToolUse", tool="Edit", **event):
        found = self.hook(name, tool_name=tool, tool_input=tool_input, **event)
        return (found or {}).get("hookSpecificOutput", {})

    def edit(self, **event):
        return self.tool(dict(file_path=str(self.folder / "Sources/App.swift")), **event)

    def test_start_and_prompts_carry_only_global_rules(self):
        for name in ("SessionStart", "UserPromptSubmit"):
            text = self.hook(name, prompt="Go")["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Global rule.", text)
            for rule in (SWIFT, PUSH, HANDOFF):
                self.assertNotIn(rule["text"], text)

    def test_a_matching_tool_call_gets_its_rule_once(self):
        self.assertEqual(self.tool(dict(file_path=str(self.folder / "README.md"))), {})
        output = self.edit()
        self.assertEqual(set(output), {"hookEventName", "additionalContext"})  # Never decides the permission.
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertIn(SWIFT["text"], output["additionalContext"])
        self.assertNotIn(PUSH["text"], output["additionalContext"])
        self.assertNotIn("Global rule.", output["additionalContext"])
        self.assertEqual(self.edit(), {})
        self.assertEqual(self.edit(name="PostToolUse"), {})
        self.assertIn(PUSH["text"], self.tool(dict(command="git push"), tool="Bash")["additionalContext"])

    def test_an_oversized_rule_arrives_whole(self):
        store.save_rules(self.root, self.project, [HUGE])
        text = self.edit()["additionalContext"]
        self.assertTrue(HUGE["text"] in text, len(text))
        self.assertLess(len(text), len(HUGE["text"]) + 3000)  # Its long lists are shortened instead.
        self.assertIn(" more", text)

    def test_a_subagent_gets_the_rule_in_its_own_context(self):
        self.assertIn("additionalContext", self.edit())
        self.assertIn(SWIFT["text"], self.edit(agent_id="a1", agent_type="Explore")["additionalContext"])
        self.assertEqual(self.edit(agent_id="a1", agent_type="Explore"), {})

    def test_compaction_makes_rules_available_again_and_resume_does_not(self):
        self.edit()
        self.hook("SessionStart", source="resume")
        self.assertEqual(self.edit(), {})
        self.hook("SessionStart", source="compact")
        self.assertIn(SWIFT["text"], self.edit()["additionalContext"])

    def test_a_denied_call_keeps_the_rule_for_the_one_that_runs(self):
        for decision in ("deny", "ask"):
            held = streams.manager.Outcome(streams.manager.pre_tool(decision, permissionDecisionReason="No."), None, None)
            with patch.object(streams.substreams, "hook_outcome", return_value=held), \
                    patch.object(scoped_rules, "tool_rules") as matching:
                self.assertEqual(self.edit(), held.output["hookSpecificOutput"])
            matching.assert_not_called()  # The answer never waits for matching.
        # Approved by the owner: the call ran.
        self.assertIn(SWIFT["text"], self.edit(name="PostToolUse")["additionalContext"])

    def test_the_rule_joins_an_existing_answer(self):
        allow = streams.manager.Outcome(streams.manager.pre_tool("allow", permissionDecisionReason="Yes."), None, None)
        with patch.object(streams.substreams, "hook_outcome", return_value=allow):
            output = self.edit()
        self.assertEqual((output["permissionDecision"], output["permissionDecisionReason"]), ("allow", "Yes."))
        self.assertIn(SWIFT["text"], output["additionalContext"])
        planned = streams.manager.Outcome(dict(hookSpecificOutput=dict(hookEventName="PostToolUse", additionalContext="Plan.")),
                                          None, None)
        with patch.object(streams.substreams, "hook_outcome", return_value=planned):
            text = self.tool(dict(command="git push"), name="PostToolUse", tool="Bash")["additionalContext"]
        self.assertTrue(text.startswith("Plan.\n") and PUSH["text"] in text, text)

    def test_a_failure_never_costs_the_answer(self):
        allow = streams.manager.Outcome(streams.manager.pre_tool("allow"), None, None)
        with patch.object(streams.substreams, "hook_outcome", return_value=allow), \
                patch.object(scoped_rules.core_client, "call", side_effect=ValueError("database is locked")) as call:
            self.assertEqual(self.edit(), allow.output["hookSpecificOutput"])
        call.assert_called_once()

    def test_a_project_without_scoped_rules_starts_no_process(self):
        store.save_rules(self.root, self.project, ["Global rule."])
        with patch.object(scoped_rules.core_client, "call") as call:
            self.edit()
            self.edit(name="PostToolUse")
            self.hook("Stop", last_assistant_message="Ready.\n<!-- meridian-review\nRequest: x\n-->")
            text = self.hook("UserPromptSubmit", prompt="Go")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Global rule.", text)
        self.assertEqual([c for c in call.call_args_list if c[0][1] == "rules"], [])

    def test_how_many_calls_a_hook_makes_in_a_project_with_rules(self):
        calls, call = [], scoped_rules.core_client.call

        def count(root, group, command, **options):
            calls.append(command)
            return call(root, group, command, **options)
        swift = dict(file_path=str(self.folder / "Sources/App.swift"))
        handoff = "Ready.\n<!-- meridian-review\nRequest: x\n-->"
        with patch.object(scoped_rules.core_client, "call", side_effect=count):
            for expected, name, event in (
                    (["tool"], "PreToolUse", dict(tool_name="Edit", tool_input=swift)),
                    (["tool"], "PostToolUse", dict(tool_name="Edit", tool_input=swift)),
                    (["handoff"], "Stop", dict(last_assistant_message=handoff)),
                    (["document"], "UserPromptSubmit", dict(prompt="Go")),
                    # The rules file for the agent, and after compaction the rules it no longer has.
                    (["document", "forget"], "SessionStart", dict(source="compact")),
                    (["document"], "SessionStart", dict(source="resume"))):
                calls.clear()
                self.hook(name, **event)
                self.assertEqual([c for c in calls if c != "capture"], expected, name)

    def test_another_session_gets_nothing(self):
        out = self.env.run_hook(self.key, "sid", hook_event_name="PreToolUse", session_id="someone-else", tool_name="Edit",
                                tool_input=dict(file_path=str(self.folder / "Sources/App.swift")), cwd=str(self.folder))
        self.assertEqual(out, "")

    REPLY = "Done.\n<!-- meridian-review\nRequest: Fix it\nEvidence: Tests pass\n-->"

    def test_a_handoff_is_returned_once_with_its_rules(self):
        with patch.object(streams, "capture_handoff", side_effect=lambda key, sid, detail: ("Review", detail)) as capture:
            self.assertIsNone(self.hook("Stop", last_assistant_message="Which one do you want?"))
            capture.reset_mock()
            output = self.hook("Stop", last_assistant_message=self.REPLY)
            self.assertEqual(output["decision"], "block")
            self.assertIn(HANDOFF["text"], output["reason"])
            self.assertNotIn(SWIFT["text"], output["reason"])
            capture.assert_not_called()  # The first reply queues no review.
            self.assertEqual(self.env.activity(self.key)[0], "Working")
            self.assertIsNone(self.hook("Stop", last_assistant_message=self.REPLY, stop_hook_active=True))
            capture.assert_called_once()
        self.assertEqual(self.env.activity(self.key)[0], "Review")

    def test_a_question_is_never_sent_back(self):
        with streams.database() as db:
            store.mark_question(db, self.env.parent["id"])
        self.assertIsNone(self.hook("Stop", last_assistant_message=self.REPLY))


class CodexContextTests(HookCase):
    provider = "codex"

    def test_codex_starts_with_every_rule_and_its_scope(self):
        text = streams.agent_context(self.key, "SessionStart")
        for expected in ("Global rule.", SWIFT["text"], "Applies only when touching files matching Sources/*.swift."):
            self.assertIn(expected, text)


class OpenCodeTests(HookCase):
    provider = "opencode"

    def setUp(self):
        super().setUp()
        with streams.database() as db:
            store.set_setting(db, "opencode_launch:" + self.key, "launch")

    def rules(self, launch="launch", **message):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(message))), redirect_stdout(out):
            streams.main("opencode-rules", self.key, "sid", launch)
        return json.loads(out.getvalue())["text"]

    def edit(self, session="sid", **extra):
        return self.rules(session=session, input=dict(filePath="Sources/App.swift"), cwd=str(self.folder), **extra)

    def test_tool_rules_once_per_session(self):
        self.assertEqual(self.edit(launch="stale"), "")
        self.assertIn(SWIFT["text"], self.edit())
        self.assertEqual(self.edit(), "")
        self.assertIn(SWIFT["text"], self.edit(session="child"))
        self.rules(compacted="sid")
        self.assertIn(SWIFT["text"], self.edit())
        self.assertEqual(self.edit(session="child"), "")

    def test_handoff_rules_once(self):
        self.assertEqual(self.rules(handoff="Just an answer."), "")
        for _ in range(2):  # Until the plugin confirms that the conversation took them.
            self.assertIn(HANDOFF["text"], self.rules(handoff=ClaudeHookTests.REPLY))
        self.rules(delivered=True)
        self.assertEqual(self.rules(handoff=ClaudeHookTests.REPLY), "")

    PLUGIN = """
        const { default: plugin } = await import(process.env.PLUGIN)
        const { failures, missing, reply, turns } = JSON.parse(process.env.CASE)
        const sent = [], hooks = {}
        let left = failures
        const ctx = {
          shell: { hook: async () => {} },
          tool: { hook: async (name, run) => { hooks[name] = run } },
          session: { synthetic: async ({ text }) => { if (left-- > 0) throw new Error("offline"); sent.push(text) } },
          event: { async *subscribe() {
            for (let turn = 0; turn < turns; turn++) {
              yield { type: "session.execution.started", data: { sessionID: "sid" } }
              yield { type: "session.text.ended", data: { sessionID: "sid", text: reply } }
              yield { type: "session.execution.succeeded", data: { sessionID: "sid" } }
            }
            setTimeout(() => console.log(JSON.stringify({ sent, hooks: Object.keys(hooks) })), 0)
          } },
        }
        for (const name of missing) delete ctx[name]
        await plugin.setup(ctx)
    """

    def plugin(self, turns=1, failures=0, missing=(), reply=None):
        """The real plugin and bridge, with a stand-in for OpenCode's own API."""
        import subprocess
        sources = Path(streams.__file__).resolve().parent
        env = dict(os.environ, MERIDIAN_HOME=str(self.root), MERIDIAN_OC_SESSION="sid", MERIDIAN_TERMINAL=self.key,
                   MERIDIAN_OC_LAUNCH="launch", MERIDIAN_OC_PYTHON=sys.executable, MERIDIAN_OC_BRIDGE=str(sources / "streams.py"),
                   MERIDIAN_OC_RULES=str(store.rules_path(self.root, self.project)),
                   PLUGIN=(sources / "opencode-plugin/index.js").as_uri(),
                   CASE=json.dumps(dict(turns=turns, failures=failures, missing=list(missing), reply=reply or ClaudeHookTests.REPLY)))
        script = self.root / "plugin.mjs"
        script.write_text(self.PLUGIN)
        # OpenCode is a Bun program and runs a script in its own runtime when asked.
        done = subprocess.run([OPENCODE, "run", str(script)], env=dict(env, BUN_BE_BUN="1"), capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.splitlines()[-1])

    @unittest.skipUnless(OPENCODE, "Install OpenCode to run its plugin")
    def test_a_handoff_waits_until_its_rules_are_delivered(self):
        self.assertEqual(self.plugin(failures=1)["sent"], [])
        state, detail = self.env.activity(self.key)[:2]
        self.assertEqual(state, "Needs you")  # No review started.
        self.assertIn("hand off again", detail)
        sent = self.plugin()["sent"]
        self.assertEqual(len(sent), 1)
        self.assertIn(HANDOFF["text"], sent[0])
        self.assertEqual(self.env.activity(self.key)[0], "Working")
        self.assertEqual(self.rules(handoff=ClaudeHookTests.REPLY), "")

    @unittest.skipUnless(OPENCODE, "Install OpenCode to run its plugin")
    def test_the_plugin_reports_activity_without_the_newer_hooks(self):
        self.plugin(missing=["tool", "session"], reply="Just an answer.")
        self.assertEqual(self.env.activity(self.key)[0], "Review")


class AntigravityTests(agy_fixture.HookEventTests):
    """agy's tool hooks cannot add context, so a match waits for the hook that runs before the next model call."""
    # Only the fixture is wanted, not its own tests.
    for name in [n for n in dir(agy_fixture.HookEventTests) if n.startswith("test_")]:
        locals()[name] = None
    del name

    def setUp(self):
        super().setUp()
        (self.folder / ".git").mkdir(exist_ok=True)
        project = store.project_key(self.parent["metadata"])
        with streams.database() as db:
            store.set_setting(db, "project:mx-agy", project)
        store.save_rules(streams.ROOT, project, ["Global rule.", SWIFT, HANDOFF])
        expect_no_open_write(self)

    def edit(self, name="PreToolUse"):
        call = dict(name="write_to_file", args=dict(TargetFile=str(self.folder / "Sources/App.swift")))
        return streams.agy_event(self.event(name, toolCall=call, cwd=str(self.folder)))

    def invoke(self, number):
        steps = streams.agy_event(self.event("PreInvocation", invocationNum=number)).get("injectSteps", [])
        return "\n".join(s["systemMessage"]["systemMessage"] for s in steps)

    def test_the_rule_arrives_before_the_next_model_call_once(self):
        start = self.invoke(0)
        self.assertIn("Global rule.", start)
        self.assertNotIn(SWIFT["text"], start)
        self.assertEqual(self.invoke(1), "")
        self.assertEqual((self.edit(), self.edit("PostToolUse")), ({}, {}))  # agy refuses unknown fields here.
        self.assertIn(SWIFT["text"], self.invoke(2))
        self.edit()
        self.assertEqual(self.invoke(3), "")

    def test_an_oversized_rule_arrives_whole(self):
        store.save_rules(streams.ROOT, store.project_key(self.parent["metadata"]), [HUGE])
        self.invoke(0)
        self.edit()
        self.assertTrue(HUGE["text"] in self.invoke(1))

    def test_a_failed_lookup_of_waiting_rules_costs_no_model_call_and_no_rule(self):
        call = scoped_rules.core_client.call

        def broken(root, group, command, **arguments):
            if command == "queued":
                raise ValueError("meridian is missing")
            return call(root, group, command, **arguments)
        for number in (1, 0):  # In a turn, and at the start of the next.
            with self.subTest(number):
                store.save_rules(streams.ROOT, store.project_key(self.parent["metadata"]), [dict(SWIFT, text=f"Rule {number}.")])
                self.invoke(0)
                self.edit()
                with patch.object(scoped_rules.core_client, "call", side_effect=broken):
                    self.assertNotIn(f"Rule {number}.", self.invoke(number))
                self.assertIn(f"Rule {number}.", self.invoke(2))

    def test_a_failed_rule_lookup_still_captures_the_handoff(self):
        self.invoke(0)
        with patch.object(agy_fixture.agy_session, "last_reply", return_value=ClaudeHookTests.REPLY), \
                patch.object(scoped_rules, "handoff_rules", side_effect=sqlite3.OperationalError("locked")), \
                patch.object(streams, "capture_handoff", side_effect=lambda key, sid, detail, current: ("Review", detail)) as capture:
            self.assertEqual(streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL")), {})
        capture.assert_called_once()
        self.assertEqual(self.activity()[1], "Review")

    def test_a_rule_left_by_a_canceled_turn_arrives_with_the_next(self):
        self.invoke(0)
        self.edit()
        guide = self.invoke(0)
        self.assertIn(SWIFT["text"], guide)
        self.assertTrue(guide.endswith(agy_fixture.agy_session.turn_marker(os.environ["MERIDIAN_AGY_LAUNCH"], 2)))

    def test_a_handoff_continues_once_with_its_rules(self):
        self.invoke(0)
        with patch.object(agy_fixture.agy_session, "last_reply", return_value=ClaudeHookTests.REPLY), \
                patch.object(streams, "capture_handoff", side_effect=lambda key, sid, detail, current: ("Review", detail)) as capture:
            output = streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL"))
            self.assertEqual(output["decision"], "continue")
            self.assertIn(HANDOFF["text"], output["reason"])
            capture.assert_not_called()
            self.assertEqual(self.activity()[1], "Working")
            self.assertEqual(streams.agy_event(self.event("Stop", terminationReason="NO_TOOL_CALL")), {})
            capture.assert_called_once()


# unittest would otherwise also collect the borrowed base class from this module.
del HookCase

if __name__ == "__main__":
    unittest.main()
