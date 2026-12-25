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
        with patch.dict(os.environ, PATH=str(self.root)), self.assertRaisesRegex(ValueError, "Install Meridian again"):
            core_client.call(self.root, "core", "version")


if __name__ == "__main__":
    unittest.main()
