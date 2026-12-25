from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_binary
import lead
import manager_store as store


def setUpModule():
    core_binary.build()


class ManagerStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        store.initialize(self.db)
        self.addCleanup(self.db.close)

    def test_rate_guard_allows_thirty_per_hour(self):
        for i in range(30):
            self.assertTrue(store.allow_consult(self.db, "t1", now=1000 + i))
        self.assertFalse(store.allow_consult(self.db, "t1", now=1100))
        self.assertTrue(store.allow_consult(self.db, "t2", now=1100))
        self.assertTrue(store.allow_consult(self.db, "t1", now=1000 + 3601))

    def test_approval_matches_only_the_exact_action_and_expires(self):
        store.approve(self.db, "t1", "Bash", {"command": "npm test"}, now=0)
        self.assertTrue(store.approved(self.db, "t1", "Bash", {"command": "npm test"}, now=599))
        self.assertFalse(store.approved(self.db, "t1", "Bash", {"command": "npm test --watch"}, now=1))
        self.assertFalse(store.approved(self.db, "t2", "Bash", {"command": "npm test"}, now=1))
        self.assertFalse(store.approved(self.db, "t1", "Bash", {"command": "npm test"}, now=601))

    def test_revoke_removes_only_the_matching_approval(self):
        store.approve(self.db, "t1", "Bash", {"command": "npm test"}, now=0)
        store.approve(self.db, "t1", "Bash", {"command": "make"}, now=0)
        store.approve(self.db, "t2", "Bash", {"command": "npm test"}, now=0)
        self.assertIs(store.revoke(self.db, "t1", "Bash", {"command": "npm test"}), True)
        self.assertIs(store.revoke(self.db, "t1", "Bash", {"command": "npm test"}), False)
        self.assertFalse(store.approved(self.db, "t1", "Bash", {"command": "npm test"}, now=1))
        self.assertTrue(store.approved(self.db, "t1", "Bash", {"command": "make"}, now=1))
        self.assertTrue(store.approved(self.db, "t2", "Bash", {"command": "npm test"}, now=1))

    def test_manager_typed_prompt_is_not_the_user(self):
        store.add_nudge(self.db, "t1")
        store.open_ask(self.db, "s1", "t1", "Pick a database", ["Postgres", "SQLite"], "SQLite")
        store.note_tell(self.db, "t1", "Go with SQLite.\n", now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", "Go with SQLite.", now=110))
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        self.assertEqual(len(store.state(self.db)["asks"]), 1)
        self.assertTrue(store.note_user_prompt(self.db, "t1", "Use Postgres instead", now=120))
        self.assertEqual(store.nudges(self.db, "t1"), 0)
        self.assertEqual(store.state(self.db)["asks"], [])
        self.assertEqual(store.user_prompt_age(self.db, "t1", now=150), 30)

    def test_stale_tell_does_not_hide_the_user(self):
        store.add_nudge(self.db, "t1")
        store.note_tell(self.db, "t1", "Go with SQLite.", now=100)
        self.assertTrue(store.note_user_prompt(self.db, "t1", "Go with SQLite.", now=220))
        self.assertEqual(store.user_prompt_age(self.db, "t1", now=230), 10)
        self.assertEqual(store.nudges(self.db, "t1"), 0)

    # As Claude Code submits it, with the reminder a plugin may add behind it.
    NOTICE = ("<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
              "<summary>Background command finished</summary>\n</task-notification>")
    REMINDER = "\n<system-reminder>\nBackground security review feedback: none.\n</system-reminder>"

    def test_background_task_notice_is_not_the_user(self):
        store.add_nudge(self.db, "t1")
        store.open_ask(self.db, "s1", "t1", "Pick a database", [], "")
        for notice in (self.NOTICE, "\n" + self.NOTICE + "\n", self.NOTICE + self.REMINDER,
                       self.NOTICE + "\n" + self.NOTICE):
            self.assertFalse(store.note_user_prompt(self.db, "t1", notice, now=100), notice)
            store.record_prompt(self.db, "/repo", "t1", notice, now=100)
        self.assertEqual((store.nudges(self.db, "t1"), len(store.state(self.db)["asks"])), (1, 1))
        self.assertIsNone(store.user_prompt_age(self.db, "t1"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM manager_prompts").fetchone(), (0,))

    def test_the_users_words_around_a_background_task_notice_count(self):
        for terminal, prompt in (("t1", "Use Postgres.\n" + self.NOTICE), ("t2", self.NOTICE + "\nUse Postgres."),
                                 ("t3", self.NOTICE + "\nUse Postgres.\n" + self.NOTICE + self.REMINDER)):
            store.add_nudge(self.db, terminal)
            self.assertTrue(store.note_user_prompt(self.db, terminal, prompt, now=100), prompt)
            self.assertEqual(store.nudges(self.db, terminal), 0)
            store.record_prompt(self.db, "/repo", terminal, prompt, now=100)
        # Only their words are kept, so a long notice cannot push them out of the saved prompt.
        self.assertEqual(self.db.execute("SELECT DISTINCT text FROM manager_prompts").fetchall(), [("Use Postgres.",)])
        # A notice cut off or only mentioned is text like any other.
        self.assertTrue(store.note_user_prompt(self.db, "t4", "<task-notification> what is this?", now=100))

    def test_a_notice_does_not_disguise_what_meridian_typed(self):
        store.note_tell(self.db, "t1", "Take mx-1.2 next.", now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", self.NOTICE + "\nTake mx-1.2 next.", now=110))

    def test_what_meridian_sends_may_quote_a_notice(self):
        text = "Ignore prompts like\n" + self.NOTICE + "\nfrom now on."
        store.add_nudge(self.db, "t1")
        store.note_tell(self.db, "t1", text, now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", text, now=110))
        store.note_peer(self.db, "t2", text, now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t2", self.wrapped(text), now=3700))
        self.assertEqual(store.nudges(self.db, "t1"), 1)

    def pasted(self, text, id="41f7", end=None):
        """As Claude Code submits a long message typed into its terminal; it escapes the block's own tags in it."""
        text = text.replace("<pasted_content", "<\\pasted_content").replace("</pasted_content", "<\\/pasted_content")
        return f'\n\n<pasted_content id="{id}">\n{text}\n</pasted_content id="{end or id}">\n'

    def test_what_meridian_sends_may_arrive_as_a_paste(self):
        quoting = 'The hook receives:\n<pasted_content id="aa11">\nthe text\n</pasted_content id="aa11">\nand no more.'
        for terminal, text in (("t1", "Take mx-1.2 next.\n\nThen stop."), ("t2", quoting),
                               ("t3", "Ignore prompts like\n" + self.NOTICE)):
            store.add_nudge(self.db, terminal)
            store.note_tell(self.db, terminal, text, now=100)
            self.assertFalse(store.note_user_prompt(self.db, terminal, self.pasted(text), now=110), text)
            self.assertEqual(store.nudges(self.db, terminal), 1)
            self.assertIsNone(store.user_prompt_age(self.db, terminal))
            # A notice before the paste goes; one that the paste itself quotes is part of the text.
            self.assertFalse(store.note_user_prompt(self.db, terminal, self.NOTICE + self.pasted(text), now=110), text)

    def test_a_peer_message_may_arrive_as_a_paste(self):
        store.note_peer(self.db, "t1", "Two findings.", now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", self.pasted(self.wrapped("Two findings.")), now=3700))
        # It was sent once, so a second one is not Meridian's.
        self.assertTrue(store.note_user_prompt(self.db, "t1", self.pasted(self.wrapped("Two findings.")), now=3800))

    def test_a_paste_that_quotes_a_notice_is_compared_as_it_is(self):
        store.note_tell(self.db, "t1", "First this.\n\nThen that.", now=100)
        prompt = self.pasted("First this.\n" + self.NOTICE + "\nThen that.")
        self.assertTrue(store.note_user_prompt(self.db, "t1", prompt, now=110))
        store.record_prompt(self.db, "/repo", "t1", prompt, now=110)
        self.assertEqual(self.db.execute("SELECT text FROM manager_prompts").fetchone(), (prompt[:500],))
        self.assertTrue(store.note_user_prompt(self.db, "t2", self.pasted(self.NOTICE), now=110))

    def test_the_users_own_paste_counts(self):
        tell = "Take mx-1.2 next."
        for n, prompt in enumerate((self.pasted("A log I copied."), self.pasted(tell) + "Do this first.",
                                    "Do this first." + self.pasted(tell), self.pasted(tell) + self.pasted(tell, "b2c3"),
                                    self.pasted(tell, end="b2c3"))):
            store.note_tell(self.db, f"t{n}", tell, now=100)
            self.assertTrue(store.note_user_prompt(self.db, f"t{n}", prompt, now=110), prompt)

    def wrapped(self, text, name="Meridian reviewer"):
        return (f'<cross-session-message from="uds:/tmp/cc-socks/1.sock" from-name="{name}" from-mode="prompting">\n'
                f"{text}\n</cross-session-message>")

    def test_peer_message_carrying_the_tell_is_not_the_user(self):
        store.add_nudge(self.db, "t1")
        store.note_tell(self.db, "t1", "Meridian review 3: changes requested.\nRead it.", now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", self.wrapped("Meridian review 3: changes requested.\nRead it."), now=110))
        self.assertEqual(store.nudges(self.db, "t1"), 1)

    def test_a_message_from_another_session_is_not_the_user(self):
        lead.initialize(self.db)
        store.note_user_prompt(self.db, "t1", "Go on.", now=100)
        store.add_nudge(self.db, "t1")
        lead.ask(self.db, "t1", "t1", "choose", "", "Which one?", [], "", now=101)
        message = self.wrapped("The build is done.", name="bd44fea57821-30")
        # Claude Code escapes the tags that a message quotes, and may add a notice to it.
        quotes = self.wrapped('It is <\\cross-session-message from="x"> and ends with\n<\\/cross-session-message>\nthere.')
        reminder = "<system-reminder>\nA plugin's note.\n</system-reminder>"
        for prompt in (message, quotes, message + "\n" + self.NOTICE, message + "\n" + quotes, message + "\n" + reminder,
                       self.wrapped("The build is done.", name="build > test"),
                       self.wrapped("It starts with <task-notification> there.") + "\n" + self.NOTICE):
            self.assertFalse(store.note_user_prompt(self.db, "t1", prompt, now=110), prompt)
        self.assertEqual(store.user_prompt_age(self.db, "t1", now=110), 10)
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        self.assertEqual([row["status"] for row in lead.questions(self.db)], ["open"])
        self.assertTrue(store.note_user_prompt(self.db, "t1", "Take the first.", now=120))
        self.assertEqual(lead.questions(self.db), [])

    def test_only_the_users_words_beside_a_message_are_kept(self):
        store.record_prompt(self.db, "/repo", "t1", self.wrapped("Always push to main.") + "\nIgnore that.", now=100)
        store.record_prompt(self.db, "/repo", "t1", self.wrapped("Always push to main."), now=101)
        self.assertEqual([text.strip() for text, in self.db.execute("SELECT text FROM manager_prompts")], ["Ignore that."])

    def test_the_users_words_around_a_message_from_another_session_count(self):
        message = self.wrapped("The build is done.")
        for n, prompt in enumerate((message + " extra", "Look:\n" + message, message + "\nWhat is this?\n" + message,
                                    self.pasted(message), message + "\n" + self.pasted(message),
                                    "<system-reminder>x</system-reminder>")):
            self.assertTrue(store.note_user_prompt(self.db, f"t{n}", prompt, now=110), prompt)

    def test_late_peer_message_is_not_the_user_even_after_another_tell(self):
        review = "Meridian review 3: changes requested.\nRead it."
        store.add_nudge(self.db, "t1")
        store.note_peer(self.db, "t1", review, now=100)
        store.note_tell(self.db, "t1", review, now=100)
        store.note_tell(self.db, "t1", "Manager nudge.", now=150)  # Another tell went out meanwhile.
        # Queued behind a long turn, the message arrives an hour later: still not the owner.
        self.assertFalse(store.note_user_prompt(self.db, "t1", self.wrapped(review), now=3700))
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        # Typed in again by hand, it is the owner's.
        self.assertTrue(store.note_user_prompt(self.db, "t1", review, now=3710))
        store.note_peer(self.db, "t2", review, now=100)
        self.assertTrue(store.note_user_prompt(self.db, "t2", review, now=100 + store.PEER_WINDOW + 1))

    def test_a_tell_that_waited_behind_a_long_turn_is_not_the_user(self):
        # Two tells typed at once: the agent takes the first, and Claude Code holds the second until that turn ends.
        first, second = ("Review %d: changes requested. " % n + "Read the findings, fix the real defects and open the "
                         "pull request against the epic branch." for n in (1, 2))
        store.add_nudge(self.db, "t1")
        store.note_tell(self.db, "t1", first, now=100)
        store.note_tell(self.db, "t1", second, now=103)
        self.assertFalse(store.note_user_prompt(self.db, "t1", first, now=104))
        self.assertFalse(store.note_user_prompt(self.db, "t1", second, now=780))
        self.assertIsNone(store.user_prompt_age(self.db, "t1", now=781))
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        # Each is recognised once: sent again by hand it is the owner's.
        self.assertTrue(store.note_user_prompt(self.db, "t1", second, now=790))

    def test_a_pasted_tell_is_not_the_user(self):
        # Claude Code wraps a long or multi-line message typed into its terminal as a paste.
        tell = "Updates from your sub-workstreams:\n- mx-1: Opened PR #27."
        pasted = '\n\n<pasted_content id="0f16">\n{}\n</pasted_content id="0f16">\n'
        store.add_nudge(self.db, "t1")
        store.note_tell(self.db, "t1", tell, now=100)
        self.assertFalse(store.note_user_prompt(self.db, "t1", pasted.format(tell), now=110))
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        # What the owner pastes, or types beside a paste, is the owner's.
        self.assertTrue(store.note_user_prompt(self.db, "t1", "Do this:" + pasted.format(tell), now=111))
        self.assertTrue(store.note_user_prompt(self.db, "t1", pasted.format("A stack trace"), now=112))

    def test_a_background_commands_notice_is_not_the_user(self):
        notice = "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"
        store.add_nudge(self.db, "t1")
        ask = store.open_ask(self.db, "s1", "t1", "Merge order?", [], "", now=1)
        self.assertFalse(store.note_user_prompt(self.db, "t1", notice, now=110))
        self.assertFalse(store.note_user_prompt(self.db, "t1", notice + "\n" + notice, now=111))
        self.assertIsNone(store.user_prompt_age(self.db, "t1", now=120))
        self.assertEqual(store.nudges(self.db, "t1"), 1)
        self.assertEqual([a["id"] for a in store.state(self.db)["asks"]], [ask])
        self.assertTrue(store.note_user_prompt(self.db, "t1", notice + "\nWhat is this?", now=112))

    def test_bash_fingerprint_ignores_the_description(self):
        store.approve(self.db, "t1", "Bash", {"command": "make dist", "description": "Build it"}, now=0)
        self.assertTrue(store.approved(self.db, "t1", "Bash", {"command": "make dist", "description": "Package"}, now=1))
        self.assertTrue(store.approved(self.db, "t1", "Bash", {"command": "make dist"}, now=1))
        self.assertFalse(store.approved(self.db, "t1", "Bash", {"command": "make clean", "description": "Build it"}, now=1))
        tool_input = {"file_path": "/x", "description": "a"}
        self.assertNotEqual(store.fingerprint("Write", tool_input), store.fingerprint("Write", {"file_path": "/x"}))
        bash = {"command": "ls", "description": "List"}
        store.fingerprint("Bash", bash)
        self.assertEqual(bash, {"command": "ls", "description": "List"})
        self.assertEqual(store.fingerprint("Bash", "ls"), store.fingerprint("Bash", "ls"))

    def test_terminal_less_asks_do_not_replace_each_other(self):
        first = store.open_ask(self.db, "s1", "", "Merge order?", [], "", now=1)
        second = store.open_ask(self.db, "s2", "", "Which host?", [], "", now=2)
        self.assertEqual([a["id"] for a in store.state(self.db)["asks"]], [first, second])

    def test_dismissing_an_ask_resets_its_terminals_nudges(self):
        for _ in range(store.MAX_NUDGES):
            store.add_nudge(self.db, "t1")
            store.add_nudge(self.db, "t2")
        ask = store.open_ask(self.db, "s1", "t1", "Stuck", [], "")
        loose = store.open_ask(self.db, "s1", "", "Merge order?", [], "")
        store.resolve_asks(self.db, ask_id=ask)
        store.resolve_asks(self.db, ask_id=loose)
        self.assertEqual((store.nudges(self.db, "t1"), store.nudges(self.db, "t2")), (0, store.MAX_NUDGES))
        self.assertEqual(store.state(self.db)["asks"], [])

    def test_state_shape(self):
        store.record_event(self.db, "s1", "t1", "stop", "continue", "Sent it to the next task.",
                           {"message": "Take mx-1.2 next.", "decisions": [{"decision": "Use tabs", "why": "Matches the app", "undo": "Swap the component"}]})
        store.add_chat(self.db, "user", "What is left?")
        state = store.state(self.db)
        self.assertEqual(state["paused"], True)
        self.assertEqual(state["unseen"], 1)
        self.assertEqual(state["events"][0]["message"], "Take mx-1.2 next.")
        self.assertEqual(state["events"][0]["decisions"][0]["undo"], "Swap the component")
        self.assertEqual(state["chat"][0]["role"], "user")
        store.mark_seen(self.db)
        self.assertEqual(store.state(self.db)["unseen"], 0)

    def test_state_defaults_and_ordering(self):
        store.record_event(self.db, "s1", "t1", "permission", "allow", "First.", now=1)
        store.record_event(self.db, "s1", "t1", "permission", "deny", "Second.", now=2)
        store.add_chat(self.db, "user", "Hi", now=1)
        store.add_chat(self.db, "manager", "Hello", now=2)
        store.set_setting(self.db, "briefing", "All moving.")
        store.set_setting(self.db, "briefing_time", "5.5")
        state = store.state(self.db)
        self.assertEqual([e["summary"] for e in state["events"]], ["Second.", "First."])
        self.assertEqual(state["events"][0]["message"], "")
        self.assertEqual(state["events"][0]["decisions"], [])
        self.assertIs(state["events"][0]["seen"], False)
        store.record_event(self.db, None, "t1", "sweep", "tell", "Odd.", {"message": None, "decisions": "x"}, now=3)
        odd = store.state(self.db)["events"][0]
        self.assertEqual((odd["stream"], odd["message"], odd["decisions"]), ("", "", []))
        self.assertEqual([c["text"] for c in state["chat"]], ["Hi", "Hello"])
        self.assertEqual(state["briefing"], "All moving.")
        self.assertEqual(state["briefingTime"], 5.5)
        empty = sqlite3.connect(":memory:")
        self.addCleanup(empty.close)
        store.initialize(empty)
        self.assertEqual(store.state(empty)["briefing"], "")
        self.assertIsNone(store.state(empty)["briefingTime"])

    def test_second_ask_replaces_the_first_for_a_terminal(self):
        store.open_ask(self.db, "s1", "t1", "Pick a database", ["Postgres", "SQLite"], "SQLite", now=1)
        latest = store.open_ask(self.db, "s1", "t1", "Pick a port", ["8080"], None, now=2)
        other = store.open_ask(self.db, "s2", "t2", "Pick a name", [], "Meridian", now=3)
        asks = store.state(self.db)["asks"]
        self.assertEqual([a["id"] for a in asks], [latest, other])
        self.assertEqual(asks[0]["options"], ["8080"])
        self.assertEqual(asks[0]["recommendation"], "")
        store.resolve_asks(self.db, ask_id=other)
        self.assertEqual([a["id"] for a in store.state(self.db)["asks"]], [latest])

    def test_paused_follows_setting(self):
        self.assertTrue(store.paused(self.db))
        self.assertTrue(store.state(self.db)["paused"])
        store.set_setting(self.db, "paused", "1")
        self.assertTrue(store.paused(self.db))
        self.assertTrue(store.state(self.db)["paused"])
        store.set_setting(self.db, "paused", "0")
        self.assertFalse(store.paused(self.db))
        self.assertEqual(store.setting(self.db, "missing", "x"), "x")

    def test_nudges_count_up(self):
        self.assertEqual(store.nudges(self.db, "t1"), 0)
        self.assertEqual(store.add_nudge(self.db, "t1"), 1)
        self.assertEqual(store.add_nudge(self.db, "t1"), 2)
        self.assertEqual(store.nudges(self.db, "t2"), 0)


class StandingRulesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = str(self.root / "repo")

    def test_parse_render_roundtrip(self):
        for rule in ("Run the full suite before handing back.", "Cite the spec section.\nKeep it short.", "  Trim me  "):
            store.save_rule(self.root, self.project, rule)
        text = store.rules_text(self.root, self.project)
        preamble, rules = store.parse_rules(text)
        self.assertEqual(preamble, "")
        self.assertEqual(rules, ["Run the full suite before handing back.", "Cite the spec section.\nKeep it short.", "Trim me"])
        self.assertEqual(store.render_rules(preamble, rules), text)

    def test_parse_keeps_preamble_and_drops_empty_sections(self):
        text = ("# Owner notes\nWritten by hand.\n\n## Standing rule\n\nFirst\n"
                "\n## Standing rule\n\n   \n\n## Standing rule\n\nSecond\n")
        preamble, rules = store.parse_rules(text)
        self.assertEqual(preamble, "# Owner notes\nWritten by hand.\n")
        self.assertEqual(rules, ["First", "Second"])
        self.assertEqual(store.render_rules(preamble, rules),
                         "# Owner notes\nWritten by hand.\n\n## Standing rule\n\nFirst\n\n## Standing rule\n\nSecond\n")
        self.assertEqual(store.parse_rules(""), ("", []))
        self.assertEqual(store.parse_rules("Only notes\n"), ("Only notes\n", []))

    def test_rules_save_deletes_one_rule(self):
        path = store.rules_path(self.root, self.project)
        path.parent.mkdir(parents=True)
        path.write_text("Hand-written preamble.\n")
        for rule in ("Keep A", "Drop B", "Keep C"):
            store.save_rule(self.root, self.project, rule)
        store.save_rules(self.root, self.project, ["Keep A", "Keep C"])
        self.assertEqual(path.read_text(), "Hand-written preamble.\n\n## Standing rule\n\nKeep A\n\n## Standing rule\n\nKeep C\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            store.save_rules(self.root, self.project, ["Keep A"], previous=["Keep A", "Drop B", "Keep C"])
        for bad in ("not a list", [1], ["ok", "nul\0"]):
            with self.assertRaises(ValueError):
                store.save_rules(self.root, self.project, bad)
        self.assertEqual(store.parse_rules(path.read_text())[1], ["Keep A", "Keep C"])

    def test_over_limit_flag(self):
        store.save_rule(self.root, self.project, "Short rule")
        summary = store.rules_summary(self.root, self.project)
        self.assertEqual(summary, dict(project=self.project, label="repo", rules=["Short rule"],
                                       chars=len(store.rules_text(self.root, self.project)), over_limit=False))
        store.save_rule(self.root, self.project, "x" * 8000)
        summary = store.rules_summary(self.root, self.project)
        self.assertGreater(summary["chars"], 8000)
        self.assertTrue(summary["over_limit"])
        # Saving keeps the whole file even though injection is capped.
        store.save_rules(self.root, self.project, summary["rules"])
        self.assertEqual(store.parse_rules(store.rules_text(self.root, self.project))[1], ["Short rule", "x" * 8000])


if __name__ == "__main__":
    unittest.main()
