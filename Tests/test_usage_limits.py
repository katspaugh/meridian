import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import usage_limits as usage


class ClaudeUsageTests(unittest.TestCase):
    def reply(self, data):
        return subprocess.CompletedProcess([], 0, json.dumps({
            "type": "control_response", "response": {
                "subtype": "success", "request_id": "meridian-usage", "response": data,
            },
        }) + "\n")

    def test_subscription_windows_and_resets(self):
        reply = self.reply({"rate_limits_available": True, "rate_limits": {
            "five_hour": {"utilization": 32.5, "resets_at": "2099-01-01T10:00:00Z"},
            "seven_day": {"utilization": 8, "resets_at": "2099-01-05T10:00:00Z"},
        }})
        with patch.object(usage.subprocess, "run", return_value=reply):
            result = usage.claude_live()
        self.assertEqual([w["percent"] for w in result["windows"]], [32.5, 8])
        self.assertEqual([w["label"] for w in result["windows"]], ["5h", "7d"])
        self.assertTrue(all(isinstance(w["reset"], float) for w in result["windows"]))

    def test_refresh_uses_new_reading_over_cache(self):
        fresh = {"windows": [{"percent": 42}]}
        with patch.object(usage, "claude_live", return_value=fresh), \
             patch.object(usage, "claude_cached") as cached:
            self.assertEqual(usage.claude(Path("/unused")), fresh)
            cached.assert_not_called()

    def test_offline_uses_recent_cache(self):
        cached = {"windows": [{"percent": 42}], "measured": 123}
        with patch.object(usage, "claude_live", side_effect=subprocess.TimeoutExpired("claude", 12)), \
             patch.object(usage, "claude_cached", return_value=cached):
            self.assertEqual(usage.claude(Path("/unused")), cached)

    def test_signed_out_is_actionable(self):
        with patch.object(usage, "claude_live", return_value=None), \
             patch.object(usage, "claude_cached", return_value=None), \
             patch.object(usage, "claude_signed_out", return_value=True):
            result = usage.claude(Path("/unused"))
        self.assertEqual(result["status"], "Sign in")
        self.assertIn("claude auth login", result["hint"])
        self.assertEqual(result["windows"], [])

    def test_account_without_limits_does_not_show_zero_usage(self):
        with patch.object(usage.subprocess, "run", return_value=self.reply({"rate_limits_available": False})):
            result = usage.claude_live()
        self.assertEqual(result["status"], "Unavailable")
        self.assertEqual(result["windows"], [])

    def test_missing_cli_is_unavailable(self):
        with patch.object(usage.subprocess, "run", side_effect=FileNotFoundError()), \
             patch.object(usage, "claude_cached", return_value=None):
            result = usage.claude(Path("/unused"))
        self.assertEqual(result["status"], "Unavailable")


class AntigravityUsageTests(unittest.TestCase):
    @staticmethod
    def reply(groups):
        return json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}})

    def test_own_models_always_and_other_groups_once_used(self):
        def group(name, five, week, reset="2099-01-01T10:00:00Z"):
            return {"name": name, "buckets": [
                {"window": "weekly", "remaining_fraction": week, "reset_time": reset},
                {"window": "5h", "remaining_fraction": five, "reset_time": reset}]}
        result = usage.antigravity_windows(self.reply([group("Gemini Models", 0.9, 1), group("Claude and GPT models", 1, 1)]))
        self.assertEqual([(w["label"], w["percent"]) for w in result["windows"]], [("5h", 10.0), ("7d", 0.0)])
        result = usage.antigravity_windows(self.reply([group("Gemini Models", 1, 1), group("Claude and GPT models", 0.5, 0.75)]))
        self.assertEqual([w["label"] for w in result["windows"]],
                         ["5h", "7d", "Claude and GPT models 5h", "Claude and GPT models 7d"])
        self.assertEqual(result["windows"][2]["percent"], 50.0)
        # The ISO reset time is kept as Unix seconds.
        self.assertEqual(result["windows"][0]["reset"], 4070944800.0)

    def test_malformed_buckets_are_skipped(self):
        groups = [{"name": "Gemini Models", "buckets": {"window": "5h"}},
                  {"name": ["x"], "buckets": [{"window": ["5h"], "remaining_fraction": 0.5, "reset_time": 7},
                                              "junk", {"remaining_fraction": "half"}]}]
        self.assertEqual([(w["label"], w["percent"], w["reset"]) for w in usage.antigravity_windows(self.reply(groups))["windows"]],
                         [("Other models Limit", 50.0, None)])
        for text in ("Not signed in", "{}", '{"command": {"data": null}}'):
            with self.assertRaises(ValueError):
                usage.antigravity_windows(text)


class AntigravityRunTests(unittest.TestCase):
    """The footer's reading through a stand-in `agy` on PATH, run as the bridge runs it."""

    def setUp(self):
        import tempfile, os
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root, bin = Path(self.temp.name) / "home", Path(self.temp.name) / "bin"
        self.root.mkdir()
        bin.mkdir()
        self.answer = Path(self.temp.name) / "answer.json"
        self.delay = Path(self.temp.name) / "delay"
        self.agy = bin / "agy"
        # One process, so ending it ends the whole stand-in run.
        self.agy.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(float(open({str(self.delay)!r}).read()))\n"
                            f"print(open({str(self.answer)!r}).read(), end='')\n")
        self.agy.chmod(0o755)
        # Slow stand-ins outlive their refresh by design; end them with the test (their watchers then exit).
        self.addCleanup(self.end_stand_ins)
        self.answer.write_text(AntigravityUsageTests.reply([{"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.75, "reset_time": "2099-01-01T10:00:00Z"}]}]))
        self.delay.write_text("0")
        for p in (patch.dict(os.environ, PATH=f"{bin}:{os.environ['PATH']}"),
                  patch.object(usage, "codex", return_value=dict(windows=[], hint="c")),
                  patch.object(usage, "claude", return_value=dict(windows=[], hint="a"))):
            p.start()
            self.addCleanup(p.stop)

    def unrelated(self):
        """A program that is not agy, as one that reused a finished run's process ID would be."""
        import subprocess
        other = subprocess.Popen(["sleep", "30"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        return other

    def end_stand_ins(self):
        """End this test's own stand-ins: stand_ins() matches only its temporary bin/agy path."""
        import os
        for pid in self.stand_ins():
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass

    def stand_ins(self):
        """Process IDs of stand-in agy runs still going."""
        import subprocess
        found = subprocess.run(["pgrep", "-f", str(self.agy)], capture_output=True, text=True).stdout
        return [int(pid) for pid in found.split()]

    def test_a_marker_past_its_limit_never_signals_the_program_holding_its_process_id(self):
        import time
        other = self.unrelated()
        (self.root / "agy-usage.pid").write_text(f"{other.pid} {time.time() - usage.AGY_LIMIT - usage.AGY_GRACE - 1}")
        result = usage.report(self.root)
        time.sleep(0.2)
        self.assertIsNone(other.poll())
        # The stale marker is dropped and a fresh run answers.
        self.assertEqual([w["percent"] for w in result["agy"]["windows"]], [25.0])

    def finished_answer(self, pid, age):
        """A run that answered after its refresh moved on: its marker, `age` seconds old, and its output."""
        import time
        (self.root / "agy-usage.pid").write_text(f"{pid} {time.time() - age}")
        (self.root / "agy-usage.out").write_text(AntigravityUsageTests.reply([{"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": 0.5, "reset_time": "2099-01-01T10:00:00Z"}]}]))

    def test_a_finished_answer_is_read_however_long_ago_it_came(self):
        import subprocess
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.finished_answer(gone.pid, usage.AGY_LIMIT + usage.AGY_GRACE + 600)
        self.delay.write_text("30")  # The next run is slow, so the reading shown is the finished one's.
        with patch.object(usage, "AGY_WAIT", 0.3):
            self.assertEqual([w["percent"] for w in usage.report(self.root)["agy"]["windows"]], [50.0])

    def test_a_finished_answer_is_read_even_when_its_process_id_was_reused(self):
        other = self.unrelated()
        self.finished_answer(other.pid, usage.AGY_LIMIT + usage.AGY_GRACE + 1)
        self.delay.write_text("30")
        with patch.object(usage, "AGY_WAIT", 0.3):
            self.assertEqual([w["percent"] for w in usage.report(self.root)["agy"]["windows"]], [50.0])
        self.assertIsNone(other.poll())

    def test_a_fresh_marker_naming_another_program_only_delays_the_reading(self):
        import time
        other = self.unrelated()
        (self.root / "agy-usage.pid").write_text(f"{other.pid} {time.time() - 10}")
        self.assertEqual(usage.report(self.root)["agy"]["status"], "Loading")
        self.assertIsNone(other.poll())
        self.assertEqual(self.stand_ins(), [])

    def test_the_watcher_ends_a_run_past_its_limit(self):
        import time
        self.delay.write_text("30")
        with patch.object(usage, "AGY_WAIT", 0.3), patch.object(usage, "AGY_LIMIT", 1.0):
            self.assertEqual(usage.report(self.root)["agy"]["status"], "Loading")
            self.assertEqual(len(self.stand_ins()), 1)
            time.sleep(2.0)
            self.assertEqual(self.stand_ins(), [])
        # The cut-off run left no answer; the next refresh starts afresh, and agy answers in time.
        self.delay.write_text("0")
        self.assertEqual([w["percent"] for w in usage.report(self.root)["agy"]["windows"]], [25.0])

    def test_a_prompt_answer_is_read_in_the_same_refresh(self):
        result = usage.report(self.root)
        self.assertEqual([(w["label"], w["percent"]) for w in result["agy"]["windows"]], [("5h", 25.0)])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["agy-usage.json"])

    def test_a_slow_agy_never_holds_the_other_meters(self):
        import time
        self.delay.write_text("3")
        with patch.object(usage, "AGY_WAIT", 0.5):
            began = time.time()
            result = usage.report(self.root)
            self.assertLess(time.time() - began, 2)
            self.assertEqual((result["claude"]["hint"], result["codex"]["hint"], result["agy"]["status"]), ("a", "c", "Loading"))
            # A refresh while that run still goes waits for nothing and starts no second run.
            began = time.time()
            self.assertEqual(usage.report(self.root)["agy"]["status"], "Loading")
            self.assertLess(time.time() - began, 1)
            time.sleep(3.5)
            # The next refresh shows what the slow run answered, and starts a fresh run.
            self.delay.write_text("0")
            self.assertEqual([w["percent"] for w in usage.report(self.root)["agy"]["windows"]], [25.0])

    def test_last_reading_stays_while_a_run_is_slow_and_a_bad_answer_is_unavailable(self):
        usage.report(self.root)
        self.delay.write_text("3")
        with patch.object(usage, "AGY_WAIT", 0.3):
            self.assertEqual([w["percent"] for w in usage.report(self.root)["agy"]["windows"]], [25.0])
        import time
        time.sleep(3.5)
        self.delay.write_text("0")
        self.answer.write_text("Not signed in")
        # The slow run's good answer is collected first; this refresh's own run then answers badly.
        self.assertEqual(usage.report(self.root)["agy"]["status"], "Unavailable")

    def test_a_failing_antigravity_reading_leaves_the_other_meters(self):
        with patch.object(usage.AgyUsage, "result", side_effect=TypeError("boom")):
            result = usage.report(self.root)
        self.assertEqual((result["claude"]["hint"], result["codex"]["hint"], result["agy"]["status"]), ("a", "c", "Unavailable"))

    def test_missing_cli_is_left_out(self):
        with patch.object(usage.shutil, "which", return_value=None):
            self.assertNotIn("agy", usage.report(self.root))


if __name__ == "__main__":
    unittest.main()
