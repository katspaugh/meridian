"""Lead's ledger: what it owns, questions asked once, and follow-ups. Never starts an agent, a model, git or gh."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

# streams reads MERIDIAN_HOME when imported; test_manager_actions points it at an empty folder first.
from test_manager_actions import Fixture, streams
import beads
import lead
import manager
import manager_store as store
import test_manager

NOW = 1_000_000.0
NEXT = "Look over where this stands."


class LeadLedgerTests(Fixture):
    def sync(self, rows=None, now=NOW):
        with self.db() as db:
            lead.sync(db, self.rows if rows is None else rows, now=now)

    def rows_of(self, state=None):
        with self.db() as db:
            return {c["stream"]: c for c in lead.commitments(db, state)}

    def update(self, fields, stream="w1", now=NOW):
        with self.db() as db:
            return lead.update(db, stream, fields, now=now)

    def hold(self, holder, stream="w1", now=NOW):
        with self.db() as db:
            lead.set_holder(db, stream, holder, now=now)

    def due(self, now=NOW):
        with self.db() as db:
            return lead.due(db, now=now)

    def test_sync_creates_one_row_per_active_workstream(self):
        with self.db() as db:
            db.execute("INSERT INTO review_streams VALUES ('r1')")
        build = dict(self.rows[0], kind="build", repository="/tmp/shop",
                     links=[dict(kind="pr", label="o/r#12", url="https://github.com/o/r/pull/12")])
        self.sync([build, dict(self.stream("q1"), kind="question"), dict(self.stream("s1"), parentStream="w1"),
                   self.stream("r1", title="Review PR 2771"), self.stream("d1", state="Done")])
        rows = self.rows_of()
        self.assertEqual(set(rows), {"w1", "r1"})
        self.assertEqual(rows["w1"], dict(
            stream="w1", project=store.project_key(build), subject="https://github.com/o/r/pull/12",
            outcome="Checkout flow", waitingOn="agent", waitingFor="", nextStep=NEXT, checkAt=NOW, holder="lead",
            hold="", state="open", result="", updated=NOW))
        self.assertEqual(rows["r1"]["outcome"], "Your review is submitted.")

    def test_the_linear_issue_is_the_subject_before_the_pull_request(self):
        pull = dict(kind="pr", label="o/r#12", url="https://github.com/o/r/pull/12")
        self.sync([dict(self.rows[0], links=[pull])])
        issue = dict(kind="linear", label="ENG-7", url="https://linear.app/team/issue/ENG-7")
        self.sync([dict(self.rows[0], links=[pull, issue])], now=NOW + 1)
        self.assertEqual(self.rows_of()["w1"]["subject"], issue["url"])
        primary = dict(url="https://linear.app/team/issue/ENG-9")
        self.sync([dict(self.rows[0], links=[pull, issue], primary=primary)], now=NOW + 2)
        self.assertEqual(self.rows_of()["w1"]["subject"], primary["url"])

    def test_sync_writes_nothing_when_nothing_changed(self):
        rows = self.rows + [self.stream("w2"), self.stream("w3")]
        self.sync(rows)
        rows[1]["state"] = "Done"
        self.sync(rows)
        with self.db() as db:
            lead.set_holder(db, "w3", "dropped", now=NOW)
        with self.db() as db:
            before = db.total_changes
            lead.sync(db, rows, now=NOW + 60)
            self.assertEqual(db.total_changes, before)
            self.assertFalse(db.in_transaction)

    def test_completed_closes_and_reopened_opens_again(self):
        self.sync()
        self.assertIsNone(self.update(dict(outcome="Payments work.", waiting_on="owner", waiting_for="a key")))
        self.rows[0]["state"] = "Done"
        self.sync(now=NOW + 5)
        row = self.rows_of("done")["w1"]
        self.assertEqual((row["state"], row["result"], row["updated"]), ("done", "Workstream completed.", NOW + 5))
        self.assertEqual((self.rows_of("open"), self.due(NOW + 9999)), ({}, []))
        self.rows[0]["state"] = "Working"
        self.sync(now=NOW + 10)
        row = self.rows_of("open")["w1"]
        self.assertEqual((row["outcome"], row["result"], row["checkAt"]), ("Payments work.", "", NOW + 10))
        # What it waited for belonged to the finished work.
        self.assertEqual((row["waitingOn"], row["waitingFor"], row["nextStep"]), ("agent", "", NEXT))

    def test_dropped_stays_dropped_until_given_back(self):
        self.sync()
        self.hold("dropped")
        for state in ("Working", "Done", "Working"):
            self.rows[0]["state"] = state
            self.sync(now=NOW + 5)
            self.assertEqual(self.rows_of()["w1"]["state"], "dropped")
        self.assertEqual(self.due(NOW + 9999), [])
        self.hold("lead", now=NOW + 20)
        row = self.rows_of()["w1"]
        self.assertEqual((row["state"], row["holder"], row["result"], row["checkAt"]), ("open", "lead", "", NOW + 20))

    def test_owner_holds_a_row_and_it_is_not_due(self):
        self.sync()
        self.assertEqual(self.due(), ["w1"])
        self.hold("owner")
        self.assertEqual((self.rows_of()["w1"]["holder"], self.due()), ("owner", []))
        self.hold("lead", now=NOW + 5)
        self.assertEqual(self.due(NOW + 5), ["w1"])
        for stream, holder in (("ghost", "lead"), ("w1", "boss")):
            with self.assertRaises(ValueError):
                self.hold(holder, stream)

    def test_update_refuses_bad_fields_and_keeps_the_row(self):
        self.sync()
        before = self.rows_of()
        for fields in (dict(waiting_on="boss"), dict(outcome=7), dict(waiting_for=None), dict(next_step=["x"]),
                       dict(hold=True), dict(outcome="  "), dict(check_minutes=-1), dict(check_minutes=True),
                       dict(check_minutes=10081), dict(check_minutes="5"), dict(holder="owner"), "nonsense",
                       dict(outcome="Fine.", waiting_on="boss")):
            reason = self.update(fields)
            self.assertTrue(isinstance(reason, str) and reason, fields)
        self.assertTrue(self.update(dict(outcome="Fine."), stream="ghost"))
        self.assertEqual(self.rows_of(), before)
        self.hold("dropped")
        self.assertTrue(self.update(dict(outcome="Fine.")))
        self.assertEqual(self.rows_of()["w1"]["outcome"], "Checkout flow")

    def test_update_changes_only_the_fields_it_names(self):
        self.sync()
        self.assertIsNone(self.update(dict(outcome="Payments\n work.", hold="Release freeze", check_minutes=10080)))
        row = self.rows_of()["w1"]
        self.assertEqual((row["outcome"], row["hold"], row["waitingOn"], row["nextStep"]),
                         ("Payments work.", "Release freeze", "agent", NEXT))
        self.assertEqual(row["checkAt"], NOW + 7 * 86400)
        self.assertIsNone(self.update(dict(hold="")))
        self.assertEqual((self.rows_of()["w1"]["hold"], self.rows_of()["w1"]["checkAt"]), ("", NOW + 7 * 86400))

    def test_waits_on_people_are_checked_hourly_at_most(self):
        self.sync()
        for waiting, seconds in (("owner", 3600), ("reviewer", 3600), ("other", 3600),
                                 ("agent", 900), ("ci", 900), ("nobody", 900)):
            self.assertIsNone(self.update(dict(waiting_on=waiting, check_minutes=5)))
            self.assertEqual(self.rows_of()["w1"]["checkAt"], NOW + seconds, waiting)
        # Without a time of its own, a row that is already due does not stay due.
        self.assertIsNone(self.update(dict(waiting_on="owner")))
        self.assertEqual(self.rows_of()["w1"]["checkAt"], NOW + 3600)

    def test_first_run_makes_one_sweep_due(self):
        # Nothing a hook misses, so only the ledger can make this sweep due before the hour.
        self.rows = [self.stream(f"w{i}", tasks=[]) for i in range(40)]
        start = time.time()

        def at(seconds):
            with patch.object(manager.time, "time", return_value=start + seconds):
                return manager.state(self.bridge)
        with patch.object(manager.time, "time", return_value=start - 700):
            manager.mark_swept(self.bridge, "")
        state = at(0)
        self.assertEqual((state["sweepDue"], len(state["commitments"])), (True, 40))
        with patch.object(manager.time, "time", return_value=start):
            manager.mark_swept(self.bridge, "")
        self.assertIs(at(1)["sweepDue"], False)
        self.assertIs(at(599)["sweepDue"], False)
        self.assertIs(at(600)["sweepDue"], True)
        with self.db() as db:
            store.set_setting(db, "paused", "1")
        self.assertIs(at(600)["sweepDue"], False)

    def test_state_lists_open_rows_and_those_closed_this_week(self):
        self.rows = [self.stream(id) for id in ("w1", "w2", "w3")]
        manager.state(self.bridge)
        self.rows[1]["state"] = self.rows[2]["state"] = "Done"
        manager.state(self.bridge)
        with self.db() as db:
            db.execute("UPDATE lead_commitments SET updated=? WHERE stream='w3'", (time.time() - 7 * 86400 - 1,))
        self.assertEqual({c["stream"]: c["state"] for c in manager.state(self.bridge)["commitments"]},
                         {"w1": "open", "w2": "done"})

    def test_state_writes_nothing_when_nothing_changed(self):
        manager.state(self.bridge)
        reader = sqlite3.connect(self.bridge.path)
        self.addCleanup(reader.close)
        version = lambda: reader.execute("PRAGMA data_version").fetchone()[0]
        before = version()
        manager.state(self.bridge)
        self.assertEqual(version(), before)
        self.rows[0]["state"] = "Done"
        manager.state(self.bridge)
        self.assertNotEqual(version(), before)

    def test_two_refreshes_at_once_make_one_row(self):
        with self.db() as first, self.db() as second:
            lead.sync(first, self.rows, now=NOW)
            first.commit()
            # The second read its (empty) ledger before the first one committed.
            with patch.object(lead, "_ledger", return_value={}):
                lead.sync(second, self.rows, now=NOW + 5)
        self.assertEqual(self.rows_of()["w1"]["updated"], NOW)


PULL = "https://github.com/o/r/pull/12"
REQUESTED = streams.links.REVIEW_REQUESTED


class LeadQuestionTests(Fixture):
    def setUp(self):
        super().setUp()
        # begin() writes to the real log folder and turns on tracing for the whole process.
        begin = patch.object(manager.workstream_log, "begin")
        begin.start()
        self.addCleanup(begin.stop)
        self.rows[0]["links"] = [dict(kind="pr", label="o/r#12", url=PULL)]
        self.rows[0]["terminals"].append(self.terminal("t2", "codex", "Review"))
        with self.db() as db:
            lead.sync(db, self.rows, now=NOW)
            beads.remember_metadata(db, "w1", dict(folder="/repo"))

    def ask(self, text="Which host?", kind="choose", pull="", terminal="t1", now=NOW, options=()):
        with self.db() as db:
            return lead.ask(db, "w1", terminal, kind, pull, text, list(options), "", now=now)

    def questions(self):
        with self.db() as db:
            return lead.questions(db)

    def statuses(self):
        return [q["status"] for q in self.questions()]

    def asks(self, status=None):
        rows = self.query("SELECT id,summary,time,status FROM manager_asks ORDER BY id")
        return [r for r in rows if status in (None, r[3])]

    def dismiss(self, ask):
        with self.db() as db:
            store.dismiss_ask(db, ask)

    def observe(self, now=NOW, url=PULL, **pull):
        with self.db() as db:
            lead.observe_pulls(db, {url: dict(dict(state="OPEN", head="a1", viewerIsAuthor=False), **pull)}, now=now)

    def waiting(self):
        return [e for e in self.events() if e[3] == "waiting"]

    def sweep(self, *asks):
        self.consult.return_value = dict(summary="Looked.", briefing="All moving.", actions=[], asks=[
            dict(dict(stream="w1", terminal="t1", options=[], recommendation=""), **ask) for ask in asks])
        manager.sweep(self.bridge)

    def stop(self, text="Which host should it use?", key="t1", **ask):
        self.consult.return_value = dict(verdict="ask", summary="Needs a call.", message="",
                                         ask=dict(dict(summary=text, options=[], recommendation=""), **ask))
        return manager.review(self.bridge, key, "s", dict(hook_event_name="Stop", session_id="s"))

    def test_rewording_an_open_question_changes_nothing(self):
        first = self.ask("Which host?", options=["A", "B"])
        self.assertEqual(self.ask("Where should it run?", now=NOW + 60, options=["C"]), first)
        self.assertEqual(self.ask("Pick a host.", terminal="", now=NOW + 90), first)
        self.assertEqual(self.asks(), [(first, "Which host?", NOW, "open")])
        self.assertEqual(self.questions(), [dict(id=first, stream="w1", kind="choose", pull="", text="Which host?",
                                                 asked=NOW, status="open")])
        self.assertEqual(self.events(), [])

    def test_forty_three_sweeps_ask_once(self):
        for i in range(43):
            self.sweep(dict(summary=f"Please approve the pull request, wording {i}.", kind="approve", pull=PULL))
        self.assertEqual([a[1] for a in self.asks()], ["Please approve the pull request, wording 0."])
        self.assertEqual([(q["kind"], q["pull"]) for q in self.questions()], [("approve", PULL)])
        self.assertEqual(self.waiting(), [])

    def test_questions_of_other_kinds_and_pull_requests_stand_side_by_side(self):
        asked = [self.ask(kind="choose"), self.ask(kind="approve", pull=PULL), self.ask(kind="approve"),
                 self.ask(kind="nonsense")]
        self.assertEqual(len(set(asked)), 4)
        self.assertEqual(self.ask("Reworded.", kind="other"), asked[3])
        self.assertEqual(len(self.asks("open")), 4)

    def test_a_pull_request_that_is_not_linked_is_left_out(self):
        self.sweep(dict(summary="Approve it?", kind="approve", pull="https://github.com/o/r/pull/99"),
                   dict(summary="Which host?", kind=["choose"], pull=7))
        self.assertEqual([(q["kind"], q["pull"]) for q in self.questions()], [("approve", ""), ("other", "")])

    def test_put_off_question_survives_a_push_and_a_ledger_edit(self):
        first = self.ask(kind="approve", pull=PULL)
        self.observe(attention=[REQUESTED])
        self.dismiss(first)
        self.assertEqual((self.asks("open"), self.statuses()), ([], ["put_off"]))
        self.observe(head="b2", attention=[REQUESTED])
        with self.db() as db:
            self.assertIsNone(lead.update(db, "w1", dict(next_step="Ask again."), now=NOW + 60))
        self.assertIsNone(self.ask("Approve it now?", kind="approve", pull=PULL, now=NOW + 60))
        self.assertEqual((self.asks("open"), self.statuses(), self.waiting()), ([], ["put_off"], []))

    def test_new_review_request_brings_an_approval_back(self):
        first = self.ask(kind="approve", pull=PULL)
        other = self.ask(kind="choose", pull=PULL)
        with self.db() as db:
            db.execute("INSERT INTO manager_ask_reads VALUES (?)", (first,))
        self.dismiss(first)
        self.dismiss(other)
        self.observe()
        self.assertEqual(self.asks("open"), [])
        with self.db() as db:
            store.set_setting(db, "paused", "1")
        self.observe(attention=[REQUESTED])
        self.assertEqual(self.asks("open"), [])  # A paused Lead shows nothing, and does not miss the request.
        with self.db() as db:
            store.set_setting(db, "paused", "0")
        self.observe(attention=[REQUESTED])
        self.assertEqual([a[0] for a in self.asks("open")], [first])
        self.assertEqual({q["id"]: q["status"] for q in self.questions()}, {first: "open", other: "put_off"})
        self.assertEqual(self.query("SELECT id FROM manager_ask_reads"), [])  # Unread again.

    def test_a_request_that_was_there_all_along_is_not_new(self):
        first = self.ask(kind="approve", pull=PULL)
        self.dismiss(first)
        self.observe(attention=[REQUESTED])  # The first look at it.
        self.observe(attention=[REQUESTED])
        self.assertEqual(self.statuses(), ["put_off"])

    def test_an_unknown_viewer_says_nothing_about_requests(self):
        # pull_details leaves the request out when `gh api user` fails for a moment.
        shown = self.ask(kind="approve", pull=PULL)
        self.observe(attention=[REQUESTED])
        with self.db() as db:
            lead.observe_pulls(db, {PULL: dict(state="OPEN")}, now=NOW)
        self.assertEqual(self.statuses(), ["open"])
        self.dismiss(shown)
        with self.db() as db:
            lead.observe_pulls(db, {PULL: dict(state="OPEN")}, now=NOW)
        self.observe(attention=[REQUESTED])
        self.assertEqual(self.statuses(), ["put_off"])

    def test_question_closes_when_the_pull_request_is_merged(self):
        for state in ("MERGED", "CLOSED"):
            shown, hidden = self.ask(kind="approve", pull=PULL), self.ask(kind="choose", pull=PULL)
            elsewhere = self.ask(kind="choose")
            self.dismiss(hidden)
            self.observe(state=state)
            self.assertEqual([q["id"] for q in self.questions()], [elsewhere], state)
            self.assertEqual([a[0] for a in self.asks("open")], [elsewhere], state)
            self.assertNotEqual(self.ask(kind="approve", pull=PULL), shown)
            self.observe(state=state)

    def test_question_closes_when_my_review_is_no_longer_requested(self):
        self.ask(kind="approve", pull=PULL)
        choice = self.ask(kind="choose", pull=PULL)
        self.observe()  # Never seen as requested: nothing says it was answered.
        self.assertEqual(self.statuses(), ["open", "open"])
        self.observe(attention=[REQUESTED])
        self.observe()
        self.assertEqual([a[0] for a in self.asks("open")], [choice])
        self.assertEqual([q["id"] for q in self.questions()], [choice])

    def test_observing_changes_nothing_without_news(self):
        self.ask(kind="approve", pull=PULL)
        self.observe(attention=[REQUESTED])
        with self.db() as db:
            before = db.total_changes
            # A lookup that failed is not in the answer, or carries no state.
            for found in ({}, {PULL: None}, {PULL: {}}, {PULL: dict(state="OPEN", attention=[REQUESTED], head="c3")}):
                lead.observe_pulls(db, found, now=NOW + 60)
            self.assertEqual(db.total_changes, before)
        self.assertEqual(self.statuses(), ["open"])

    def test_owner_prompt_closes_and_allows_one_more(self):
        for terminal in ("t1", "t2"):
            first = self.ask(terminal="t1")
            with self.db() as db:
                self.assertTrue(store.note_user_prompt(db, terminal, "Use the EU host.", now=time.time()))
            self.assertEqual((self.asks("open"), self.questions()), ([], []))
            second = self.ask("Which region exactly?")
            self.assertNotEqual(second, first)
            self.assertEqual(self.ask("Which region?"), second)
            with self.db() as db:
                lead.answered(db, "w1")

    def test_a_prompt_read_late_does_not_answer_a_newer_question(self):
        self.ask(terminal="t2", now=NOW + 60)
        with self.db() as db:
            store.record_user_prompt_time(db, "t2", "Carry on with the tests.", now=NOW + 5)
        self.assertEqual(self.statuses(), ["open"])
        with self.db() as db:
            store.record_user_prompt_time(db, "t2", "Use the EU host.", now=NOW + 90)
        self.assertEqual(self.statuses(), [])

    def test_a_workstream_the_owner_took_asks_nothing(self):
        with self.db() as db:
            lead.set_holder(db, "w1", "owner", now=NOW)
        self.assertIsNone(self.ask())
        self.sweep(dict(summary="Which host?", kind="choose"))
        self.assertEqual(self.asks(), [])

    def test_codex_owner_prompt_closes_too(self):
        # Codex reports prompts through its rollout, not through a hook.
        self.ask(terminal="t2")
        with self.db() as db:
            store.record_user_prompt_time(db, "t2", "Use the EU host.", now=NOW + 5)
        self.assertEqual((self.asks("open"), self.questions()), ([], []))

    def test_what_meridian_types_answers_nothing(self):
        self.ask()
        with self.db() as db:
            store.note_tell(db, "t1", "Carry on.", now=NOW)
            self.assertFalse(store.note_user_prompt(db, "t1", "Carry on.", now=NOW + 5))
        self.assertEqual(self.statuses(), ["open"])

    def test_background_task_notice_leaves_the_question_open(self):
        first = self.ask()
        notice = "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n</task-notification>"

        def submit(prompt):
            manager.review(self.bridge, "t1", "s", dict(hook_event_name="UserPromptSubmit", prompt=prompt))
        submit(notice)
        self.assertEqual(([a[0] for a in self.asks("open")], self.statuses()), ([first], ["open"]))
        self.assertEqual(self.query("SELECT text FROM manager_prompts"), [])
        submit(notice + "\nUse the EU host.")
        self.assertEqual((self.asks("open"), self.questions()), ([], []))
        self.assertEqual(self.query("SELECT text FROM manager_prompts"), [("Use the EU host.",)])

    def test_a_tell_that_arrives_as_a_paste_leaves_the_question_open(self):
        first, tell = self.ask(), "Take mx-1.2 next.\n\nThen stop."
        with self.db() as db:
            store.note_tell(db, "t1", tell)

        def submit(text):
            prompt = f'\n\n<pasted_content id="41f7">\n{text}\n</pasted_content id="41f7">\n'
            manager.review(self.bridge, "t1", "s", dict(hook_event_name="UserPromptSubmit", prompt=prompt))
        submit(tell)
        self.assertEqual(([a[0] for a in self.asks("open")], self.statuses()), ([first], ["open"]))
        self.assertEqual(self.query("SELECT text FROM manager_prompts"), [])
        submit("A log the owner copied.")
        self.assertEqual((self.asks("open"), self.questions()), ([], []))
        self.assertEqual(len(self.query("SELECT text FROM manager_prompts")), 1)

    def test_owner_prompt_ends_a_put_off_question_unless_it_waits_for_its_pull_request(self):
        about_pull, other = self.ask(kind="approve", pull=PULL), self.ask()
        self.dismiss(about_pull)
        self.dismiss(other)
        self.assertIsNone(self.ask("Which host, then?"))
        with self.db() as db:
            store.note_user_prompt(db, "t1", "Now fix the tests.", now=NOW + 5)
        self.assertEqual([(q["id"], q["status"]) for q in self.questions()], [(about_pull, "put_off")])
        # Nothing but the owner could ever end the other one, and one Dismiss must not silence its kind for good.
        self.assertIsNotNone(self.ask("Which host, then?", now=NOW + 10))
        self.assertIsNone(self.ask("Approve it now?", kind="approve", pull=PULL, now=NOW + 10))

    def test_agent_tool_use_keeps_lead_questions_and_closes_dialog_questions(self):
        with self.db() as db:
            dialog = store.open_ask(db, "w1", "t1", "Allow the command?", [], "")
        mine = self.ask(terminal="t2")
        with self.db() as db:
            db.execute("UPDATE manager_asks SET terminal='t1' WHERE id=?", (mine,))
        manager.review(self.bridge, "t1", "s", dict(hook_event_name="PostToolUse", tool_name="Read", tool_input={}))
        self.assertEqual([a[0] for a in self.asks("open")], [mine])
        self.assertNotEqual(dialog, mine)
        # A dialog that opens later leaves it alone as well.
        with self.db() as db:
            store.open_ask(db, "w1", "t1", "Allow this one?", [], "")
        self.assertIn(mine, [a[0] for a in self.asks("open")])

    def test_second_question_of_a_kind_waits_and_is_logged(self):
        first = self.ask("Which host?", terminal="t1")
        self.assertIsNone(self.ask("Which database?", terminal="t2"))
        self.assertEqual([(e[0], e[1], e[4]) for e in self.waiting()], [("w1", "t2", "Which database?")])
        for _ in range(2):
            self.sweep(dict(summary="Which database, again?", terminal="t2", kind="choose"))
        self.assertEqual((len(self.waiting()), [a[0] for a in self.asks()]), (1, [first]))
        with self.db() as db:
            lead.answered(db, "w1")
        self.assertIsNotNone(self.ask("Which database?", terminal="t2"))

    def test_two_questions_of_a_kind_in_one_sweep(self):
        for _ in range(3):
            self.sweep(dict(summary="Which host?", terminal=""), dict(summary="Which database?", terminal=""))
        self.assertEqual([a[1] for a in self.asks()], ["Which host?"])
        self.assertEqual([e[4] for e in self.waiting()], ["Which database?"])

    def test_stop_review_passes_the_kind_and_pull_request_to_its_question(self):
        with patch.object(manager.lead, "ask", wraps=lead.ask) as ask:
            self.assertEqual(self.stop("Approve PR 12?", kind="approve", pull=PULL).state, "Needs you")
        self.assertEqual(ask.call_args.args[1:5], ("w1", "t1", "approve", PULL))
        self.assertEqual([(q["kind"], q["pull"]) for q in self.questions()], [("approve", PULL)])

    def test_stop_review_with_a_put_off_question_does_not_show_needs_you(self):
        outcome = self.stop()
        self.assertEqual((outcome.state, outcome.detail), ("Needs you", "Which host should it use?"))
        # Asked again in other words, it is still the question on the card.
        again = self.stop("Pick a host.", options=["A"])
        self.assertEqual(again, outcome)
        self.dismiss(self.asks()[0][0])
        logged = len(self.events())
        outcome = self.stop("Where should it run?")
        self.assertNotEqual(outcome.state, "Needs you")
        self.assertIsNone(outcome.output)
        self.assertEqual((len(self.asks()), len(self.events())), (1, logged))

    def test_a_question_that_is_already_open_is_logged_once(self):
        for text in ("Which host?", "Where should it run?"):
            self.stop(text)
        self.assertEqual([e[3] for e in self.events()], ["ask"])

    def test_a_put_off_question_does_not_cost_the_reply_its_messages(self):
        self.stop()
        self.dismiss(self.asks()[0][0])
        self.consult.return_value = dict(verdict="ask", summary="Needs a call.", message="", ask=dict(
            summary="Which host?", options=[], recommendation=""), messages=[
                dict(stream="w1", terminal="t1", kind="status", text="Payments are wired.", buttons=[], newSubject=False)])
        manager.review(self.bridge, "t1", "s", dict(hook_event_name="Stop", session_id="s"))
        with self.db() as db:
            self.assertEqual([m["text"] for m in store.messages(db)], ["Payments are wired."])

    def test_two_connections_asking_at_once_leave_one_question(self):
        started, results = threading.Barrier(2), []

        def ask(text):
            db = sqlite3.connect(self.bridge.path, timeout=10)
            try:
                started.wait(10)
                with db:
                    results.append(lead.ask(db, "w1", "t1", "choose", "", text, [], "", now=NOW))
            finally:
                db.close()
        for _ in range(10):
            threads = [threading.Thread(target=ask, args=(text,)) for text in ("Which host?", "Where should it run?")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
            self.assertEqual((len(results), len(set(results))), (2, 1))
            self.assertEqual((len(self.asks()), len(self.questions())), (1, 1))
            with self.db() as db:
                db.execute("DELETE FROM manager_asks")
                db.execute("DELETE FROM lead_questions")
            results.clear()

    def test_closing_a_card_by_its_id_frees_the_kind(self):
        # As a reply on Linear does.
        first = self.ask()
        with self.db() as db:
            store.resolve_asks(db, ask_id=first)
        self.assertEqual(self.questions(), [])
        self.assertNotIn(self.ask(), (None, first))

    def test_a_dropped_or_completed_workstream_asks_nothing(self):
        self.ask()
        with self.db() as db:
            lead.set_holder(db, "w1", "dropped", now=NOW)
        self.assertEqual((self.asks("open"), self.questions()), ([], []))
        self.sweep(dict(summary="Which host?"))
        self.assertEqual((self.stop().state, self.asks("open"), self.questions()), (None, [], []))
        with self.db() as db:
            lead.set_holder(db, "w1", "lead", now=NOW)
        self.ask()
        with self.db() as db:
            lead.sync(db, [dict(self.rows[0], state="Done")], now=NOW)
        self.assertEqual((self.asks("open"), self.questions()), ([], []))

    def test_a_put_off_approval_ends_with_its_workstream(self):
        for end in (lambda db: lead.set_holder(db, "w1", "dropped", now=NOW),
                    lambda db: lead.sync(db, [dict(self.rows[0], state="Done")], now=NOW)):
            with self.db() as db:
                lead.sync(db, self.rows, now=NOW)
            self.dismiss(self.ask("Approve it?", kind="approve", pull=PULL))
            self.observe()
            with self.db() as db:
                end(db)
            self.observe(attention=[REQUESTED])
            self.assertEqual((self.asks("open"), self.questions()), ([], []))
            with self.db() as db:
                lead.set_holder(db, "w1", "lead", now=NOW)

    def test_the_refresh_that_completes_a_workstream_leaves_its_question_out(self):
        manager.state(self.bridge)
        self.ask()
        self.assertEqual(len(manager.state(self.bridge)["asks"]), 1)
        self.rows[0]["state"] = "Done"
        result = manager.state(self.bridge)
        self.assertEqual((result["asks"], [c["state"] for c in result["commitments"]]), ([], ["done"]))

    def test_a_question_is_about_a_pull_request_only(self):
        issue = "https://linear.app/team/issue/ENG-7"
        self.rows[0]["links"].append(dict(kind="linear", label="ENG-7", url=issue))
        self.sweep(dict(summary="Approve it?", kind="approve", pull=PULL), dict(summary="Which host?", pull=issue),
                   dict(summary="Who pays?", kind="access", pull=PULL + "3"))
        self.assertEqual({(q["kind"], q["pull"]) for q in self.questions()},
                         {("approve", PULL), ("other", ""), ("access", "")})

    def test_the_review_request_is_the_one_pull_details_reports(self):
        pull = json.dumps(dict(url=PULL, state="OPEN", reviewRequests=[dict(login="sam")], author=dict(login="alex")))
        with patch.object(streams.links, "command_output", side_effect=lambda args, *a, **k: "sam" if args[1] == "api" else pull):
            self.assertIn(REQUESTED, streams.links.pull_details([PULL])[PULL]["attention"])

    def test_everything_goes_on_while_the_tables_wait_for_an_upgrade(self):
        # activity_schema leaves the previous release's database as it is when it cannot be backed up or locked.
        with self.db() as db:
            for table in ("lead_actions", "lead_commitments", "lead_questions"):
                db.execute("DROP TABLE " + table)
        self.assertEqual(self.stop("Which host?").state, "Needs you")
        result = manager.state(self.bridge)
        self.assertEqual(([a["summary"] for a in result["asks"]], result["commitments"]), (["Which host?"], []))
        self.dismiss(result["asks"][0]["id"])
        self.assertEqual(self.asks("open"), [])
        for event in (dict(hook_event_name="PostToolUse", tool_name="Read", tool_input={}),
                      dict(hook_event_name="UserPromptSubmit", prompt="Use the EU host.")):
            self.ask()
            manager.review(self.bridge, "t1", "s", event)
            self.assertEqual(self.asks("open"), [])
        self.sweep(dict(summary="Which host?"))
        self.assertEqual(len(self.asks("open")), 1)
        self.observe(state="MERGED")
        with self.db() as db:
            self.assertEqual(lead.update(db, "w1", dict(hold="Wait.")), "Lead has no commitment for this workstream.")
        with self.db() as db, self.assertRaisesRegex(ValueError, "no commitment"):
            lead.set_holder(db, "w1", "owner")

    def test_questions_close_with_a_workstream_that_has_no_row(self):
        rows = [dict(self.stream("s1"), parentStream="w1"), dict(self.stream("q1"), kind="question")]
        with self.db() as db:
            for row in rows:
                lead.ask(db, row["id"], "", "other", "", "Which host?", [], "", now=NOW)
            lead.sync(db, rows, now=NOW)
            self.assertEqual(len(lead.questions(db)), 2)
            done = [dict(row, state="Done") for row in rows]
            lead.sync(db, done, now=NOW)
            self.assertEqual((lead.questions(db), set(lead.commitments(db)[0].values()) & {"s1", "q1"}), ([], set()))
            before = db.total_changes
            lead.sync(db, done, now=NOW)
            self.assertEqual(db.total_changes, before)


class LeadSweepTests(Fixture):
    """The model reads the ledger and updates it, and each of its messages is followed up."""

    def setUp(self):
        super().setUp()
        begin = patch.object(manager.workstream_log, "begin")
        begin.start()
        self.addCleanup(begin.stop)
        self.start = time.time()
        self.rows[0]["links"] = [dict(kind="pr", label="o/r#12", url=PULL)]
        self.rows.append(self.stream("w2", title="Docs", terminals=[self.terminal("t3", "claude", "Review", "w2")]))
        self.manager_state()

    @contextlib.contextmanager
    def at(self, seconds):
        with patch.object(manager.time, "time", return_value=self.start + seconds):
            yield

    def manager_state(self, seconds=0):
        with self.at(seconds):
            return manager.state(self.bridge)

    def sweep(self, seconds=0, actions=(), **fields):
        self.consult.return_value = dict(dict(summary="Looked.", briefing="All moving.", actions=list(actions)), **fields)
        with self.at(seconds):
            manager.sweep(self.bridge)
        return self.consult.call_args.args[2]

    def tell(self, message="Run the tests.", terminal="t1", **fields):
        return dict(dict(terminal=terminal, action="tell", message=message), **fields)

    def rows_of(self):
        with self.db() as db:
            return {c["stream"]: c for c in lead.commitments(db)}

    def actions(self):
        return self.query("SELECT target,kind,text,expect,check_at,found FROM lead_actions ORDER BY id")

    def stop(self, **reply):
        self.consult.return_value = dict(dict(verdict="stop", summary="Done for now.", message=""), **reply)
        with self.at(0):
            manager.review(self.bridge, "t1", "s", dict(hook_event_name="Stop", session_id="s"))
        return self.consult.call_args.args[2]

    def test_sweep_sees_its_last_briefing_questions_and_actions(self):
        self.sweep(actions=[self.tell(expect="The tests pass.")], briefing="Payments are wired; docs wait for review.")
        with self.db() as db:
            lead.ask(db, "w1", "t1", "approve", PULL, "Approve PR 12 on GitHub?", [], "", now=self.start - 2 * 86400)
        prompt = self.sweep(901)
        blocks = re.findall(r"<untrusted>\n(.*?)\n</untrusted>", prompt, re.S)
        for text in ("Payments are wired; docs wait for review.", "Approve PR 12 on GitHub?",
                     "· first asked 2 days ago", "tell t1: Run the tests.", "Expected: The tests pass.",
                     "Outcome: Checkout flow", "Next look: "):
            self.assertTrue(any(text in block for block in blocks), text)
        self.assertIn("at most 120 words", prompt)
        self.assertIn("what changed since your last briefing", prompt)
        # Home Chat in the app reads the same ledger.
        self.consult.return_value = dict(reply="All moving.", actions=[])
        manager.chat(self.bridge, "Where are we?")
        self.assertIn("Approve PR 12 on GitHub?", self.consult.call_args.args[2])

    def test_a_card_from_before_the_ledger_is_shown_as_asked(self):
        with self.db() as db:
            store.open_ask(db, "w1", "", "Approve PR 12?", [], "", now=self.start - 3 * 86400)
            store.open_ask(db, "w1", "", "Pick a checkout.", [], "", now=self.start, bot="scout")
        prompt = self.sweep(1)
        self.assertRegex(prompt, r"- Question \d+ · w1 · first asked 3 days ago\n  Approve PR 12\?")
        self.assertNotIn("Pick a checkout.", prompt)

    def test_a_dropped_row_is_listed_while_its_workstream_is_active(self):
        with self.db() as db:
            lead.set_holder(db, "w1", "dropped", now=self.start)
        month = 30 * 86400
        self.assertIn(("w1", "dropped"), [(c["stream"], c["state"]) for c in self.manager_state(month)["commitments"]])
        self.rows[0]["state"] = "Done"
        self.assertNotIn("w1", [c["stream"] for c in self.manager_state(month)["commitments"]])

    def test_what_changed_during_the_consult_is_not_put_down_to_the_message(self):
        self.rows[0]["tasks"] = [dict(id="w1.1", title="Wire it", status="open")]

        def consult(*args, **kwargs):
            self.rows[0] = dict(self.rows[0], tasks=[dict(id="w1.1", title="Wire it", status="closed")])
            return dict(summary="Looked.", briefing="All moving.", actions=[self.tell()])
        self.consult.side_effect = consult
        with self.at(0):
            manager.sweep(self.bridge)
        self.consult.side_effect = None
        self.assertIn("Result: nothing moved", self.sweep(901))

    def test_sweep_updates_rows_and_ignores_unknown_streams(self):
        self.rows.append(self.stream("w3", state="Done"))
        self.sweep(commitments=[
            dict(stream="w1", outcome="Checkout is live.", waiting_on="reviewer", waiting_for="Sam's review of PR 12",
                 next_step="Ask Sam again.", check_minutes=240, hold=""),
            dict(stream="w2", outcome="", waiting_on="", next_step="Merge when green."),
            dict(stream="ghost", outcome="Anything."), dict(stream="w3", outcome="Reopened."), "nonsense",
            dict(outcome="No stream.")])
        rows = self.rows_of()
        self.assertEqual({k: rows["w1"][k] for k in ("outcome", "waitingOn", "waitingFor", "nextStep", "checkAt")},
                         dict(outcome="Checkout is live.", waitingOn="reviewer", waitingFor="Sam's review of PR 12",
                              nextStep="Ask Sam again.", checkAt=self.start + 240 * 60))
        # Empty text means unchanged, and the row's check comes no sooner than the floor.
        self.assertEqual((rows["w2"]["outcome"], rows["w2"]["nextStep"], rows["w2"]["checkAt"]),
                         ("Docs", "Merge when green.", self.start + 900))
        self.assertEqual(set(rows), {"w1", "w2"})

    def test_a_reply_that_is_not_valid_changes_nothing_but_the_hour(self):
        update = [dict(stream="w1", outcome="Changed.", check_minutes=30)]
        for reply in (None, dict(summary="", briefing=" ", actions=[], commitments=update)):
            with self.subTest(reply=reply is not None):
                with self.db() as db:
                    db.execute("UPDATE lead_commitments SET check_at=?", (self.start,))
                before = self.rows_of()
                self.consult.return_value = reply
                with self.at(0):
                    manager.sweep(self.bridge)
                after = self.rows_of()
                for stream in ("w1", "w2"):
                    self.assertEqual(after[stream]["checkAt"], self.start + 3600)
                    self.assertEqual(dict(after[stream], checkAt=0, updated=0), dict(before[stream], checkAt=0, updated=0))

    def test_stop_review_updates_only_its_own_row(self):
        prompt = self.stop(commitment=dict(stream="w2", outcome="Taken over."))
        self.assertIn("Use `commitment`", prompt)
        ledger, = re.findall(r"# Your ledger for this workstream\n<untrusted>\n(.*?)\n</untrusted>", prompt, re.S)
        self.assertIn("- w1 · " + PULL, ledger)
        self.assertNotIn("w2", ledger)
        self.assertEqual((self.rows_of()["w2"]["outcome"], self.rows_of()["w1"]["outcome"]), ("Docs", "Checkout flow"))
        self.stop(commitment=dict(outcome="Checkout is live.", waiting_on="ci", check_minutes=30))
        row = self.rows_of()["w1"]
        self.assertEqual((row["outcome"], row["waitingOn"], row["checkAt"]), ("Checkout is live.", "ci", self.start + 1800))
        self.stop(commitment=dict(stream="w1", waiting_on="boss"))
        self.assertEqual(self.rows_of()["w1"]["waitingOn"], "ci")
        # A reply the review cannot act on changes nothing.
        self.consult.return_value = dict(verdict="continue", summary="More.", message="", commitment=dict(outcome="X."))
        with self.at(0):
            manager.review(self.bridge, "t1", "s", dict(hook_event_name="Stop", session_id="s"))
        self.assertEqual(self.rows_of()["w1"]["outcome"], "Checkout is live.")

    def test_row_left_out_of_the_reply_moves_on_an_hour(self):
        self.assertTrue(self.manager_state()["sweepDue"])
        self.sweep(commitments=[dict(stream="w2", waiting_on="agent", check_minutes=20)])
        rows = self.rows_of()
        self.assertEqual((rows["w1"]["checkAt"], rows["w2"]["checkAt"]), (self.start + 3600, self.start + 1200))
        self.assertIs(self.manager_state(1199)["sweepDue"], False)
        self.assertIs(self.manager_state(1200)["sweepDue"], True)
        self.sweep(1200)
        for seconds in (1201, 3599):
            self.assertIs(self.manager_state(seconds)["sweepDue"], False, seconds)
        self.assertEqual(self.rows_of()["w2"]["checkAt"], self.start + 1200 + 3600)

    def test_failed_consult_moves_due_rows_on_too(self):
        self.consult.return_value = None
        with self.at(0):
            manager.sweep(self.bridge)
        self.assertEqual({row["checkAt"] for row in self.rows_of().values()}, {self.start + 3600})
        for seconds in (600, 3599):
            self.assertIs(self.manager_state(seconds)["sweepDue"], False, seconds)

    def test_row_held_by_the_owner_is_shown_but_never_acted_on(self):
        with self.db() as db:
            lead.set_holder(db, "w1", "owner", now=self.start)
        missed = manager._act(self.bridge, dict(actions=[self.tell(), self.tell(terminal="t3")]),
                              {"t1": "w1", "t3": "w2"}, "sweep", "Looked.", rows=self.rows)
        self.assertEqual(missed, [("tell", "t1", "the owner has taken this over")])
        self.assertEqual(len(self.typed()), 2)  # Only t3 was told.
        prompt = self.sweep(actions=[self.tell()])
        self.assertIn("The boss has taken this over", prompt)
        self.assertIn("tell claude (the owner has taken this over)", self.setting("briefing"))
        with self.db() as db:
            self.assertEqual(lead.due(db, now=self.start + 9999), ["w2"])
        # What the boss asks for in chat is still done.
        self.assertEqual(manager._act(self.bridge, dict(actions=[self.tell()]), {"t1": "w1"}, "chat", "Asked."), [])
        with self.db() as db:
            lead.set_holder(db, "w2", "dropped", now=self.start)
        self.assertEqual(manager._act(self.bridge, dict(actions=[self.tell(terminal="t3")]), {"t3": "w2"}, "sweep",
                                      "Looked.", rows=self.rows), [("tell", "t3", "the owner dropped this")])

    def test_a_stop_review_leaves_a_row_the_owner_took_over_or_dropped_alone(self):
        self.consult.return_value = dict(verdict="continue", summary="More.", message="Carry on with the tests.")
        for holder in ("owner", "dropped"):
            with self.subTest(holder):
                with self.db() as db:
                    lead.set_holder(db, "w1", holder, now=self.start)
                self.consult.reset_mock()
                outcome = manager.review(self.bridge, "t1", "s", dict(hook_event_name="Stop", session_id="s"))
                self.assertEqual((outcome, self.consult.called), (manager.NOTHING, False))
                with self.db() as db:
                    lead.set_holder(db, "w1", "lead", now=self.start)
        # Taken over while the consult ran: the agent is not sent back either.
        def take_over(*args, **kwargs):
            with self.db() as db:
                lead.set_holder(db, "w1", "owner", now=self.start)
            return self.consult.return_value
        self.consult.side_effect = take_over
        outcome = manager.review(self.bridge, "t1", "s", dict(hook_event_name="Stop", session_id="s"))
        self.assertIsNone(outcome.output)
        with self.db() as db:
            self.assertEqual(store.nudges(db, "t1"), 0)

    def test_message_that_moved_nothing_is_reported_to_the_next_sweep(self):
        self.sweep(actions=[self.tell(expect="The tests pass.", check_minutes=20)])
        self.assertEqual(self.actions(), [("t1", "tell", "Run the tests.", "The tests pass.", self.start + 1200, "")])
        self.sweep(1199)
        self.assertEqual(self.actions()[0][-1], "")
        prompt = self.sweep(1200)
        self.assertEqual(self.actions()[0][-1], "nothing moved")
        self.assertIn("Result: nothing moved", prompt)
        self.assertIn("When nothing moved, do something different.", prompt)

    def test_a_new_commit_a_turn_or_a_closed_task_counts_as_moved(self):
        self.rows[0]["terminals"].append(self.terminal("c1", "codex", "Review"))

        def turn(terminal):
            self.consult.return_value = None
            manager.review(self.bridge, terminal, "s", dict(hook_event_name="Stop", session_id="s"))

        def commit(terminal):
            self.head.return_value = "b2"

        def close_task(terminal):
            self.rows[0]["tasks"][0]["status"] = "closed"

        def working(terminal):
            next(t for t in self.rows[0]["terminals"] if t["id"] == terminal)["state"] = "Working"

        def codex_turn(terminal):
            working(terminal)
            self.manager_state(450)
            next(t for t in self.rows[0]["terminals"] if t["id"] == terminal)["state"] = "Review"
        # Codex has no Stop hook, so a turn that leaves no commit and no task changed is not seen.
        for terminal, change, moved in (("t1", turn, True), ("t1", commit, True), ("t1", close_task, True),
                                        ("t1", working, True), ("t1", None, False), ("c1", commit, True),
                                        ("c1", working, True), ("c1", codex_turn, False)):
            with self.subTest(terminal=terminal, change=change.__name__ if change else "nothing"):
                self.head.return_value = "a1"
                with self.db() as db:
                    db.execute("DELETE FROM lead_actions")
                    db.execute("DELETE FROM manager_terminals")
                for each in self.rows[0]["terminals"]:
                    each["state"] = "Review"
                    self.set_activity(each["id"], "Review")  # The stop review marks it Working while it runs.
                self.rows[0]["tasks"][0]["status"] = "open"
                self.sweep(actions=[self.tell(terminal=terminal)])
                if change:
                    change(terminal)
                self.sweep(900)
                self.assertEqual(self.actions()[0][-1], "moved" if moved else "nothing moved")

    def test_a_restarted_terminal_that_comes_back_counts_as_moved(self):
        self.rows[1]["terminals"] = [self.terminal("t3", "claude", "Offline", "w2")]
        self.sweep(actions=[dict(terminal="t3", action="restart", message="")])
        self.assertEqual(self.bridge.launched, ["t3"])
        self.rows[1]["terminals"][0]["state"] = "Working"
        self.sweep(900)
        self.assertEqual(self.actions()[0][1:], ("restart", "", "", self.start + 900, "moved"))

    def test_action_check_makes_a_sweep_due(self):
        self.sweep(actions=[self.tell()])
        self.assertIs(self.manager_state(899)["sweepDue"], False)
        self.assertIs(self.manager_state(900)["sweepDue"], True)
        self.sweep(900)
        self.assertIs(self.manager_state(1500)["sweepDue"], False)

    def test_same_message_after_nothing_moved_is_refused(self):
        def act(*actions, trigger="sweep"):
            return manager._act(self.bridge, dict(actions=list(actions)), {"t1": "w1", "t9": "w1"}, trigger, "Looked.",
                                rows=self.rows)
        self.rows[0]["terminals"].append(self.terminal("t9", "claude", "Offline"))
        for terminal in ("t1", "t9"):
            with self.db() as db:
                lead.finish_action(db, lead.record_action(db, "w1", terminal, "tell", "Run the tests.", "", "", {}), {})
        self.assertEqual(act(self.tell("Run  the\ntests.")), [("tell", "t1", "already tried, and nothing moved")])
        self.assertEqual(act(self.tell(), trigger="chat"), [])  # The boss's own request.
        self.assertEqual(act(self.tell("Run only the payment tests, then report.")), [])
        self.assertEqual(act(dict(terminal="t9", action="restart", message="")), [])
        self.assertEqual(self.bridge.launched, ["t9"])

    def test_a_restart_and_an_old_tell_may_be_tried_again(self):
        self.rows[0]["terminals"].append(self.terminal("t9", "claude", "Offline"))
        act = lambda action: manager._act(self.bridge, dict(actions=[action]), {"t1": "w1", "t9": "w1"}, "sweep",
                                          "Looked.", rows=self.rows)
        with self.db() as db:
            lead.finish_action(db, lead.record_action(db, "w1", "t9", "restart", "", "", "", {}), {})
            lead.finish_action(db, lead.record_action(db, "w1", "t1", "tell", "Run the tests.", "", "", {},
                                                      now=self.start - lead.ACTIONS_SHOWN - 1), {})
        self.assertEqual(act(dict(terminal="t9", action="restart", message="")), [])
        self.assertEqual(self.bridge.launched, ["t9"])
        self.assertEqual(act(self.tell()), [])
        self.assertIn("Run the tests.", "".join(map(str, self.typed())))

    def test_an_unreadable_head_or_a_vanished_terminal_is_not_movement(self):
        before = dict(state="Offline", head="a1", tasks=[], turns=0)
        for kind, after in (("tell", dict(before, state="Review", head="")),
                            ("tell", dict(before, state="Review", head="a1")),
                            ("restart", dict(before, state="", head="")),
                            ("restart", dict(before, head="b2"))):
            with self.subTest(kind=kind, after=after), self.db() as db:
                start = dict(before, head="") if after["head"] == "a1" else before  # Unknown before, known after.
                action = lead.record_action(db, "w1", "t1", kind, "", "", "", start)
                self.assertEqual(lead.finish_action(db, action, after),
                                 lead.MOVED if after["head"] == "b2" else lead.NOTHING_MOVED)

    def test_a_consult_that_raises_moves_due_rows_on_too(self):
        self.consult.side_effect = RuntimeError("The CLI went away.")
        with self.at(0), self.assertRaises(RuntimeError):
            manager.sweep(self.bridge)
        self.assertEqual({row["checkAt"] for row in self.rows_of().values()}, {self.start + 3600})
        self.assertIs(self.manager_state(600)["sweepDue"], False)

    def test_a_database_without_lead_actions_has_no_ledger(self):
        with self.db() as db:
            db.execute("DROP TABLE lead_actions")
            self.assertIs(lead.ready(db), False)
        self.assertIn("sweepDue", self.manager_state(600))

    def test_idle_workstream_with_open_tasks_and_no_wait_is_due_now(self):
        reader = sqlite3.connect(self.bridge.path)
        self.addCleanup(reader.close)
        version = lambda: reader.execute("PRAGMA data_version").fetchone()[0]

        def due(seconds):
            self.manager_state(seconds)
            with self.db() as db:
                return lead.due(db, now=self.start + seconds)
        terminal = self.rows[0]["terminals"][0]
        terminal["state"] = "Working"
        self.sweep(commitments=[dict(stream="w1", waiting_on="agent", check_minutes=600),
                                dict(stream="w2", waiting_for="Sam's review", check_minutes=600)])
        self.assertEqual(due(10), [])
        terminal["state"] = "Review"
        self.assertEqual(due(20), ["w1"])
        before = version()
        self.assertEqual(due(30), ["w1"])
        self.assertEqual(version(), before)  # Watch builds again and again: nothing more is written.
        self.sweep(40)  # The model says nothing about it.
        for seconds in (50, 600, 3600 + 39):
            self.assertEqual(due(seconds), [], seconds)
        self.assertEqual(self.rows_of()["w1"]["checkAt"], self.start + 40 + 3600)
        terminal["state"] = "Working"
        due(3600 + 39)
        terminal["state"] = "Ready"
        self.assertEqual(due(3600 + 39), ["w1"])
        # A recorded wait, no open task, or a row the owner holds is no idle work for Lead.
        def idle_again():
            terminal["state"] = "Working"
            due(3700)
            terminal["state"] = "Review"
            return due(3700)
        self.sweep(3600 + 40, commitments=[dict(stream="w1", waiting_for="CI on PR 12", check_minutes=600)])
        self.assertEqual(idle_again(), [])
        self.sweep(3600 + 50, commitments=[dict(stream="w1", waiting_for="", check_minutes=600)])
        self.rows[0]["tasks"][0]["status"] = "closed"
        self.assertEqual(idle_again(), [])
        self.rows[0]["tasks"][0]["status"] = "open"
        with self.db() as db:
            lead.set_holder(db, "w1", "owner", now=self.start + 3600)
        self.assertEqual(idle_again(), [])

    def test_three_pushes_still_end_in_one_question(self):
        for push in range(5):
            self.sweep(900 * push, actions=[self.tell(f"Push number {push}.")])
        self.assertEqual(len(self.typed()), 2 * store.MAX_NUDGES)
        cap = self.query("SELECT terminal FROM manager_asks WHERE summary=?", (manager.NUDGE_CAP,))
        self.assertEqual(cap, [("t1",)])
        self.assertEqual([found for *_, found in self.actions()], ["nothing moved"] * store.MAX_NUDGES)

    def test_no_git_or_model_call_runs_inside_a_transaction(self):
        seen, consult = self.isolated()
        self.consult.side_effect = consult

        def head(folder):
            seen.append((self.bridge.locked, all(test_manager.Fixture.closed(db) for db in self.bridge.connections)))
            return ""
        self.head.side_effect = head
        self.sweep(actions=[self.tell()])
        self.sweep(900)
        self.stop()
        self.assertGreaterEqual(len(seen), 5)  # Two consults for the sweeps, a git look each way, the stop review.
        self.assertEqual(set(seen), {(False, True)})


class LeadBridgeTests(unittest.TestCase):
    """The real bridge, on an empty home: only the terminals and Beads are stood in for."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        issue = dict(id="mx-1", title="Checkout flow", status="open", created_at="2026-12-24T08:00:00Z",
                     metadata=dict(folder=temp.name, provider="claude"))
        for p in (patch.object(streams, "ROOT", Path(temp.name)), patch.object(streams, "terminals", return_value=set()),
                  patch.object(streams, "legacy_sessions", return_value=set()),
                  patch.object(streams.beads, "issues", side_effect=lambda bridge: [json.loads(json.dumps(issue))])):
            p.start()
            self.addCleanup(p.stop)

    def main(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            streams.main(*args)
        return output.getvalue()

    def state(self):
        return json.loads(self.main("manager-state"))

    def commitment(self):
        found, = self.state()["commitments"]
        return found

    def test_manager_state_returns_commitments(self):
        self.assertEqual({k: v for k, v in self.commitment().items() if k not in ("checkAt", "updated", "project")},
                         dict(stream="mx-1", subject="", outcome="Checkout flow", waitingOn="agent", waitingFor="",
                              nextStep=NEXT, holder="lead", hold="", state="open", result=""))

    def test_only_the_app_changes_the_holder(self):
        self.state()
        with patch.object(streams, "called_by_app", return_value=False), \
                self.assertRaisesRegex(ValueError, "from the Meridian app"):
            self.main("lead-holder", "mx-1", "owner")
        self.assertEqual(self.commitment()["holder"], "lead")
        with patch.object(streams, "called_by_app", return_value=True):
            self.assertEqual(self.main("lead-holder", "mx-1", "owner"), "")
            self.assertEqual(self.commitment()["holder"], "owner")
            self.main("lead-holder", "mx-1", "dropped")
            self.assertEqual(self.commitment()["state"], "dropped")
            self.main("lead-holder", "mx-1", "lead")
            self.assertEqual([self.commitment()[k] for k in ("state", "holder")], ["open", "lead"])
            for args, why in ((("mx-1", "boss"), "Use lead, owner or dropped"), (("mx-9", "lead"), "no commitment"),
                              (("mx-1",), "Usage: lead-holder"), (("mx-1", "lead", "x"), "Usage: lead-holder")):
                with self.assertRaisesRegex(ValueError, why):
                    self.main("lead-holder", *args)

    @contextlib.contextmanager
    def processes(self, home_chat):
        """This process under an agent's daemon, or under Home Chat's; only lsof and ps are stood in for."""
        daemon = 900001 if home_chat else 900002
        table = [(900001, 1), (900002, 1), (900004, daemon), (os.getpid(), 900004)]

        def run(args, **kwargs):
            if args[0] == "/usr/sbin/lsof":
                served = args[-1] == str(streams.TERMINALS / "meridian-bot-manager")
                return subprocess.CompletedProcess(args, 0, "900001\n" if served else "", "")
            self.assertEqual(args[0], "/bin/ps")
            return subprocess.CompletedProcess(args, 0, "".join(f"{pid} {parent}\n" for pid, parent in table), "")
        cleared = {k: v for k, v in os.environ.items() if not k.startswith("MERIDIAN_")}
        with patch.object(streams.subprocess, "run", side_effect=run), \
                patch.dict(os.environ, dict(cleared, MERIDIAN_TERMINAL="meridian-bot-manager"), clear=True):
            yield

    def test_every_caller_reads_the_ledger(self):
        self.state()
        with streams.database() as db:
            question = lead.ask(db, "mx-1", "", "choose", "", "Which host?", [], "")
            lead.record_action(db, "mx-1", "t1", "tell", "Run the tests.", "Looked.", "The tests pass.", {})
        with self.processes(home_chat=False):
            found = json.loads(self.main("lead-commitments"))
        self.assertEqual([c["stream"] for c in found["commitments"]], ["mx-1"])
        self.assertEqual([(q["id"], q["text"]) for q in found["questions"]], [(question, "Which host?")])
        self.assertEqual([(a["terminal"], a["text"], a["expect"], a["found"]) for a in found["actions"]],
                         [("t1", "Run the tests.", "The tests pass.", "")])

    def test_an_agent_terminal_cannot_change_a_commitment(self):
        self.state()
        before = self.commitment()
        with self.processes(home_chat=False), self.assertRaises(ValueError) as refusal:
            self.main("lead-commitment", "mx-1", json.dumps(dict(outcome="Shipped.")))
        self.assertEqual(str(refusal.exception), streams.HOME_CHAT_ONLY)
        self.assertEqual(self.commitment(), before)

    def test_home_chat_changes_what_update_allows_and_never_the_holder(self):
        self.state()
        with self.processes(home_chat=True):
            row = json.loads(self.main("lead-commitment", "mx-1", json.dumps(
                dict(outcome="Checkout is live.", waiting_on="owner", waiting_for="the boss's call on hosting"))))
            self.assertEqual((row["outcome"], row["waitingOn"], row["holder"]), ("Checkout is live.", "owner", "lead"))
            for fields, why in ((dict(holder="owner"), "Unknown field: holder"), (dict(state="done"), "Unknown field"),
                                (dict(stream="mx-2"), "Unknown field"), (dict(waiting_on="boss"), "waiting_on must be"),
                                ("[1]", "Expected an object"), ("{", "one JSON object")):
                with self.subTest(fields), self.assertRaisesRegex(ValueError, why):
                    self.main("lead-commitment", "mx-1", fields if isinstance(fields, str) else json.dumps(fields))
            with self.assertRaisesRegex(ValueError, "no commitment"):
                self.main("lead-commitment", "mx-9", "{}")
            with self.assertRaisesRegex(ValueError, "Usage: lead-commitment"):
                self.main("lead-commitment", "mx-1")
        self.assertEqual((self.commitment()["holder"], self.commitment()["outcome"]), ("lead", "Checkout is live."))
        with patch.object(streams, "called_by_app", return_value=True):
            self.main("lead-commitment", "mx-1", json.dumps(dict(hold="Release freeze")))
        self.assertEqual(self.commitment()["hold"], "Release freeze")

    def test_home_chat_guide_names_the_ledger_commands(self):
        with patch.object(streams.shutil, "which", side_effect=lambda tool: tool), \
                patch.object(streams, "TERMINALS", streams.ROOT / "sockets"), patch.object(streams, "run") as run:
            streams.manager_terminal("manager")
        args = run.call_args.args[0]
        guide = " ".join(args[args.index("--append-system-prompt") + 1].split())
        self.assertIn(f"Read lead-commitments before answering about status: {streams.bridge_command()} lead-commitments",
                      guide)
        self.assertIn(f"{streams.bridge_command()} lead-commitment STREAM JSON", guide)

    def test_a_prompt_in_any_terminal_closes_the_question(self):
        with streams.database() as db:  # The bridge's own schema, which maps a terminal to its workstream.
            db.execute("INSERT INTO workstream_terminals VALUES ('t9','mx-1','claude','Claude')")
            lead.ask(db, "mx-1", "", "other", "", "Which host?", [], "")
            store.note_user_prompt(db, "t9", "Use the EU host.")
            self.assertEqual(lead.questions(db), [])

    def test_pulls_reaches_the_questions(self):
        with streams.database() as db:
            question = lead.ask(db, "mx-1", "", "approve", PULL, "Approve it?", [], "")
        found = {PULL: dict(state="MERGED")}
        with patch.object(streams.links, "pull_details", return_value=found), \
                patch.object(manager, "pull_messages", side_effect=RuntimeError("no rows")):
            self.assertEqual(json.loads(self.main("pulls", PULL)), found)
        with streams.database() as db:
            self.assertEqual(lead.questions(db), [])
            self.assertIsNone(store.open_question(db, question))


if __name__ == "__main__":
    unittest.main()
