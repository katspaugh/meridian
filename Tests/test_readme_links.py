"""scripts/check-readme-links.py: README links must resolve in the commit, as they would on GitHub."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check-readme-links.py"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")


def check(folder):
    return subprocess.run([sys.executable, "-I", str(SCRIPT)], cwd=folder, capture_output=True, text=True)


class ReadmeLinksTest(unittest.TestCase):
    def test_repository_readme_links_resolve_in_head(self):
        result = check(REPO)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK  docs/images/workflow.png", result.stdout)

    def test_untracked_miscased_and_unknown_anchor_links_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "docs").mkdir()
            (root / "docs" / "a.md").write_text("# Top\n## Second part\n")
            (root / "docs" / "Img.png").write_bytes(b"x")
            (root / "README.md").write_text(
                "[a](docs/a.md#second-part) [b](docs/a.md#missing) [c](docs/img.png) [d](docs/untracked.png) "
                "[e](#top) [f](#nope) ![g](docs/Img.png) [h](https://example.com)\n# Top\n")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "README.md", "docs/a.md", "docs/Img.png"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-qm", "probe"], cwd=root, check=True, env=ENV)
            (root / "docs" / "untracked.png").write_bytes(b"x")
            result = check(root)
        self.assertEqual(result.returncode, 1)
        lines = result.stdout.splitlines()
        self.assertEqual(lines, ["OK  docs/a.md#second-part", "BAD docs/a.md#missing", "BAD docs/img.png",
                                 "BAD docs/untracked.png", "OK  #top", "BAD #nope", "OK  docs/Img.png",
                                 "4 broken in HEAD"])


if __name__ == "__main__":
    unittest.main()
