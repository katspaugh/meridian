import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_binary


class CoreBinaryTests(unittest.TestCase):
    """A build puts another file in the place of the binary, also when nothing changed, and for a moment there is none:
    scripts/probes/binary_watch.py."""
    def built(self, **variables):
        """The arguments of each cargo that `build` starts."""
        with patch.dict(os.environ, variables), patch.object(core_binary.shutil, "which", return_value="/cargo"), \
                patch.object(core_binary.subprocess, "run", return_value=Mock(returncode=0)) as run:
            if not variables:
                os.environ.pop("MERIDIAN_TESTS_BUILT", None)
            core_binary.build()
        return [call.args[0] for call in run.call_args_list]

    def test_a_module_that_runs_alone_builds_the_binary_and_the_examples(self):
        (command,) = self.built()
        self.assertEqual((command[:2], command[-2:]), (["/cargo", "build"], ["--bins", "--examples"]))

    def test_a_module_of_a_full_run_builds_nothing(self):
        self.assertEqual(self.built(MERIDIAN_TESTS_BUILT="1"), [])

    def test_without_cargo_it_is_an_error_on_ci_and_skipped_elsewhere(self):
        for ci, error in (("1", RuntimeError), ("", unittest.SkipTest)):
            with patch.dict(os.environ, CI=ci), patch.object(core_binary.shutil, "which", return_value=None), \
                    self.assertRaises(error):
                os.environ.pop("MERIDIAN_TESTS_BUILT", None)
                core_binary.build()

    def test_nothing_else_here_builds(self):
        """Each module says what it needs by calling `core_binary.build`, which knows whether that is there already."""
        others = [path.name for path in core_binary.ROOT.glob("Tests/*.py")
                  if path.name not in ("core_binary.py", Path(__file__).name) and '"--locked"' in path.read_text()]
        self.assertEqual(others, [])


if __name__ == "__main__":
    unittest.main()
