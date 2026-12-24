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

HELPERS = Path("/Applications/Meridian.app/Contents/Helpers")
SOURCES = Path(__file__).resolve().parents[1] / "Sources"
# Without the installed app, as in CI, the bd that scripts/helpers.sh put on PATH: the same pinned version.
BD = str(HELPERS / "bd") if (HELPERS / "bd").exists() else shutil.which("bd")


def without_helpers(path):
    """PATH with every Meridian Helpers folder removed, so only streams.py's own code can add one."""
    return os.pathsep.join(p for p in path.split(os.pathsep) if not p.rstrip("/").endswith("Contents/Helpers"))


@unittest.skipUnless(BD, "no bd: install Meridian.app or put the bd of scripts/helpers.sh on PATH")
class BlockedCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        version = subprocess.run([BD, "version"], capture_output=True, text=True).stdout.strip()
        print(f"\nbd used by agents and these tests: {BD} ({version})", file=sys.stderr)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.root = root
        self.path = os.pathsep.join([str(HELPERS), os.environ["PATH"]])
        self.env = dict(os.environ, HOME=str(root), BEADS_DIR=str(root / ".beads"), PATH=self.path)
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

    def app_bundle(self):
        """A copy of this tree laid out as build.sh lays out Meridian.app, with the installed bd as its helper."""
        contents = self.root / "Meridian.app" / "Contents"
        shutil.copytree(SOURCES, contents / "Resources", ignore=shutil.ignore_patterns("*.swift", "__pycache__"))
        (contents / "Helpers").mkdir()
        (contents / "Helpers" / "bd").symlink_to(BD)
        return contents

    def test_bridge_list_and_prompt_hook_flag_a_task_whose_prerequisite_closed(self):
        """The calls the app and Claude make, run as Bridge.run does: /usr/bin/python3 <bundle>/streams.py ARGS."""
        self.bd("update", self.parent, "--metadata", json.dumps({"folder": str(self.root), "provider": "claude"}))
        task, prerequisite = self.child("Nightly summary"), self.child("Quarantine PR")
        self.bd("dep", "add", task, prerequisite)
        self.block(task)
        self.bd("close", prerequisite, "--reason", "merged")
        env = dict(self.env, MERIDIAN_HOME=str(self.root), PATH=without_helpers(os.environ["PATH"]))
        for name in ("MERIDIAN_ISSUE", "MERIDIAN_TERMINAL", "BEADS_DIR"):
            env.pop(name, None)
        with patch.object(streams, "ROOT", self.root), streams.database() as db:
            for bot in ("manager", "reviewer"):
                streams.manager_store.set_setting(db, "bot_paused:" + bot, "1")
        contents = self.app_bundle()
        bridge = ["/usr/bin/python3", str(contents / "Resources" / "streams.py")]
        listed = subprocess.run(bridge + ["list"], env=env, capture_output=True, text=True)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        row = next(r for r in json.loads(listed.stdout) if r["id"] == self.parent)
        flagged = next(t for t in row["tasks"] if t["id"] == task)
        self.assertEqual((flagged["status"], flagged["prerequisitesClosed"]), ("blocked", [prerequisite]))
        event = json.dumps(dict(hook_event_name="UserPromptSubmit", session_id="sid", prompt="The PR merged"))
        hooked = subprocess.run(bridge + ["hook", self.parent, "sid"], env=env, input=event, capture_output=True, text=True)
        self.assertEqual(hooked.returncode, 0, hooked.stderr)
        context = json.loads(hooked.stdout.splitlines()[-1])["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"- {task} Nightly summary | Why: VPN is off", context)
        self.assertIn(f"Everything it waits on is closed ({prerequisite})", context)
        # The bundle's own streams.py put its Helpers first on PATH, so agents are told to use that bd.
        self.assertIn("Run your Beads commands with this prefix: BEADS_DIR=" + shlex.quote(str(self.root / ".beads"))
                      + " " + shlex.quote(str(contents / "Helpers" / "bd")) + "\n", context)

    def test_superseded_blocked_task_can_be_closed(self):
        task = self.child("Old capture")
        self.block(task)
        self.bd("close", task, "--reason", "Replaced by the recapture task")
        self.assertEqual(self.show(task)["status"], "closed")


if __name__ == "__main__":
    unittest.main()
