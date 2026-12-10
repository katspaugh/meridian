"""The bundled bd and dtach win over any other copy on PATH."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
sys.path.insert(0, str(SOURCES))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams


def stub(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho {text}\n")
    path.chmod(0o755)


class HelpersPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_bundled_helpers_come_first_on_path(self):
        resources = self.root / "X.app/Contents/Resources"
        resources.mkdir(parents=True)
        for source in SOURCES.glob("*.py"):
            shutil.copy(source, resources)
        shutil.copy(SOURCES / "manager_role.md", resources)
        helpers = self.root / "X.app/Contents/Helpers"
        stub(helpers / "bd", "bundled")
        # A different bd that comes first on the incoming PATH, as a Homebrew install would.
        other = self.root / "other-bin"
        stub(other / "bd", "other")
        home = self.root / "home"
        home.mkdir()
        # A fresh interpreter: streams changes PATH once, when it is first imported.
        env = {"PATH": os.pathsep.join([str(other), "/opt/homebrew/bin", "/usr/bin", "/bin"]),
               "HOME": str(home), "MERIDIAN_HOME": str(self.root / "data")}
        probe = "import os, shutil, streams; print(shutil.which('bd')); print(os.environ['PATH'].split(':')[0])"
        result = subprocess.run([sys.executable, "-c", probe], cwd=resources, env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        which, first = result.stdout.split()
        self.assertEqual(Path(which).resolve(), (helpers / "bd").resolve())
        self.assertEqual(Path(first).resolve(), helpers.resolve())

    def test_checkout_without_bundle_has_no_helper_dir(self):
        self.assertIsNone(streams.helper_dir())

    def test_missing_dtach_message_has_no_brew_hint(self):
        folder = self.root / "worktree"
        folder.mkdir()
        issue = dict(id="mx-example", status="open", metadata=dict(folder=str(folder), provider="claude"))
        with patch.object(streams, "terminal_issue", return_value=(issue, "claude")), \
                patch.object(streams, "terminals", return_value=set()), \
                patch.object(streams, "legacy_sessions", return_value=set()), \
                patch.object(streams.shutil, "which", return_value=None), \
                patch.object(streams, "run") as run:
            with self.assertRaises(ValueError) as raised:
                streams.launch("mx-example")
        message = str(raised.exception)
        self.assertIn("Reinstall Meridian", message)
        self.assertNotIn("brew", message)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
