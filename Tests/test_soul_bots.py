"""Worker isolation, scheduling and ownership across upgrades."""
import json
import os
import time
from unittest.mock import patch

from test_manager_actions import Fixture
import bot_profiles
import manager
import manager_store as store
import soul_bots as bots


class BotTests(Fixture):
    def states(self):
        return {b["id"]: b for b in manager.state(self.bridge)["bots"]}

    def test_custom_profile_persists_and_has_no_background_worker(self):
        profile = bot_profiles.save(self.bridge, dict(name="Docs helper", prompt="Review release documentation."))
        key = profile["id"]
        self.assertEqual(bot_profiles.get(self.root, key), profile)
        state = self.states()[key]
        self.assertEqual((state["name"], state["hasWorker"], state["due"]), ("Docs helper", False, False))
        with self.assertRaises(ValueError):
            bots.run(self.bridge, key, manual=True)
        for payload in [dict(name="Docs helper", prompt="Duplicate"), dict(name="", prompt="Empty name"),
                        dict(name="New bot", prompt=" ")]:
            with self.assertRaises(ValueError):
                bot_profiles.save(self.bridge, payload)
        self.assertEqual(len(bot_profiles.catalog(self.root)), 6)

    def test_built_in_lead_coexists_with_a_saved_bot_of_the_same_name(self):
        saved = "custom-" + "a" * 32
        folder = self.root / "manager"
        folder.mkdir(exist_ok=True)
        (folder / "bots.json").write_text(json.dumps({saved: {"name": "Lead", "prompt": "Mine.", "frequency": "onDemand"},
                                                      "manager": {"name": "Manager", "prompt": "Edited."}}))
        names = {key: profile["name"] for key, profile in bot_profiles.catalog(self.root).items()}
        self.assertEqual((names["manager"], names[saved]), ("Lead", "Lead"))
        self.assertEqual(bot_profiles.save(self.bridge, {"prompt": "Still mine."}, saved)["name"], "Lead")

    def test_daily_schedule_persists_and_runs_once_when_due(self):
        profile = bot_profiles.save(self.bridge, dict(name="Mobile", prompt="Check mobile usage.", frequency="daily"))
        bot = profile["id"]
        self.assertIn(profile, bots.settings_profiles(self.root))
        with patch.object(self.bridge, "run_custom_bot", create=True, return_value="Usage checked.") as worker:
            with patch.object(bots.time, "time", return_value=200000):
                self.assertTrue(self.states()[bot]["due"])
                with manager.try_lock(self.bridge, bot + ".worker"):
                    bots.run(self.bridge, bot)
                worker.assert_not_called()
                bots.run(self.bridge, bot)
                bots.run(self.bridge, bot)
                worker.assert_called_once_with(profile)
            with patch.object(bots.time, "time", return_value=286399):
                self.assertFalse(self.states()[bot]["due"])
            with patch.object(bots.time, "time", return_value=286400):
                self.assertTrue(self.states()[bot]["due"])
                with self.db() as db:
                    store.set_setting(db, "paused", "1")
                bots.run(self.bridge, bot)
                worker.assert_called_once()
                self.assertFalse(self.states()[bot]["due"])
                with self.db() as db:
                    store.set_setting(db, "bot_paused:" + bot, "0")
                self.assertTrue(self.states()[bot]["due"])
                bots.run(self.bridge, bot)
                self.assertEqual(worker.call_count, 2)
                with self.db() as db:
                    store.set_setting(db, "bot_paused:" + bot, "1")
                bots.run(self.bridge, bot, manual=True)
                self.assertEqual(worker.call_count, 2)
            with self.db() as db:
                event = store.state(db)["events"][0]
                self.assertEqual((event["bot"], event["summary"]), (bot, "Usage checked."))

    def test_edit_legacy_bot_schedule_and_preserve_it_on_prompt_only_edit(self):
        bot = "custom-" + "0" * 32
        path = self.root / "manager" / "bots.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({bot: dict(name="Mobile", prompt="Check daily.")}))
        self.assertEqual(bot_profiles.get(self.root, bot)["frequency"], "onDemand")
        def update(**fields):
            return bot_profiles.save(self.bridge, dict(prompt="Check daily.", **fields), bot)
        update(previousFrequency="onDemand", frequency="daily")
        self.assertEqual(update()["frequency"], "daily")
        with self.assertRaisesRegex(ValueError, "changed"):
            update(previousFrequency="onDemand", frequency="weekly")
        with self.assertRaisesRegex(ValueError, "schedule"):
            update(frequency="sometimes")
        with patch.object(self.bridge, "run_custom_bot", create=True, side_effect=ValueError("Login needed.")):
            bots.run(self.bridge, bot)
        self.assertEqual(self.states()[bot]["errors"], ["Login needed."])
        self.assertFalse(self.states()[bot]["due"])
        update(frequency="onDemand")
        self.assertFalse(self.states()[bot]["hasWorker"])

    def test_settings_pair_saved_prompts_with_worker_intervals(self):
        custom = bot_profiles.save(self.bridge, dict(name="Docs", prompt="Check docs."))
        bot_profiles.save(self.bridge, dict(prompt="Check release PRs."), "reviews")
        profiles = {p["id"]: p for p in bots.settings_profiles(self.root)}
        self.assertEqual(profiles["manager"]["intervalSeconds"], manager.SWEEP_INTERVAL)
        self.assertEqual(profiles["manager"]["routineIntervalSeconds"], manager.ROUTINE_SWEEP_INTERVAL)
        for bot in ("scout", "reviews"):
            self.assertEqual(profiles[bot]["intervalSeconds"], bots.comments.INTERVAL)
        self.assertEqual(profiles["reviews"]["prompt"], "Check release PRs.")
        self.assertEqual(profiles[custom["id"]], custom)

    def test_last_activity_tracks_quiet_runs_and_bot_owned_updates(self):
        self.assertTrue(all(b["lastActivity"] is None for b in self.states().values()))
        with self.db() as db:
            store.set_setting(db, "scout_poll_time", "200")
            store.record_event(db, "", "", "comments", "follow", "Previous feedback", now=100)
            store.record_event(db, "", "", "reviews", "follow", "Review PR", now=300)
            ask = store.open_ask(db, "", "", "Which branch?", [], "", now=400, bot="reviews")
            store.add_chat(db, "assistant", "Briefing", now=500)
        state = self.states()
        self.assertEqual(state["manager"]["lastActivity"], 500)
        self.assertEqual(state["scout"]["lastActivity"], 200)
        self.assertEqual(state["reviews"]["lastActivity"], 400)
        with self.db() as db:
            store.resolve_asks(db, ask_id=ask)
            store.record_event(db, "", "", "linear", "reply", "New reply", now=600)
        state = self.states()
        self.assertEqual(state["scout"]["lastActivity"], 600)
        self.assertEqual(state["reviews"]["lastActivity"], 400)

    def test_home_chat_activity_is_scoped_to_its_saved_session(self):
        custom = bot_profiles.save(self.bridge, dict(name="Docs", prompt="Check docs."))["id"]
        folder = bot_profiles.chat_folder(self.root, custom)
        folder.mkdir(parents=True)
        config = self.root / "claude"
        project = config / "projects" / "docs"
        project.mkdir(parents=True)
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(config)):
            (project / "unrelated.jsonl").touch()
            self.assertIsNone(self.states()[custom]["lastActivity"])
            transcript = project / (bot_profiles.chat_session_id(folder) + ".jsonl")
            transcript.touch()
            os.utime(transcript, (700, 700))
            state = self.states()
            self.assertEqual(state[custom]["lastActivity"], 700)
            self.assertIsNone(state["manager"]["lastActivity"])

    def test_home_chat_activity_uses_the_transcript_mtime(self):
        folder = bot_profiles.chat_folder(self.root, "scout")
        folder.mkdir(parents=True)
        day = self.root / "codex" / "sessions" / "2026" / "12" / "10"
        day.mkdir(parents=True)
        # Codex records the resolved folder, so a data folder reached through a symlink still matches.
        real = self.root / "real-scout"
        real.mkdir()
        folder.rmdir()
        folder.symlink_to(real)
        for name, cwd, mtime in (("rollout-own.jsonl", real, 700), ("rollout-other.jsonl", self.root, 900)):
            meta = {"type": "session_meta", "payload": {"id": name[:-6], "cwd": str(cwd.resolve())}}
            (day / name).write_text(json.dumps(meta) + "\n" + "{}\n", encoding="utf-8")
            os.utime(day / name, (mtime, mtime))
        (day / "rollout-broken.jsonl").write_text("not json\n", encoding="utf-8")
        with patch.dict(os.environ, CODEX_HOME=str(self.root / "codex"), CLAUDE_CONFIG_DIR=str(self.root / "claude")):
            self.assertTrue(bot_profiles.codex_has_session(folder))
            self.assertEqual(bot_profiles.codex_session(folder), "rollout-own")
            self.assertFalse(bot_profiles.codex_has_session(self.root / "elsewhere"))
            self.assertIsNone(bot_profiles.codex_session(self.root / "elsewhere"))
            with patch.object(bots.manager.brain, "bot_agent", return_value="claude"):
                self.assertIsNone(self.states()["scout"]["lastActivity"])
            with patch.object(bots.manager.brain, "bot_agent", return_value="codex"):
                self.assertEqual(self.states()["scout"]["lastActivity"], 700)
                self.assertIsNone(self.states()["manager"]["lastActivity"])
                # Status refreshes every few seconds: rollouts no newer than the known activity are not read.
                self.assertIsNone(bot_profiles.codex_transcript(folder, newer_than=700))
                self.assertEqual(bot_profiles.codex_transcript(folder, newer_than=699).name, "rollout-own.jsonl")
                self.assertEqual(self.states()["scout"]["lastActivity"], 700)

    def test_codex_activity_scan_settles_when_a_bot_has_no_conversation(self):
        folder = bot_profiles.chat_folder(self.root, "scout")
        folder.mkdir(parents=True)
        sessions = self.root / "codex" / "sessions"
        old = sessions / "2020" / "01" / "01"
        old.mkdir(parents=True)
        for index in range(3):
            meta = {"type": "session_meta", "payload": {"id": f"other-{index}", "cwd": str(self.root)}}
            (old / f"rollout-other-{index}.jsonl").write_text(json.dumps(meta) + "\n", encoding="utf-8")
            os.utime(old / f"rollout-other-{index}.jsonl", (100, 100))
        with patch.dict(os.environ, CODEX_HOME=str(self.root / "codex"), CLAUDE_CONFIG_DIR=str(self.root / "claude")), \
             patch.object(bots.manager.brain, "bot_agent", return_value="codex"), \
             patch.object(bot_profiles, "_first_payload", wraps=bot_profiles._first_payload) as read:
            self.assertIsNone(self.states()["scout"]["lastActivity"])
            self.assertEqual(read.call_count, 3)  # The first refresh looks at the whole history once.
            read.reset_mock()
            with patch.object(bot_profiles.Path, "glob", wraps=bot_profiles.Path.glob, autospec=True) as walk:
                self.assertIsNone(self.states()["scout"]["lastActivity"])
            read.assert_not_called()  # Later refreshes skip conversations that did not change.
            self.assertNotIn("**/rollout-*.jsonl", [call.args[1] for call in walk.call_args_list])
            # A new conversation lands in today's folder and is found without rereading the history.
            today = sessions / time.strftime("%Y/%m/%d")
            today.mkdir(parents=True, exist_ok=True)
            own = today / "rollout-own.jsonl"
            meta = {"type": "session_meta", "payload": {"id": "own", "cwd": str(folder.resolve())}}
            own.write_text(json.dumps(meta) + "\n", encoding="utf-8")
            later = time.time() + 60
            os.utime(own, (later, later))
            self.assertEqual(self.states()["scout"]["lastActivity"], later)
            self.assertEqual([call.args[0].name for call in read.call_args_list], ["rollout-own.jsonl"])
            # The known conversation is checked directly as it grows, without another scan.
            read.reset_mock()
            os.utime(own, (later + 60, later + 60))
            self.assertEqual(self.states()["scout"]["lastActivity"], later + 60)
            read.assert_not_called()

    def test_prompt_edits_apply_to_workers_and_preserve_other_profiles(self):
        defaults = bot_profiles.catalog(self.root)
        for key in ["manager", "scout", "reviews"]:
            updated = bot_profiles.save(self.bridge, dict(prompt="Instruction for " + key,
                                        previousPrompt=defaults[key]["prompt"]), key)
            self.assertEqual(updated["id"], key)
        for trigger, key in [("sweep", "manager"), ("comment", "scout")]:
            self.assertIn("Instruction for " + key, manager.brain._prompt(self.root, trigger, [], False))
        with self.assertRaisesRegex(ValueError, "changed"):
            bot_profiles.save(self.bridge, dict(prompt="Stale edit", previousPrompt=defaults["reviews"]["prompt"]), "reviews")
        self.assertEqual(bot_profiles.get(self.root, "reviews")["prompt"], "Instruction for reviews")
        with self.assertRaisesRegex(ValueError, "Unknown bot"):
            bot_profiles.save(self.bridge, dict(prompt="Invalid"), "../unknown")

    def test_scout_and_reviews_schedule_independently_of_manager(self):
        self.rows = []
        with self.db() as db:
            store.set_setting(db, "watch_comments", "1")
        with patch.object(bots.comments, "watch") as scout, patch.object(bots.reviews, "poll") as review:
            bots.run(self.bridge, "scout")
            bots.run(self.bridge, "scout")
            scout.assert_called_once()
            review.assert_not_called()
            state = self.states()
            self.assertFalse(state["scout"]["due"])
            self.assertTrue(state["reviews"]["due"])
            self.assertFalse(state["manager"]["due"])
            with manager.try_lock(self.bridge, "scout.worker"):
                bots.run(self.bridge, "scout", manual=True)
                bots.run(self.bridge, "reviews")
            scout.assert_called_once()
            review.assert_called_once()
            self.assertFalse(self.states()["reviews"]["due"])
            self.consult.assert_not_called()

    def test_pause_and_individual_preferences_gate_manual_and_scheduled_watching(self):
        with self.db() as db:
            store.set_setting(db, "watch_comments", "0")
            store.set_setting(db, "watch_reviews", "1")
        with patch.object(bots.comments, "watch") as scout, patch.object(bots.reviews, "poll") as review:
            bots.run(self.bridge, "scout", manual=True)
            bots.run(self.bridge, "reviews")
            self.assertFalse(self.states()["scout"]["enabled"])
            with self.db() as db:
                store.set_setting(db, "paused", "1")
            bots.run(self.bridge, "reviews", manual=True)
            self.assertFalse(any(b["due"] for b in self.states().values()))
            scout.assert_not_called()
            review.assert_called_once()

    def test_review_delivery_leaves_scout_feedback_queued(self):
        self.rows[0]["links"] = [dict(url="https://github.com/acme/repo/pull/42")]
        with self.db() as db:
            store.set_setting(db, "watch_comments", "0")
            store.set_setting(db, "watch_reviews", "1")
            for key in ["github:comment:17", bots.comments.REVIEW_REQUEST + "acme/repo#42:now"]:
                url = self.rows[0]["links"][0]["url"]
                db.execute("INSERT INTO manager_comments(id,payload,plan) VALUES (?,?,?)",
                           (key, json.dumps(dict(id=key, target=url, url=url)),
                            json.dumps(dict(action="follow", message="Review it."))))
        with patch.object(bots.reviews, "poll"), patch.object(manager, "tell", return_value=True) as tell:
            bots.run(self.bridge, "reviews")
            tell.assert_called_once()
        with self.db() as db:
            self.assertEqual(db.execute("SELECT id FROM manager_comments WHERE done=0").fetchall(),
                             [("github:comment:17",)])
            self.assertEqual(store.state(db)["events"][0]["bot"], "reviews")

    def test_old_questions_and_new_questions_keep_their_owners(self):
        with self.db() as db:
            legacy = store.open_ask(db, "", "", "New workstream needed: investigate the build", [], "")
            db.execute("DELETE FROM manager_ask_bots WHERE id=?", (legacy,))
            store.open_ask(db, "", "", "Review this request?", [], "", bot="reviews")
            store.open_ask(db, "", "", "Which release?", [], "")
            self.assertEqual([a["bot"] for a in store.state(db)["asks"]], ["scout", "reviews", "manager"])
