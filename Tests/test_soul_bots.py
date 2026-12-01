"""Worker isolation, scheduling and ownership across upgrades."""
import json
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
        self.assertEqual(len(bot_profiles.catalog(self.root)), 4)

    def test_prompt_edits_apply_to_workers_and_preserve_other_profiles(self):
        defaults = bot_profiles.catalog(self.root)
        for key in ["manager", "scout", "reviews"]:
            updated = bot_profiles.save(self.bridge, dict(prompt="Instruction for " + key,
                                        previousPrompt=defaults[key]["prompt"]), key)
            self.assertEqual(updated["id"], key)
        with patch.object(manager.brain, "config", return_value={"model": "fable", "effort": "high"}):
            for trigger, key in [("sweep", "manager"), ("comment", "scout")]:
                args = manager.brain._command("claude", self.root, trigger, False, None, False, ())
                self.assertIn("Instruction for " + key, args[args.index("--system-prompt") + 1])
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
