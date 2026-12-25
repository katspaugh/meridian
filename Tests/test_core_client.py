import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import core_binary
import core_client


def setUpModule():
    core_binary.build()


class CoreClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_a_command_answers(self):
        self.assertEqual(core_client.call(self.root, "core", "version"), {"call": 1})

    def test_an_unknown_command_says_so(self):
        for group, command in (("core", "nothing"), ("nothing", "version")):
            with self.assertRaisesRegex(ValueError, f"^meridian has no command {group} {command}.$"):
                core_client.call(self.root, group, command)

    def test_a_missing_binary_says_what_to_do(self):
        with patch.object(core_client, "program", return_value=self.root / "meridian"), \
                self.assertRaisesRegex(ValueError, "Install Meridian again"):
            core_client.call(self.root, "core", "version")

    def test_the_binary_is_never_another_versions(self):
        app = self.root / "Meridian.app/Contents"
        (app / "Resources").mkdir(parents=True)
        for file, expected in ((app / "Resources/core_client.py", app.resolve() / "Helpers/meridian"),
                               (core_binary.ROOT / "Sources/core_client.py", core_binary.ROOT / "core/target/debug/meridian")):
            with patch.object(core_client, "__file__", str(file)), patch.dict(os.environ):
                os.environ.pop("CARGO_TARGET_DIR", None)
                self.assertEqual(core_client.program(), expected)


if __name__ == "__main__":
    unittest.main()
