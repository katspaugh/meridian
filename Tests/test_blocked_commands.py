"""Runs the commands the blocked-task reminder gives agents against a real, throwaway Beads database."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams

# The app puts its bundled bd first on the agents' PATH, so test that one when it is installed.
BUNDLED = "/Applications/Meridian.app/Contents/Helpers/bd"
BD = BUNDLED if Path(BUNDLED).exists() else shutil.which("bd") or BUNDLED


@unittest.skipUnless(Path(BD).exists(), "bd is not installed")
class BlockedCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.env = dict(os.environ, HOME=str(root), BEADS_DIR=str(root / ".beads"))
        self.cwd = root
        self.bd("init", "--quiet", "--stealth", "--prefix", "tt")
        self.parent = self.bd("create", "--title", "parent", "-t", "task", "--silent").stdout.strip()

    def bd(self, *args, check=True):
        result = subprocess.run([BD, *args], cwd=self.cwd, env=self.env, capture_output=True, text=True)
        if check and result.returncode:
            self.fail(f"bd {' '.join(args)} exited {result.returncode}: {result.stderr}")
        return result

    def child(self, title):
        return self.bd("create", "--parent", self.parent, "-t", "task", "--title", title, "--silent").stdout.strip()

    def block(self, task):
        self.bd("update", task, "-s", "blocked", "--set-metadata", "blocked_reason=VPN is off",
                "--set-metadata", "unblock_action=Connect the VPN")

    def show(self, task):
        return json.loads(self.bd("show", task, "--json").stdout)[0]

    def run_reminder_command(self, command, task):
        words = shlex.split(command.replace("CHILD", task))
        self.assertEqual(words[0], "bd")
        return self.bd(*words[1:], check=False)

    def test_resume_command_clears_status_and_fields(self):
        task = self.child("Recapture")
        self.block(task)
        result = self.run_reminder_command(streams.RESUME_BLOCKED, task)
        self.assertEqual(result.returncode, 0, result.stderr)
        issue = self.show(task)
        self.assertEqual(issue["status"], "in_progress")
        self.assertFalse((issue.get("metadata") or {}).get("blocked_reason"))
        self.assertFalse((issue.get("metadata") or {}).get("unblock_action"))

    def test_resume_command_leaves_a_task_another_terminal_already_changed(self):
        task = self.child("Recapture")
        self.bd("close", task, "--reason", "done elsewhere")
        result = self.run_reminder_command(streams.RESUME_BLOCKED, task)
        self.assertEqual(result.returncode, 13)
        self.assertEqual(self.show(task)["status"], "closed")

    def test_resume_works_after_the_prerequisite_closes(self):
        task, prerequisite = self.child("Nightly summary"), self.child("Quarantine PR")
        self.bd("dep", "add", task, prerequisite)
        self.block(task)
        self.bd("close", prerequisite, "--reason", "merged")
        self.assertEqual(self.show(task)["status"], "blocked")
        self.assertEqual(self.run_reminder_command(streams.RESUME_BLOCKED, task).returncode, 0)
        self.assertEqual(self.show(task)["status"], "in_progress")

    def test_closed_prerequisites_are_found_in_real_bd_list_output(self):
        task, prerequisite, open_one = self.child("Nightly summary"), self.child("Quarantine PR"), self.child("Other")
        self.bd("dep", "add", task, prerequisite)
        self.block(task)
        self.bd("close", prerequisite, "--reason", "merged")
        # The same reads the app makes: everything for the cache, the parent's children at session start.
        everything = json.loads(self.bd("list", "--all", "--limit", "0", "--json").stdout)
        children = json.loads(self.bd("list", "--parent", self.parent, "--all", "--limit", "0", "--json").stdout)
        for issues in (everything, children):
            self.assertEqual(streams.blocked_children(issues, issues),
                             [(task, "Nightly summary", "VPN is off", "Connect the VPN", [prerequisite])])
        self.bd("dep", "add", task, open_one)
        children = json.loads(self.bd("list", "--parent", self.parent, "--all", "--limit", "0", "--json").stdout)
        self.assertEqual(streams.blocked_children(children, children)[0][4], [])

    def test_superseded_blocked_task_can_be_closed(self):
        task = self.child("Old capture")
        self.block(task)
        self.bd("close", task, "--reason", "Replaced by the recapture task")
        self.assertEqual(self.show(task)["status"], "closed")


if __name__ == "__main__":
    unittest.main()
