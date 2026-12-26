"""The `watch` action: snapshots pushed to the app, and a refresh that changes nothing writing nothing."""
import io
import json
import os
import queue
import sqlite3
import subprocess
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
sys.path.insert(0, str(SOURCES))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import watch


def data_version(root):
    """A connection that sees every write made elsewhere: PRAGMA data_version changes when another one commits."""
    db = sqlite3.connect(root / "activity.sqlite")
    return lambda: db.execute("PRAGMA data_version").fetchone()[0]


class Clock:
    """Fake time for a Watch: sleeping moves both clocks on, and the bridge's time.time() follows."""
    def __init__(self):
        self.now, self.mono = time.time(), 1000.0

    def sleep(self, seconds):
        self.now += seconds
        self.mono += seconds

    def time(self):
        return self.now

    def monotonic(self):
        return self.mono


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.sockets = self.root / "sockets"
        self.sockets.mkdir(mode=0o700)
        (self.root / "work").mkdir()
        self.stream = dict(id="mx-1", title="Stream", status="open", external_ref="https://github.com/o/r/pull/7",
                           created_at="2026-12-23T10:00:00Z",
                           metadata=dict(folder=str(self.root / "work"), provider="claude"))
        self.question = dict(id="mx-2", title="Why", status="open",
                             metadata=dict(folder=str(self.root / "work"), provider="claude", kind="question"))
        self.child = dict(id="mx-1.1", parent="mx-1", title="Step", status="blocked",
                          metadata=dict(blocked_reason="The VPN is disconnected", unblock_action="Connect it"))
        self.issues = [self.stream, self.question, self.child]
        self.bd_calls = 0
        for change in (patch.object(streams, "ROOT", self.root), patch.object(streams, "TERMINALS", self.sockets),
                       patch.object(streams, "legacy_sessions", return_value=set()),
                       patch.object(streams, "bd", side_effect=self.bd)):
            change.start()
            self.addCleanup(change.stop)
        with streams.database() as db:
            for key in ("mx-1", "mx-2"):
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')", (key, key))
                db.execute("INSERT INTO activity VALUES (?,'s','Review','Finished',NULL)", (key,))

    def bd(self, *args):
        self.bd_calls += 1
        return json.dumps(self.issues)

    def watcher(self, clock=None):
        out = io.StringIO()
        clock = clock or Clock()
        exits = []
        result = watch.Watch(streams, out, clock=clock.time, monotonic=clock.monotonic, sleep=clock.sleep,
                             exit=exits.append)
        result.signal_db = streams.database()
        self.addCleanup(result.signal_db.close)
        result.exits = exits
        return result, out

    @staticmethod
    def lines(out):
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def snapshots(self, out):
        return [line for line in self.lines(out) if line["type"] == "snapshot"]


class QuietRefreshTests(Fixture):
    def test_second_refresh_writes_nothing(self):
        version = data_version(self.root)
        streams.manager.state(streams)  # A refresh, and the Manager state from it.
        before = version()
        for _ in range(2):
            streams.manager.state(streams)
        self.assertEqual(version(), before)
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT task FROM current_blockers").fetchall(), [("mx-1.1",)])
            self.assertEqual(streams.manager_store.setting(db, "project:mx-1"), str(self.root / "work"))
            self.assertTrue(streams.manager_store.is_question(db, "mx-2"))
        # A real change is still written.
        self.child["metadata"]["blocked_reason"] = "The key expired"
        streams.streams()
        self.assertNotEqual(version(), before)

    def reminded(self):
        return "The VPN is disconnected" in streams.agent_context("mx-1", "UserPromptSubmit")

    def test_blockers_stay_fresh_without_changes(self):
        clock = Clock()
        builds = []
        real = streams.streams
        with patch.object(streams.time, "time", clock.time), \
                patch.object(streams, "streams", lambda **kwargs: builds.append(1) or real(**kwargs)):
            watcher, out = self.watcher(clock)
            version = data_version(self.root)
            watcher.loop(iterations=4)
            before, builds[:] = version(), []
            idle = 3 * streams.BLOCKERS_FRESH_SECONDS
            stale = []

            def step(seconds):  # Asked every 2 s, also between the idle builds.
                clock.sleep(seconds)
                if round(clock.mono / seconds) % 4 == 0 and not self.reminded():
                    stale.append(clock.now)
            watcher.sleep = step
            watcher.loop(iterations=int(idle / watch.POLL))
            self.assertEqual(stale, [], "the reminder went stale")
            self.assertNotEqual(version(), before, "blockers_seen was renewed")
            # The renewals go through the watcher's own connection, so they never wake it: only the periodic builds ran.
            self.assertLessEqual(len(builds), idle / watch.IDLE_REBUILD + 3)
            self.assertEqual(len(self.snapshots(out)), 1)
            # Once watch stops, the reminders go stale as they did when the app stopped refreshing.
            clock.sleep(streams.BLOCKERS_FRESH_SECONDS + 1)
            self.assertFalse(self.reminded(), "the reminder outlived watch")


    def test_reminders_go_stale_while_builds_fail(self):
        """Only a build renews the reminders: while builds fail they go stale, as when the app stopped refreshing."""
        clock = Clock()
        with patch.object(streams.time, "time", clock.time):
            watcher, out = self.watcher(clock)
            watcher.loop(iterations=4)
            self.assertTrue(self.reminded())
            with patch.object(streams, "bd", side_effect=ValueError("Dolt is busy")):
                watcher.sleep(watch.IDLE_REBUILD)
                watcher.loop(iterations=int(3 * streams.BLOCKERS_FRESH_SECONDS / watch.POLL))
            self.assertFalse(self.reminded(), "renewed although no build confirmed them")


class WatchTests(Fixture):
    def test_no_transaction_stays_open_between_checks(self):
        """activity.sqlite is moving to WAL. A read or write left open in watch between its checks would pin the log:
        no checkpoint could empty it, and the -wal file would grow for as long as the app runs."""
        setup = sqlite3.connect(self.root / "activity.sqlite")
        self.assertEqual(setup.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        setup.close()
        other = sqlite3.connect(self.root / "activity.sqlite", timeout=0.1, isolation_level=None)
        self.addCleanup(other.close)
        wal = self.root / "activity.sqlite-wal"
        seen = lambda: other.execute("SELECT value FROM manager_settings WHERE key='blockers_seen'").fetchone()
        clock = Clock()
        checks = []
        with patch.object(streams.time, "time", clock.time):
            watcher, out = self.watcher(clock)

            def between(seconds):
                clock.sleep(seconds)
                # Another process writes now and then, and checkpoints the whole log away after every check.
                if len(checks) % 5 == 0:
                    other.execute("INSERT OR REPLACE INTO manager_settings VALUES ('elsewhere', ?)", (repr(clock.now),))
                busy, _, _ = other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                checks.append((busy, wal.stat().st_size, watcher.signal_db.in_transaction))
            watcher.sleep = between
            watcher.loop(iterations=1)
            renewed = seen()
            watcher.loop(iterations=int(2 * streams.BLOCKERS_RENEW_SECONDS / watch.POLL))
        self.assertNotEqual(seen(), renewed, "watch renewed blockers_seen meanwhile")
        self.assertGreater(len(self.snapshots(out)), 0)
        self.assertEqual(set(checks), {(0, 0, False)}, "(checkpoint busy, -wal bytes, watch in a transaction)")

    def test_blocker_history_kept_without_waking_watch(self):
        """watch writes last_seen, and the rest of the blocked tasks' bookkeeping, through its own connection, which
        does not wake it. last_seen moves in LAST_SEEN_STEP steps: a blocker seen less than that before a retro was
        already in that retro."""
        clock = Clock()
        builds = []
        real = streams.streams
        with patch.object(streams.time, "time", clock.time), \
                patch.object(streams, "streams", lambda **kwargs: builds.append(1) or real(**kwargs)):
            watcher, out = self.watcher(clock)
            watcher.loop(iterations=4)
            builds[:] = []
            watcher.loop(iterations=int(streams.retro.LAST_SEEN_STEP * 1.5 / watch.POLL))
            with streams.database() as db:
                last_seen, = db.execute("SELECT last_seen FROM blocker_history WHERE task='mx-1.1'").fetchone()
                seen = float(streams.manager_store.setting(db, "blockers_seen"))
            self.assertGreater(last_seen, clock.now - streams.retro.LAST_SEEN_STEP - watch.IDLE_REBUILD)
            self.assertLess(clock.now - seen, watch.IDLE_REBUILD + watch.POLL)
        self.assertLessEqual(len(builds), streams.retro.LAST_SEEN_STEP * 1.5 / watch.IDLE_REBUILD + 1,
                             "only the timed builds ran")
        self.assertEqual(len(self.snapshots(out)), 1)

    def test_transcript_scan_does_not_wake_watch(self):
        """A growing transcript is scanned for links on the timed build. What the scan records is in that build's
        rows, so it is written through watch's own connection: no second build follows."""
        transcript = self.root / "work" / "session.jsonl"
        transcript.write_text(json.dumps(dict(type="user", message=dict(content="Start"))) + "\n")
        with streams.database() as db:
            db.execute("UPDATE activity SET transcript=? WHERE id='mx-1'", (str(transcript),))
        clock = Clock()
        builds = []
        real = streams.streams
        with patch.object(streams, "streams", lambda **kwargs: builds.append(clock.mono) or real(**kwargs)):
            watcher, out = self.watcher(clock)
            watcher.loop(iterations=4)
            with transcript.open("a") as file:
                file.write(json.dumps(dict(type="assistant", message=dict(content=[dict(type="text", text="Done")]))) + "\n")
            builds[:] = []
            watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 4)
        self.assertEqual(len(builds), 1)
        with streams.database() as db:
            offset, = db.execute("SELECT offset FROM link_index WHERE stream='mx-1'").fetchone()
        self.assertEqual(offset, transcript.stat().st_size)

    def test_a_failed_build_leaves_no_transaction_open(self):
        transcript = self.root / "work" / "session.jsonl"
        transcript.write_text("{}\n")
        with streams.database() as db:
            db.execute("UPDATE activity SET transcript=? WHERE id='mx-1'", (str(transcript),))
        watcher, out = self.watcher()

        def broken(db, *args):
            db.execute("INSERT OR REPLACE INTO manager_settings VALUES ('half-written', '1')")
            raise ValueError("bad transcript line")
        with patch.object(streams.links, "backfill", broken):
            watcher.loop(iterations=1)
        self.assertEqual([line["type"] for line in self.lines(out)], ["error"])
        self.assertFalse(watcher.signal_db.in_transaction)
        other = sqlite3.connect(self.root / "activity.sqlite", timeout=0)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")  # Hooks can write at once.
        other.rollback()
        self.assertIsNone(other.execute("SELECT value FROM manager_settings WHERE key='half-written'").fetchone())

    def test_rows_reach_the_app_as_streams_built_them(self):
        """watch derives the Manager state from the same rows before it sends them; that must not change them."""
        self.issues.append(dict(id="mx-3", title="Sub", status="open", external_ref="https://github.com/o/r/pull/8",
                                metadata=dict(folder=str(self.root / "work"), provider="claude", parentStream="mx-1")))
        with streams.database() as db:
            db.execute("INSERT INTO workstream_terminals VALUES ('mx-3','mx-3','claude','Claude')")
            db.execute("INSERT INTO activity VALUES ('mx-3','s','Working','Editing',NULL)")
        watcher, out = self.watcher()
        watcher.loop(iterations=4)
        sent = self.snapshots(out)[-1]["streams"]
        self.assertEqual(sent, json.loads(json.dumps(streams.streams())))
        sub, = (row for row in sent if row["id"] == "mx-3")
        self.assertEqual(sub["parentStream"], "mx-1")
        self.assertNotIn("subStreams", next(row for row in sent if row["id"] == "mx-1"))

    def test_timed_build_every_30_s_unless_a_terminal_works(self):
        """An interrupted turn shows only in the transcript, which has no signal: a terminal at work is built every
        10 s. Without one, every 30 s."""
        clock = Clock()
        times = []
        real = streams.streams
        daemon = streams.socket.socket(streams.socket.AF_UNIX)  # A terminal at work has a daemon that answers.
        self.addCleanup(daemon.close)
        daemon.bind(str(self.sockets / "mx-1"))
        daemon.listen()
        with patch.object(streams, "streams", lambda **kwargs: times.append(clock.mono) or real(**kwargs)):
            watcher, out = self.watcher(clock)
            watcher.loop(iterations=4)  # The first build's own writes lead to one more.
            times[:] = []
            watcher.loop(iterations=int(100 / watch.POLL))
            self.assertEqual({round(b - a) for a, b in zip(times, times[1:])}, {watch.IDLE_REBUILD})
            self.assertGreaterEqual(len(times), 3)
            for state in ("Working", "Needs you"):
                with streams.database() as db:
                    db.execute("UPDATE activity SET state=? WHERE id='mx-1'", (state,))
                watcher.loop(iterations=2)
                times[:] = []
                watcher.loop(iterations=int(35 / watch.POLL))
                self.assertEqual(self.snapshots(out)[-1]["streams"][0]["terminals"][0]["state"], state)
                self.assertEqual({round(b - a) for a, b in zip(times, times[1:])}, {watch.REBUILD}, state)
                self.assertGreaterEqual(len(times), 3)
            with streams.database() as db:
                db.execute("UPDATE activity SET state='Ready' WHERE id='mx-1'")
            watcher.loop(iterations=2)
            times[:] = []
            watcher.loop(iterations=int(100 / watch.POLL))
            self.assertEqual({round(b - a) for a, b in zip(times, times[1:])}, {watch.IDLE_REBUILD})

    def test_a_snapshot_carries_only_changed_rows(self):
        """All rows of a long-used Meridian are more than ten megabytes, so only the first snapshot has them all, and
        the one after an error, when the app may have lost some."""
        watcher, out = self.watcher()
        watcher.loop(iterations=4)
        self.stream["title"] = "Renamed"
        watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 1)
        with patch.object(streams, "bd", side_effect=ValueError("Dolt is busy")):
            watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 1)
        watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 1)
        sent = self.snapshots(out)
        self.assertEqual([line["order"] for line in sent], [["mx-1", "mx-2"]] * 3)
        self.assertEqual([[row["id"] for row in line["streams"]] for line in sent], [["mx-1", "mx-2"], ["mx-1"], ["mx-1", "mx-2"]])

    def test_snapshot_only_when_changed(self):
        watcher, out = self.watcher()
        watcher.loop(iterations=int(3 * watch.IDLE_REBUILD / watch.POLL))
        first, = self.snapshots(out)
        self.assertEqual(first["version"], watch.VERSION)
        self.assertEqual([row["id"] for row in first["streams"]], ["mx-1", "mx-2"])
        self.assertIn("bots", first["manager"])
        self.assertGreaterEqual(self.bd_calls, 3, "the periodic rebuild still reads")
        self.stream["title"] = "Renamed"  # No signal shows it here: this store has no signature.
        watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 1)
        second = self.snapshots(out)[1]
        self.assertEqual(second["streams"][0]["title"], "Renamed")
        self.assertGreater(second["built"], first["built"])

    def test_a_change_in_leads_ledger_reaches_the_app_and_nothing_else_wakes_it(self):
        lead, builds, real = streams.manager.lead, [], streams.streams
        soon = int(5 / watch.POLL)  # Well before a timed build.
        with patch.object(streams, "streams", lambda **kwargs: builds.append(1) or real(**kwargs)):
            watcher, out = self.watcher()
            watcher.loop(iterations=soon)  # The first build adds the row, which leads to one more.
            row, = self.snapshots(out)[-1]["manager"]["commitments"]
            self.assertEqual((row["stream"], row["outcome"], row["hold"]), ("mx-1", "Stream", ""))
            sent, builds[:] = len(self.snapshots(out)), []
            with streams.database() as db:
                lead.sync(db, real())  # What a refresh outside watch does.
            watcher.loop(iterations=soon)
            self.assertEqual((builds, len(self.snapshots(out))), ([], sent))
            with streams.database() as db:
                lead.update(db, "mx-1", dict(hold="Wait for the release."))
            watcher.loop(iterations=soon)
            self.assertEqual(self.snapshots(out)[-1]["manager"]["commitments"][0]["hold"], "Wait for the release.")
            with streams.database() as db:
                question = lead.ask(db, "mx-1", "mx-1", "other", "", "Which host?", [], "")
            watcher.loop(iterations=soon)
            self.assertEqual([ask["summary"] for ask in self.snapshots(out)[-1]["manager"]["asks"]], ["Which host?"])
            with streams.database() as db:
                streams.manager_store.dismiss_ask(db, question)
            watcher.loop(iterations=soon)
            self.assertEqual(self.snapshots(out)[-1]["manager"]["asks"], [])
            self.assertEqual(len(self.snapshots(out)), sent + 3)  # One for each change.

    def test_a_check_time_that_passes_makes_a_sweep_due(self):
        clock, manager = Clock(), streams.manager
        with patch.object(streams.time, "time", clock.time):
            manager.state(streams)  # Adds the row.
            with streams.database() as db:
                streams.manager_store.set_setting(db, "paused", "0")
                manager.lead.update(db, "mx-1", dict(check_minutes=15))
            manager.mark_swept(streams, manager.signature(streams.streams()))
            watcher, out = self.watcher(clock)
            watcher.loop(iterations=int(890 / watch.POLL))
            self.assertEqual({line["manager"]["sweepDue"] for line in self.snapshots(out)}, {False})
            watcher.loop(iterations=int((10 + watch.IDLE_REBUILD) / watch.POLL) + 1)  # No signal shows it: a timed build does.
            self.assertTrue(self.snapshots(out)[-1]["manager"]["sweepDue"])

    def test_change_during_a_read_leads_to_one_more_read(self):
        watcher, out = self.watcher()
        watcher.loop(iterations=4)  # The first build writes what is new to activity.sqlite, the second nothing.
        builds = []
        real = streams.streams

        def slow(**kwargs):
            builds.append(len(builds))
            if len(builds) == 1:
                for n in range(5):  # Several hook writes while one read runs.
                    with streams.database() as db:
                        db.execute("UPDATE activity SET detail=? WHERE id='mx-1'", (f"Step {n}",))
            return real(**kwargs)
        with streams.database() as db:
            db.execute("UPDATE activity SET detail='Started' WHERE id='mx-1'")
        with patch.object(streams, "streams", slow):
            watcher.loop(iterations=8)
        self.assertEqual(len(builds), 2)
        self.assertEqual(self.snapshots(out)[-1]["streams"][0]["detail"], "Step 4")

    def test_the_app_gets_a_snapshot_when_it_asks_although_nothing_changed(self):
        clock = Clock()
        watcher, out = self.watcher(clock)
        watcher.loop(iterations=4)
        before = len(self.snapshots(out))
        asked = clock.now
        watcher.follow_stdin(io.BytesIO(b"\n\n"))
        self.assertEqual(watcher.exits, [0])  # The app closed it after that.
        watcher.loop(iterations=4)
        lines = self.snapshots(out)
        self.assertEqual(len(lines), before + 1)  # Asked twice at once: one build answers both.
        self.assertGreaterEqual(lines[-1]["built"], asked)
        self.assertEqual((lines[-1]["streams"], lines[-1]["order"]), ([], ["mx-1", "mx-2"]))

    def test_an_ask_that_comes_as_a_build_begins_is_answered(self):
        class Late(threading.Event):
            """The app asks just after the loop has looked."""
            looks = 0

            def is_set(self):
                before = super().is_set()
                self.looks += 1
                if self.looks == 1:
                    self.set()
                return before
        watcher, out = self.watcher()
        watcher.asked = Late()
        watcher.loop(iterations=4)
        self.assertEqual([len(line["streams"]) for line in self.snapshots(out)], [2, 0])

    def test_alive_line_when_idle(self):
        watcher, out = self.watcher()
        watcher.loop(iterations=1)
        watcher.beat()
        self.assertEqual([line["type"] for line in self.lines(out)], ["snapshot"])
        watcher.sleep(watch.ALIVE)
        watcher.beat()
        self.assertEqual([line["type"] for line in self.lines(out)], ["snapshot", "alive"])
        # A build stuck for longer than STALLED goes quiet, so the app restarts the process.
        watcher.sleep(watch.STALLED)
        watcher.beat()
        self.assertEqual(len(self.lines(out)), 2)

    def test_error_line_then_recovery(self):
        watcher, out = self.watcher()
        watcher.loop(iterations=4)
        with patch.object(streams, "bd", side_effect=ValueError("Dolt is busy")):
            watcher.loop(iterations=int(watch.IDLE_REBUILD / watch.POLL) + 1)
        watcher.sleep(watch.REBUILD)  # After a failed read the next comes sooner, even when no terminal works.
        watcher.loop(iterations=1)
        with patch.object(streams.manager, "state", side_effect=RuntimeError("bad bot")):
            watcher.sleep(watch.IDLE_REBUILD)
            watcher.loop(iterations=1)
        watcher.sleep(watch.IDLE_REBUILD)
        watcher.loop(iterations=1)
        lines = [line for line in self.lines(out) if line["type"] != "alive"]
        self.assertEqual([(line["type"], line.get("source"), line.get("message")) for line in lines],
                         [("snapshot", None, None), ("error", "streams", "Dolt is busy"), ("snapshot", None, None),
                          ("error", "manager", "bad bot"), ("snapshot", None, None), ("snapshot", None, None)])
        # Nothing changed, and the rows still came after the error, so the app can clear it.
        self.assertEqual(lines[2]["streams"], lines[0]["streams"])
        self.assertEqual(lines[2]["manager"], lines[0]["manager"])
        self.assertIsNone(lines[4]["manager"])
        self.assertEqual(lines[5]["manager"], lines[0]["manager"])

    def test_manager_state_uses_the_rows_and_still_confirms_a_sweep_under_the_lock(self):
        rows = streams.streams()
        rows[0]["state"], rows[0]["terminals"][0]["state"] = "Offline", "Offline"
        rows[0]["tasks"] = [dict(id="mx-1.1", title="Step", status="open")]
        with streams.database() as db:
            streams.manager_store.set_setting(db, "paused", "0")
            streams.manager_store.set_setting(db, "sweep_time", repr(time.time() - streams.manager.SWEEP_INTERVAL))
        with patch.object(streams, "streams") as reread:
            with (self.root / "bridge.lock").open("a") as lock:  # A launch holds it until its terminal listens.
                streams.fcntl.flock(lock, streams.fcntl.LOCK_EX)
                self.assertFalse(streams.manager.state(streams, rows)["sweepDue"])
            self.assertTrue(streams.manager.state(streams, rows)["sweepDue"])
        reread.assert_not_called()


class BuildCacheTests(unittest.TestCase):
    """A build reads subagent folders, their .meta.json and review handoffs through caches keyed on mtime: a change
    must still show on the next build."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        streams.subagents.initialize(self.db)

    def test_subagents_folder_and_meta_changes_show(self):
        transcript = self.root / "session.jsonl"
        folder = self.root / "session" / "subagents"
        folder.mkdir(parents=True)
        meta = folder / "agent-a1.meta.json"
        meta.write_text(json.dumps(dict(description="Explore", agentType="Explore", finished=False)))
        found = lambda: {item["id"]: (item["title"], item["state"]) for item in streams.subagents.discover(
            self.db, "t1", "s1", str(transcript), True, streams.subagents.Index(self.db))}
        self.assertEqual(found(), {"s1/a1": ("Explore", "Working")})
        meta.write_text(json.dumps(dict(description="Explore more", agentType="Explore", finished=True)))
        os.utime(meta, ns=(meta.stat().st_atime_ns, meta.stat().st_mtime_ns + 1000))
        (folder / "agent-b2.meta.json").write_text(json.dumps(dict(description="Plan", finished=False)))
        os.utime(folder, ns=(folder.stat().st_atime_ns, folder.stat().st_mtime_ns + 1000))
        self.assertEqual(found(), {"s1/a1": ("Explore more", "Finished"), "s1/b2": ("Plan", "Working")})
        # Without an index, as `messages` calls it, the same.
        self.assertEqual(len(streams.subagents.discover(self.db, "t1", "s1", str(transcript), True)), 2)

    def test_review_handoff_change_shows(self):
        streams.workstream_review.initialize(self.db)
        self.db.execute("CREATE TABLE IF NOT EXISTS manager_settings (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS activity (id TEXT, session TEXT, state TEXT, detail TEXT, transcript TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS closed_terminals (id TEXT PRIMARY KEY)")
        packet = self.root / "packet"
        packet.mkdir()
        handoff = packet / "handoff.json"
        handoff.write_text(json.dumps(dict(request="First", evidence="", images=[])))
        self.db.execute("INSERT INTO workstream_reviews (id,stream,owner,session,revision,packet,rules,created) "
                        "VALUES (1,'mx-1','t1','s1','abc',?,'',1)", (str(packet),))
        self.db.execute("INSERT INTO workstream_reviewers VALUES ('r1',1,'claude','m','Approved','',0)")
        reviews = lambda: streams.workstream_review.histories(self.db, ["mx-1", "mx-2"])
        self.assertEqual([(r["request"], [x["status"] for x in r["reviewers"]]) for r in reviews()["mx-1"]],
                         [("First", ["Approved"])])
        self.assertEqual(reviews()["mx-2"], [])
        handoff.write_text(json.dumps(dict(request="Second, longer", evidence="", images=[])))
        self.assertEqual(reviews()["mx-1"][0]["request"], "Second, longer")
        self.assertEqual(streams.workstream_review.history(self.db, "mx-1"), reviews()["mx-1"])
        # Meridian's own merge of the stream ends the round; a key that only looks like it does not.
        self.assertFalse(reviews()["mx-1"][0]["merged"])
        self.db.execute("INSERT INTO manager_settings VALUES ('reviewXmerge:mx-1', '5')")
        self.assertFalse(reviews()["mx-1"][0]["merged"])
        self.db.execute("INSERT INTO manager_settings VALUES ('review_merge:mx-1', '5')")
        self.assertTrue(reviews()["mx-1"][0]["merged"])


class WatchProcessTests(unittest.TestCase):
    """`streams.py watch` as the app runs it, with a fake bd over a store laid out as Dolt's."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "work").mkdir()
        noms = self.root / ".beads/embeddeddolt/mx/.dolt/noms"
        noms.mkdir(parents=True)
        (self.root / ".beads/metadata.json").write_text(json.dumps(dict(dolt_mode="embedded")))
        self.manifest = noms / "manifest"
        tools = self.root / "bin"
        tools.mkdir()
        (tools / "bd").write_text(f"#!/bin/sh\necho \"$*\" >> '{self.root}/bd.log'\ncat '{self.root}/issues.json'\n")
        (tools / "bd").chmod(0o700)
        self.stream = dict(id="mx-1", title="Stream", status="open",
                           metadata=dict(folder=str(self.root / "work"), provider="claude"))
        self.write_beads()
        self.env = dict(os.environ, MERIDIAN_HOME=str(self.root), PATH=str(tools) + os.pathsep + os.environ["PATH"])
        self.env.pop("BEADS_DIR", None)
        self.sockets = streams.meridian_paths.terminal_paths(self.root, self.root)[1]
        self.sockets.mkdir(mode=0o700)
        self.addCleanup(self.sockets.rmdir)
        # The terminal's daemon, so its row shows what the hook wrote instead of Offline.
        daemon = streams.socket.socket(streams.socket.AF_UNIX)
        daemon.bind(str(self.sockets / "mx-1"))
        daemon.listen()
        self.addCleanup(lambda: (self.sockets / "mx-1").unlink())
        self.addCleanup(daemon.close)
        with patch.object(streams, "ROOT", self.root):
            with streams.database() as db:
                db.execute("INSERT INTO workstream_terminals VALUES ('mx-1','mx-1','claude','Claude')")
                db.execute("INSERT INTO activity VALUES ('mx-1','s','Review','Finished',NULL)")

    def write_beads(self):
        """What a bd write does: new issues, and a new root hash in the manifest."""
        (self.root / "issues.json").write_text(json.dumps([self.stream]))
        self.manifest.write_text(os.urandom(8).hex())

    PARENT = """import subprocess, sys, time
watch = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
holder = subprocess.Popen(["sleep", "60"], pass_fds=[watch.stdin.fileno()] if sys.argv[1] == "leak" else [])
print(watch.pid, holder.pid, flush=True)
time.sleep(600)
"""

    def start(self, *, parent=None):
        self.lines = queue.Queue()
        command = [sys.executable, str(SOURCES / "streams.py"), "watch"]
        if parent:
            # A parent that holds the pipe and then dies without closing anything, as a crashed app does. With
            # "leak", another of its children holds the write end too, so only the parent's death can end watch.
            command = [sys.executable, "-c", self.PARENT, parent, *command]
        process = subprocess.Popen(command, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(lambda: process.poll() is None and process.kill())  # Runs first.
        if parent:
            child, holder = map(int, process.stdout.readline().split())
            for pid in (child, holder):
                self.addCleanup(lambda pid=pid: os.kill(pid, signal.SIGKILL) if alive(pid) else None)
            return process, child

        def read():
            for line in process.stdout:
                self.lines.put((time.monotonic(), line))
        threading.Thread(target=read, daemon=True).start()
        return process

    def until(self, condition, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                arrived, line = self.lines.get(timeout=deadline - time.monotonic())
            except queue.Empty:
                break
            message = json.loads(line)
            if condition(message):
                return arrived, message, line
        self.fail("no matching line from watch")

    def settled(self):
        """Watch's first build writes what is new to activity.sqlite, which leads to one more; let both pass."""
        self.start()
        self.until(lambda m: m["type"] == "snapshot")
        time.sleep(2)

    def test_hook_write_appears_within_one_second(self):
        self.settled()
        written = time.monotonic()
        with patch.object(streams, "ROOT", self.root):
            with streams.database() as db:  # What a hook does when the agent starts work.
                db.execute("UPDATE activity SET state='Working',detail='Editing files' WHERE id='mx-1'")
        arrived, snapshot, _ = self.until(lambda m: m["type"] == "snapshot"
                                          and m["streams"][0]["terminals"][0]["detail"] == "Editing files")
        read = time.time() - snapshot["built"] - (time.monotonic() - arrived)
        self.assertLess(arrived - written, 1 + read, f"one read took {read:.2f} s")

    def test_terminal_socket_appears(self):
        """A launch's daemon starts listening after its rows are written: the socket folder is a signal of its own."""
        with patch.object(streams, "ROOT", self.root):
            with streams.database() as db:
                db.execute("INSERT INTO workstream_terminals VALUES ('term-2','mx-1','codex','Codex')")
                db.execute("INSERT INTO activity VALUES ('term-2','s2','Ready','Ready',NULL)")
        self.start()
        self.until(lambda m: m["type"] == "snapshot" and [t["live"] for t in m["streams"][0]["terminals"]] == [True, False])
        time.sleep(1)
        daemon = streams.socket.socket(streams.socket.AF_UNIX)
        self.addCleanup(lambda: (self.sockets / "term-2").unlink())
        self.addCleanup(daemon.close)
        listening = time.monotonic()
        daemon.bind(str(self.sockets / "term-2"))
        daemon.listen()
        arrived, snapshot, _ = self.until(lambda m: m["type"] == "snapshot" and all(t["live"] for t in m["streams"][0]["terminals"]))
        read = time.time() - snapshot["built"] - (time.monotonic() - arrived)
        self.assertLess(arrived - listening, 1 + read, f"one read took {read:.2f} s")

    def test_beads_write_appears(self):
        self.settled()
        self.stream["title"] = "Renamed by an agent"
        written = time.monotonic()
        self.write_beads()
        arrived, snapshot, _ = self.until(lambda m: m["type"] == "snapshot" and m["streams"][0]["title"] == self.stream["title"])
        read = time.time() - snapshot["built"] - (time.monotonic() - arrived)
        self.assertLess(arrived - written, 1 + read, f"one read took {read:.2f} s")
        # Unchanged since, so the cached list serves every later build: no new bd read within MAX_AGE.
        reads = (self.root / "bd.log").read_text().count("list")
        time.sleep(2)
        self.assertEqual((self.root / "bd.log").read_text().count("list"), reads)

    def test_lines_are_whole_json(self):
        self.stream["title"] = "Line one\nline two\u2028line three\u2029end \"quoted\""
        self.write_beads()
        self.start()
        _, snapshot, line = self.until(lambda m: m["type"] == "snapshot")
        self.assertEqual(snapshot["streams"][0]["title"], self.stream["title"])
        self.assertEqual(line.count(b"\n"), 1)
        self.assertTrue(line.endswith(b"\n"))
        self.assertTrue(line.isascii())

    def test_watch_exits_when_stdin_closes(self):
        process = self.start()
        self.until(lambda m: m["type"] == "snapshot")
        closed = time.monotonic()
        process.stdin.close()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertLess(time.monotonic() - closed, 2)

    def test_watch_exits_when_its_parent_is_killed(self):
        for mode in ("pipe", "leak"):
            with self.subTest(mode):
                parent, child = self.start(parent=mode)
                deadline = time.monotonic() + 30
                while not (self.root / "activity.sqlite").exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                time.sleep(1)
                self.assertTrue(alive(child), "watch was not running")
                parent.kill()
                parent.wait()
                killed = time.monotonic()
                while alive(child) and time.monotonic() - killed < 10:
                    time.sleep(0.1)
                self.assertFalse(alive(child))
                self.assertLess(time.monotonic() - killed, 5)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A dead child stays a zombie until its parent, gone too, is replaced by launchd, which reaps it.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


if __name__ == "__main__":
    unittest.main()
