"""New worktrees start from the fetched default branch and link the checkout's ignored dependencies and env files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import worktree_setup

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                          env=ENV).stdout.strip()


def commit(folder, name, text="x\n"):
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(folder, "add", name)
    git(folder, "commit", "-qm", name)
    return git(folder, "rev-parse", "HEAD")


class Repos(unittest.TestCase):
    """A bare origin, the owner's checkout of it, and a second clone that pushes newer work."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.origin, self.checkout, self.other = self.root / "origin.git", self.root / "checkout", self.root / "other"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.checkout)], check=True)
        commit(self.checkout, ".gitignore", "node_modules\n.env\n.env.*\n!.env.example\n")
        commit(self.checkout, ".env.example", "KEY=\n")
        commit(self.checkout, "apps/web/package.json", "{}\n")
        git(self.checkout, "remote", "add", "origin", str(self.origin))
        git(self.checkout, "push", "-q", "-u", "origin", "main")
        git(self.checkout, "remote", "set-head", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.other)], check=True, capture_output=True)
        worktree_setup._refreshed.clear()  # Other suites may leave a fetch that no base consumed.
        self.addCleanup(worktree_setup._refreshed.clear)

    def advance_origin(self):
        tip = commit(self.other, "new.txt")
        git(self.other, "push", "-q", "origin", "main")
        return tip

    def worktree(self, base):
        path = self.root / "wt"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), base)
        return path


class BaseTests(Repos):
    def test_base_fetches_latest_default_branch(self):
        git(self.checkout, "checkout", "-qb", "feature")
        commit(self.checkout, "feature.txt")
        tip = self.advance_origin()
        self.assertEqual(worktree_setup.base(self.checkout), (tip, "origin/main", None))

    def test_base_finds_default_branch_without_origin_head(self):
        git(self.checkout, "remote", "set-head", "origin", "-d")
        tip = self.advance_origin()
        self.assertEqual(worktree_setup.base(self.checkout), (tip, "origin/main", None))

    def test_changed_remote_default_wins_over_remembered_origin_head(self):
        git(self.other, "checkout", "-qb", "develop")
        tip = commit(self.other, "develop.txt")
        git(self.other, "push", "-q", "origin", "develop")
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/develop")
        self.assertEqual(git(self.checkout, "symbolic-ref", "refs/remotes/origin/HEAD"), "refs/remotes/origin/main")
        self.assertEqual(worktree_setup.base(self.checkout), (tip, "origin/develop", None))

    def test_fetch_leaves_fetch_head_alone(self):
        worktree_setup.base(self.checkout)
        self.assertFalse((self.checkout / ".git/FETCH_HEAD").exists())

    def test_unreachable_origin_uses_last_fetched_ref(self):
        fetched = git(self.checkout, "rev-parse", "origin/main")
        self.advance_origin()
        git(self.checkout, "remote", "set-url", "origin", str(self.root / "missing.git"))
        found, ref, note = worktree_setup.base(self.checkout)
        self.assertEqual((found, ref), (fetched, "origin/main"))
        self.assertIn("Could not fetch main from origin", note)

    def test_no_origin_uses_head(self):
        git(self.checkout, "remote", "remove", "origin")
        head = commit(self.checkout, "local.txt")
        self.assertEqual(worktree_setup.base(self.checkout), (head, None, None))

    def test_unknown_default_branch_uses_head_with_note(self):
        git(self.checkout, "remote", "set-head", "origin", "-d")
        git(self.checkout, "remote", "set-url", "origin", str(self.root / "missing.git"))
        git(self.checkout, "update-ref", "-d", "refs/remotes/origin/main")
        head = git(self.checkout, "rev-parse", "HEAD")
        found, ref, note = worktree_setup.base(self.checkout)
        self.assertEqual((found, ref), (head, None))
        self.assertIn("default branch", note)

    def test_failed_default_branch_lookup_is_noted_even_when_the_fetch_works(self):
        tip = self.advance_origin()
        real = worktree_setup.git

        def slow_ls_remote(folder, *args, timeout=None):
            if args[0] == "ls-remote":
                raise subprocess.TimeoutExpired("git ls-remote", timeout)
            return real(folder, *args, timeout=timeout)
        with patch.object(worktree_setup, "git", slow_ls_remote):
            found, ref, note = worktree_setup.base(self.checkout)
        self.assertEqual((found, ref), (tip, "origin/main"))
        self.assertIn("Could not ask origin for its default branch", note)

    def test_lookup_and_fetch_share_one_network_budget(self):
        clock, timeouts, real = [1000.0], {}, worktree_setup.git

        def timed(folder, *args, timeout=None):
            if timeout is not None:
                timeouts[args[0]] = timeout
                clock[0] += 25 if args[0] == "ls-remote" else 0
            return real(folder, *args, timeout=timeout)
        with patch.object(worktree_setup, "git", timed), \
                patch.object(worktree_setup.time, "monotonic", lambda: clock[0]):
            worktree_setup.fetch_default(self.checkout)
        self.assertEqual(timeouts, {"ls-remote": 30, "fetch": 5})


class RefreshTests(Repos):
    def test_prefetched_base_does_not_touch_the_network(self):
        tip = self.advance_origin()
        worktree_setup.refresh(self.checkout / "apps/web")
        real = worktree_setup.git

        def offline(folder, *args, **kwargs):
            self.assertNotIn(args[0], ("fetch", "ls-remote"))
            return real(folder, *args, **kwargs)
        with patch.object(worktree_setup, "git", side_effect=offline):
            self.assertEqual(worktree_setup.base(self.checkout), (tip, "origin/main", None))
        self.assertEqual(worktree_setup._refreshed, {})

    def test_old_refresh_is_not_reused(self):
        worktree_setup.refresh(self.checkout)
        tip = self.advance_origin()
        with patch.object(worktree_setup.time, "monotonic", return_value=worktree_setup.time.monotonic() + 600):
            self.assertEqual(worktree_setup.base(self.checkout), (tip, "origin/main", None))

    def test_refresh_ignores_folders_outside_git(self):
        plain = self.root / "plain"
        plain.mkdir()
        worktree_setup.refresh(plain)
        worktree_setup.refresh(self.root / "missing")
        self.assertEqual(worktree_setup._refreshed, {})

    def test_create_action_fetches_before_taking_the_lock(self):
        events = []

        class Lock:
            def __enter__(self):
                events.append("lock")

            def __exit__(self, *exc):
                return False
        with patch.object(streams, "bridge_lock", side_effect=Lock), \
                patch.object(streams.worktree_setup, "refresh", side_effect=lambda f: events.append(("refresh", f))), \
                patch.object(streams, "create_action", side_effect=lambda args: events.append("create") or "mx-1"), \
                patch("builtins.print"):
            streams.main("create", "", str(self.checkout), "", "claude")
            streams.main("create", "Q", str(self.checkout), "", "claude", "--question", "--brief", "?")
        self.assertEqual(events, [("refresh", self.checkout), "lock", "create", "lock", "create"])


    def test_linear_and_github_issue_starts_fetch_before_the_lock(self):
        import linear_workstreams
        from unittest.mock import MagicMock
        events = []

        class Stop(Exception):
            pass

        def lock():
            events.append("lock")
            raise Stop
        bridge = MagicMock(bridge_lock=lock)
        with patch.object(linear_workstreams, "fetch", return_value={"id": "i"}), \
                patch.object(linear_workstreams.worktree_setup, "refresh",
                             side_effect=lambda f: events.append(("refresh", f))), self.assertRaises(Stop):
            linear_workstreams.command(bridge, "linear-start", ["ABC-1", str(self.checkout), "claude", "", "i", "0"],
                                       None)
        self.assertEqual(events, [("refresh", self.checkout), "lock"])

        events.clear()
        url = "https://github.com/o/r/issues/7"

        class Lock:
            def __enter__(self):
                events.append("lock")
                if events.count("lock") == 2:
                    raise Stop

            def __exit__(self, *exc):
                return False
        with patch.object(streams, "bridge_lock", side_effect=Lock), \
                patch.object(streams, "linked_stream", return_value=None), \
                patch.object(streams.worktree_setup, "refresh", side_effect=lambda f: events.append(("refresh", f))), \
                patch.object(streams.links, "command_output", return_value="origin"), \
                patch.object(streams.links, "repository", return_value="o/r"), \
                patch.object(streams, "run", return_value='{"title": "T", "body": ""}'):
            with self.assertRaises(Stop):
                streams.open_github_stream(url, str(self.checkout), "claude")
        # The first lock only looks for an existing stream; the fetch comes before the one that creates it.
        self.assertEqual(events, ["lock", ("refresh", self.checkout), "lock"])


class LinkTests(Repos):
    def populate(self):
        for folder in ("node_modules/pkg", "apps/web/node_modules/pkg", "apps/gone/node_modules"):
            (self.checkout / folder).mkdir(parents=True)
        (self.checkout / "node_modules/pkg/index.js").write_text("module.exports = 1\n")
        for name in (".env", "apps/web/.env.local", "apps/gone/.env"):
            (self.checkout / name).write_text("SECRET=1\n")

    def test_links_nested_ignored_paths(self):
        self.populate()
        path = self.worktree("HEAD")
        linked = worktree_setup.link_shared(self.checkout, path)
        self.assertEqual(linked, [".env", "apps/web/.env.local", "apps/web/node_modules", "node_modules"])
        for name in linked:
            self.assertTrue((path / name).is_symlink(), name)
            self.assertEqual(os.readlink(path / name), str(self.checkout / name))
        self.assertEqual((path / "node_modules/pkg/index.js").read_text(), "module.exports = 1\n")
        self.assertFalse((path / ".env.example").is_symlink())
        self.assertFalse((path / "apps/gone").exists())
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_existing_path_is_kept(self):
        self.populate()
        path = self.worktree("HEAD")
        (path / ".env").write_text("OWN=1\n")
        self.assertNotIn(".env", worktree_setup.link_shared(self.checkout, path))
        self.assertEqual((path / ".env").read_text(), "OWN=1\n")

    def test_link_hidden_when_pattern_needs_a_directory(self):
        commit(self.checkout, ".gitignore", "node_modules/\n.env\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["apps/web/node_modules"])
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertEqual(git(self.checkout, "status", "--porcelain"), "")
        # A second worktree does not add the same exclude line twice.
        second = self.root / "wt2"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t2", str(second), "HEAD")
        worktree_setup.link_shared(self.checkout, second)
        exclude = Path(git(self.checkout, "rev-parse", "--git-path", "info/exclude"))
        exclude = exclude if exclude.is_absolute() else self.checkout / exclude
        self.assertEqual(exclude.read_text().count("/apps/web/node_modules\n"), 1)

    def test_worktree_remove_keeps_donor_files(self):
        self.populate()
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        git(self.checkout, "worktree", "remove", str(path))
        self.assertFalse(path.exists())
        self.assertEqual((self.checkout / "node_modules/pkg/index.js").read_text(), "module.exports = 1\n")
        self.assertEqual((self.checkout / ".env").read_text(), "SECRET=1\n")

    def test_never_writes_through_a_tracked_symlink_outside_the_worktree(self):
        # The fresh base can differ from the donor: here `apps/web` is a real folder in the donor but a tracked
        # symlink to a folder outside the worktree at the base.
        outside = self.root / "outside"
        outside.mkdir()
        git(self.checkout, "checkout", "-qb", "linked")
        git(self.checkout, "rm", "-rq", "apps/web")
        (self.checkout / "apps").mkdir(exist_ok=True)
        (self.checkout / "apps/web").symlink_to(outside)
        git(self.checkout, "add", "apps/web")
        git(self.checkout, "commit", "-qm", "link apps/web")
        linked_base = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "checkout", "-q", "main")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        (self.checkout / "node_modules").mkdir()
        path = self.worktree(linked_base)
        real, created = Path.symlink_to, []

        def record(link, target, target_is_directory=False):
            created.append(link)
            return real(link, target, target_is_directory)
        with patch.object(Path, "symlink_to", record):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertEqual(created, [path / "node_modules"])  # Not even for a moment through apps/web.
        self.assertFalse(os.path.lexists(outside / "node_modules"))

    def test_partial_failure_keeps_and_hides_what_was_linked(self):
        commit(self.checkout, ".gitignore", "node_modules/\n.env\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        (self.checkout / "node_modules").mkdir()
        path = self.worktree("HEAD")
        real, calls = Path.symlink_to, []

        def flaky(link, target, target_is_directory=False):
            calls.append(link)
            if len(calls) == 1:
                raise PermissionError("denied")
            return real(link, target, target_is_directory)
        with patch.object(Path, "symlink_to", flaky):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_exclude_patterns_are_literal(self):
        commit(self.checkout, ".gitignore", "node_modules/\n")
        commit(self.checkout, "apps/[id]/page.js")
        commit(self.checkout, "apps/i/page.js")  # `[id]` as a glob would match `apps/i`, never `apps/[id]`.
        (self.checkout / "apps/[id]/node_modules").mkdir()
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["apps/[id]/node_modules"])
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_missing_exclude_path_removes_the_link_it_cannot_hide(self):
        commit(self.checkout, ".gitignore", "node_modules/\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        path = self.worktree("HEAD")
        real = worktree_setup.output
        with patch.object(worktree_setup, "output",
                          side_effect=lambda f, *a: None if "--git-path" in a else real(f, *a)):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertFalse(os.path.lexists(path / "apps/web/node_modules"))
        self.assertTrue((self.checkout / "apps/web/node_modules").is_dir())
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_unwritable_exclude_keeps_only_links_git_already_ignores(self):
        commit(self.checkout, ".gitignore", "node_modules/\n.env\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        (self.checkout / ".env").write_text("SECRET=1\n")
        exclude = Path(git(self.checkout, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        path = self.worktree("HEAD")
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.touch()
        exclude.chmod(0o444)  # Appending to it now fails.
        self.addCleanup(exclude.chmod, 0o644)
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".env"])
        self.assertTrue((path / ".env").is_symlink())
        self.assertFalse(os.path.lexists(path / "apps/web/node_modules"))
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_exclude_that_is_not_utf8_still_hides_links(self):
        commit(self.checkout, ".gitignore", "node_modules/\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        exclude = Path(git(self.checkout, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        exclude.write_bytes(b"# caf\xe9\n")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["apps/web/node_modules"])
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertTrue(exclude.read_bytes().startswith(b"# caf\xe9\n"))

    def test_discovery_failure_never_raises(self):
        path = self.worktree("HEAD")
        with patch.object(worktree_setup, "shared_paths", side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, "x")):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])

    def test_only_node_modules_folders_and_env_files_are_linked(self):
        commit(self.checkout, ".gitignore", "node_modules\n.env\n.env.*\n")
        (self.checkout / ".env").mkdir()  # A virtualenv folder named .env.
        (self.checkout / ".env/bin").mkdir()
        (self.checkout / "apps/web/node_modules").write_text("not a folder\n")
        (self.checkout / "apps/web/.env.local").write_text("SECRET=1\n")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["apps/web/.env.local"])
        self.assertFalse(os.path.lexists(path / ".env"))
        self.assertFalse(os.path.lexists(path / "apps/web/node_modules"))

    def test_names_an_exclude_line_cannot_hold_are_skipped(self):
        folder = "x\nnotes.txt\ny"  # Written raw, info/exclude would gain a `notes.txt` line.
        commit(self.checkout, ".gitignore", "node_modules/\n")
        commit(self.checkout, f"{folder}/package.json", "{}\n")
        (self.checkout / folder / "node_modules").mkdir()
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        (path / "notes.txt").write_text("mine\n")
        self.assertEqual(git(path, "status", "--porcelain"), "?? notes.txt")

    def test_finds_env_inside_a_wholly_ignored_folder_the_worktree_has(self):
        # The fresh base tracks config/app.json; the donor's older checkout does not, so Git lists its ignored
        # config/ as one entry.
        commit(self.checkout, ".gitignore", "node_modules\n.env\nconfig/\n")
        git(self.checkout, "checkout", "-qb", "newer")
        (self.checkout / "config").mkdir()
        (self.checkout / "config/app.json").write_text("{}\n")
        git(self.checkout, "add", "-f", "config/app.json")
        git(self.checkout, "commit", "-qm", "force-tracked config")
        newer = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "checkout", "-q", "main")
        (self.checkout / "config/deps/node_modules/pkg").mkdir(parents=True)
        (self.checkout / "config/.env").write_text("SECRET=1\n")
        (self.checkout / "config/.git").mkdir()  # Never walked into.
        (self.checkout / "config/.git/.env").write_text("X=1\n")
        self.assertIn("config/", git(self.checkout, "ls-files", "--others", "--ignored", "--exclude-standard",
                                     "--directory").splitlines())
        path = self.worktree(newer)
        self.assertEqual(worktree_setup.shared_paths(self.checkout, path), ["config/.env", "config/deps/node_modules"])
        self.assertEqual(worktree_setup.shared_paths(self.checkout), [])
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["config/.env"])
        self.assertEqual(os.readlink(path / "config/.env"), str(self.checkout / "config/.env"))

    def test_no_ignored_paths_links_nothing(self):
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])


class StreamTests(Repos):
    def setUp(self):
        super().setUp()
        self.created = []
        home = self.root / "home"
        home.mkdir()

        def bd(*args):
            self.created.append(json.loads(args[args.index("--metadata") + 1]))
            return "mx-%d" % len(self.created)
        for p in (patch.object(streams, "ROOT", home), patch.object(streams, "bd", side_effect=bd)):
            p.start()
            self.addCleanup(p.stop)

    def test_stream_starts_from_origin_and_links(self):
        git(self.checkout, "checkout", "-qb", "feature")
        commit(self.checkout, "feature.txt")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        (self.checkout / ".env").write_text("SECRET=1\n")
        tip = self.advance_origin()
        streams.create_stream("T", str(self.checkout / "apps/web"), "")
        meta = self.created[-1]
        self.assertEqual((meta["worktreeBase"], meta["worktreeBaseRef"]), (tip, "origin/main"))
        self.assertNotIn("worktreeSetupNote", meta)
        self.assertEqual(meta["sharedLinks"], [".env", "apps/web/node_modules"])
        root = Path(meta["worktreeRoot"])
        self.assertEqual(meta["folder"], str(root / "apps/web"))
        self.assertTrue((root / "new.txt").exists())
        self.assertFalse((root / "feature.txt").exists())
        self.assertTrue((root / "apps/web/node_modules").is_symlink())

    def test_start_commit_keeps_its_base(self):
        git(self.checkout, "checkout", "-qb", "feature")
        head = commit(self.checkout, "feature.txt")
        self.advance_origin()
        streams.create_stream("T", str(self.checkout), "", start_commit=head)
        meta = self.created[-1]
        self.assertEqual(meta["worktreeBase"], head)
        self.assertNotIn("worktreeBaseRef", meta)

    def test_subfolder_missing_on_origin(self):
        commit(self.checkout, "local/only.txt")
        with self.assertRaisesRegex(ValueError, "The selected subfolder is not on origin/main yet. "
                                                "Push it first or choose the repository root."):
            streams.create_stream("T", str(self.checkout / "local"), "")

    def test_fallback_note_is_stored(self):
        git(self.checkout, "remote", "set-url", "origin", str(self.root / "missing.git"))
        streams.create_stream("T", str(self.checkout), "")
        self.assertIn("Could not fetch main from origin", self.created[-1]["worktreeSetupNote"])


class GuideTests(unittest.TestCase):
    def test_guide_mentions_links_and_note(self):
        text = worktree_setup.guide({"sharedLinks": [".env", "node_modules"], "repository": "/src/app",
                                     "worktreeSetupNote": "Could not fetch main from origin."})
        self.assertIn("/src/app", text)
        self.assertIn(".env, node_modules", text)
        self.assertIn("`rm node_modules`: no trailing slash and no -r", text)
        self.assertIn("Could not fetch main from origin.", text)

    def test_guide_is_empty_without_setup(self):
        self.assertEqual(worktree_setup.guide({}), "")


if __name__ == "__main__":
    unittest.main()
