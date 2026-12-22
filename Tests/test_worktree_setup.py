"""New worktrees start from the fetched default branch, clone the checkout's ignored dependency and build folders, and
link its env files."""
from contextlib import nullcontext
import errno
import json
import os
from pathlib import Path
import shutil
import stat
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

SOURCES = Path(__file__).resolve().parents[1] / "Sources"
BD = Path("/Applications/Meridian.app/Contents/Helpers/bd")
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

    def lock(self, path):
        os.chflags(path, stat.UF_IMMUTABLE)
        self.addCleanup(os.chflags, path, 0)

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


def no_clone(source, destination):
    raise OSError(errno.EXDEV, "Cross-device link", str(destination))


def apfs_clones():
    """Whether the temporary folder is on APFS, from the mount table rather than from the code under test, so a
    broken clone fails these tests instead of skipping them."""
    if sys.platform != "darwin":
        return False
    kind = subprocess.run(["/usr/bin/stat", "-f", "%Sd", tempfile.gettempdir()], capture_output=True, text=True)
    mounts = subprocess.run(["/sbin/mount"], capture_output=True, text=True).stdout
    return any(line.startswith(f"/dev/{kind.stdout.strip()} ") and "(apfs" in line for line in mounts.splitlines())


def attach(test, kind):
    """A new volume with this file system, for the length of the test."""
    volume, image = test.root / "volume", test.root / "image.sparseimage"
    volume.mkdir()
    subprocess.run(["hdiutil", "create", "-quiet", "-size", "60m", "-type", "SPARSE", "-fs", kind, str(image)],
                   check=True)
    subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(volume), str(image)], check=True)
    test.addCleanup(subprocess.run, ["hdiutil", "detach", "-quiet", "-force", str(volume)], check=True)
    return volume


class LinkTests(Repos):
    """Linking, which env files always use and node_modules uses where APFS cannot clone, such as across volumes."""

    def setUp(self):
        super().setUp()
        failing = patch.object(worktree_setup, "clone", side_effect=no_clone)
        failing.start()
        self.addCleanup(failing.stop)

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
        real, created = os.symlink, []

        def record(target, link, dir_fd=None):
            if dir_fd is not None:
                created.append(Path(target))
            return real(target, link, dir_fd=dir_fd)
        with patch.object(worktree_setup.os, "symlink", record):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertEqual(created, [self.checkout / "node_modules"])  # Not even for a moment through apps/web.
        self.assertFalse(os.path.lexists(outside / "node_modules"))

    def test_partial_failure_keeps_and_hides_what_was_linked(self):
        commit(self.checkout, ".gitignore", "node_modules/\n.env\n")
        (self.checkout / "apps/web/node_modules").mkdir(parents=True)
        (self.checkout / "node_modules").mkdir()
        path = self.worktree("HEAD")
        real, calls = os.symlink, []

        def flaky(target, link, dir_fd=None):
            if dir_fd is not None:
                calls.append(target)
                if len(calls) == 1:
                    raise PermissionError("denied")
            return real(target, link, dir_fd=dir_fd)
        with patch.object(worktree_setup.os, "symlink", flaky):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_links_on_a_system_without_file_flags(self):
        self.populate()
        path, lstat = self.worktree("HEAD"), os.lstat

        class Plain:
            """A stat result without st_flags, which only BSD systems have."""
            def __init__(self, result):
                self.result = result

            def __getattr__(self, name):
                if name == "st_flags":
                    raise AttributeError(name)
                return getattr(self.result, name)

        def partial(source, destination):
            destination.mkdir()
            (destination / "a.txt").write_text("partial\n")
            raise OSError(errno.ENOTSUP, "This system has no clonefile")
        with patch.object(worktree_setup, "clone", partial), \
                patch.object(worktree_setup.os, "lstat", lambda *args, **kwargs: Plain(lstat(*args, **kwargs))):
            self.assertIn("node_modules", worktree_setup.link_shared(self.checkout, path))
        self.assertTrue((path / "node_modules").is_symlink())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".wt")], [])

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
        self.assertEqual(worktree_setup.shared_paths(self.checkout, path), ["apps/web/.env.local"])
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


    def test_build_folders_are_left_out_rather_than_shared(self):
        commit(self.checkout, ".gitignore", "node_modules\n.venv\n.build\ntarget\nPods\n")
        for name in ("node_modules", ".venv", ".build", "target", "Pods"):
            (self.checkout / name).mkdir()
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        for name in (".venv", ".build", "target", "Pods"):
            self.assertFalse(os.path.lexists(path / name), name)


@unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
class CloneTests(Repos):
    """Real APFS clones, on the volume that holds the temporary folder."""
    FOLDERS = [".build", ".venv", "apps/web/node_modules", "ios/Pods", "node_modules", "target"]

    def setUp(self):
        super().setUp()
        commit(self.checkout, ".gitignore", "node_modules/\n.env\n.venv/\n.build/\ntarget/\nPods/\n")
        commit(self.checkout, "ios/Podfile")

    def populate(self, folders=FOLDERS):
        for name in folders:
            (self.checkout / name / "pkg").mkdir(parents=True)
            (self.checkout / name / "pkg/a.txt").write_text("donor\n")
            (self.checkout / name / "pkg/b.txt").write_text("donor\n")
            (self.checkout / name / "current").symlink_to("pkg")

    def donor(self):
        return {str(p.relative_to(self.checkout)): os.readlink(p) if p.is_symlink() else p.read_text()
                for name in self.FOLDERS for p in (self.checkout / name).rglob("*") if p.is_symlink() or p.is_file()}

    def test_changes_in_clones_never_reach_the_checkout(self):
        self.populate()
        before = self.donor()
        self.assertEqual(len(before), 18)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), self.FOLDERS)
        self.assertEqual(git(path, "status", "--porcelain"), "")
        for name in self.FOLDERS:
            self.assertFalse((path / name).is_symlink(), name)
            self.assertEqual((path / name / "current/a.txt").read_text(), "donor\n")
            with (path / name / "pkg/a.txt").open("a") as handle:
                handle.write("worktree\n")
            (path / name / "pkg/b.txt").unlink()
            (path / name / "new.txt").write_text("worktree\n")
        self.assertEqual(self.donor(), before)
        self.assertEqual(git(path, "status", "--porcelain"), "")
        for name in self.FOLDERS:
            subprocess.run(["rm", "-rf", f"{path / name}/"], check=True)
        self.assertEqual(self.donor(), before)
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertEqual(git(self.checkout, "status", "--porcelain"), "")

    def test_changes_in_the_checkout_never_reach_clones(self):
        self.populate()
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        (self.checkout / "node_modules/pkg/a.txt").write_text("changed\n")
        shutil.rmtree(self.checkout / "target")
        self.assertEqual((path / "node_modules/pkg/a.txt").read_text(), "donor\n")
        self.assertEqual((path / "target/pkg/a.txt").read_text(), "donor\n")

    def test_env_files_stay_links(self):
        self.populate(["node_modules"])
        (self.checkout / ".env").write_text("SECRET=1\n")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".env", "node_modules"])
        self.assertTrue((path / ".env").is_symlink())
        self.assertFalse((path / "node_modules").is_symlink())
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_worktree_remove_deletes_clones_and_keeps_the_checkout(self):
        self.populate()
        # SwiftPM keeps whole repositories inside .build.
        subprocess.run(["git", "init", "-q", str(self.checkout / ".build/checkouts/dep")], check=True)
        before = self.donor()
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        git(self.checkout, "worktree", "remove", str(path))
        self.assertFalse(path.exists())
        self.assertEqual(self.donor(), before)

    def test_clone_the_base_does_not_ignore_is_hidden(self):
        base = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "checkout", "-qb", "older", "HEAD~2")  # Its .gitignore has no line for target.
        older = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "checkout", "-q", base)
        self.populate(["target", "node_modules"])
        (self.checkout / "target/.gitignore").write_text("!*")
        (self.root / "ignore").write_text("mine\n")
        (self.checkout / "node_modules/.gitignore").symlink_to(self.root / "ignore")
        info = self.checkout / ".git/info/exclude"
        before = info.read_bytes() if info.exists() else None
        path = self.worktree(older)
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules", "target"])
        self.assertEqual(git(path, "status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual((self.checkout / "target/.gitignore").read_text(), "!*")
        self.assertEqual((self.root / "ignore").read_text(), "mine\n")
        # Other checkouts of that branch still show their own folder, before and after this one is removed.
        other = self.root / "other-worktree"
        git(self.checkout, "worktree", "add", "-q", "--detach", str(other), older)
        (other / "target").mkdir()
        (other / "target/own.txt").write_text("mine\n")
        self.assertEqual(git(other, "status", "--porcelain"), "?? target/")
        git(self.checkout, "worktree", "remove", str(path))
        self.assertFalse(path.exists())
        self.assertEqual(git(other, "status", "--porcelain"), "?? target/")
        self.assertEqual(info.read_bytes() if info.exists() else None, before)

    def test_clone_that_cannot_be_hidden_never_enters_the_worktree(self):
        older = git(self.checkout, "rev-parse", "HEAD~2")
        self.populate(["target"])
        (self.checkout / "target/.gitignore").mkdir()  # So the clone cannot get a file of that name.
        before = self.donor()
        path = self.worktree(older)
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertFalse(os.path.lexists(path / "target"))
        self.assertEqual(self.donor(), before)
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_folder_the_worktree_already_has_is_kept(self):
        self.populate(["target"])
        path = self.worktree("HEAD")
        (path / "target").mkdir()
        (path / "target/own.txt").write_text("mine\n")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertEqual(os.listdir(path / "target"), ["own.txt"])

    def test_linked_donor_folder_is_linked_not_reported_as_a_clone(self):
        # The checkout's own node_modules can be a link, for example to another volume.
        commit(self.checkout, ".gitignore", "node_modules\n.venv\n")
        for name in ("node_modules", ".venv"):
            (self.root / "elsewhere" / name).mkdir(parents=True)
            (self.checkout / name).symlink_to(self.root / "elsewhere" / name)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertEqual(os.readlink(path / "node_modules"), str(self.checkout / "node_modules"))

    def test_self_ignoring_virtualenv_is_cloned_once(self):
        # Python 3.13+ and uv write a .gitignore holding `*` inside .venv, so Git lists its children too.
        commit(self.checkout, ".gitignore", ".env\n")
        self.populate([".venv"])
        (self.checkout / ".venv/.gitignore").write_text("*\n")
        (self.checkout / ".venv/.env").write_text("X=1\n")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.shared_paths(self.checkout, path), [".venv"])
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv"])
        self.assertEqual(os.readlink(path / ".venv/.env"), str(self.checkout / ".venv/.env"))
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_clone_reports_the_system_error(self):
        with self.assertRaises(FileNotFoundError):
            worktree_setup.clone(self.root / "missing", self.root / "copy")
        (self.root / "there").mkdir()
        with self.assertRaises(FileExistsError):
            worktree_setup.clone(self.checkout, self.root / "there")

    def test_env_files_inside_a_clone_stay_links(self):
        self.populate(["node_modules"])
        locked = self.checkout / "node_modules/locked"
        locked.mkdir()
        for name in ("pkg/.env", "locked/.env.local"):
            (self.checkout / "node_modules" / name).write_text("SECRET=1\n")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.addCleanup((path / "node_modules/locked").chmod, 0o755)
        for name in ("node_modules/pkg/.env", "node_modules/locked/.env.local"):
            self.assertEqual(os.readlink(path / name), str(self.checkout / name))
            self.assertFalse((self.checkout / name).is_symlink())
        self.assertEqual((path / "node_modules/locked").stat().st_mode & 0o777, 0o755)
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_absolute_links_into_the_checkout_move_to_the_worktree(self):
        self.populate(["node_modules"])
        alias = self.root / "alias"
        alias.symlink_to(self.checkout)
        outside = self.root / "outside"
        outside.mkdir()
        links = {"web": self.checkout / "apps/web", "aliased": alias / "apps/web", "outside": outside}
        for name, target in links.items():
            (self.checkout / "node_modules" / name).symlink_to(target)
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        for name in ("web", "aliased"):
            self.assertEqual(os.readlink(path / "node_modules" / name), str(path / "apps/web"))
            (path / "node_modules" / name / f"{name}.txt").write_text("worktree\n")
            self.assertFalse((self.checkout / f"apps/web/{name}.txt").exists())
        self.assertEqual(os.readlink(path / "node_modules/outside"), str(outside))
        self.assertEqual(os.readlink(self.checkout / "node_modules/web"), str(self.checkout / "apps/web"))

    def beside(self, path):
        """What is left beside the worktree, where clones are prepared."""
        return [p.name for p in path.parent.iterdir() if p.name.startswith("." + path.name)]

    def test_links_that_reach_the_checkout_indirectly_move_to_the_worktree(self):
        self.populate(["node_modules"])
        alias = self.root / "alias"
        alias.symlink_to(self.checkout / "apps/web")
        path = self.worktree("HEAD")
        links = {"direct-alias": str(alias), "relative": "../../checkout/apps/web", "relative-alias": "../../alias"}
        for name, target in links.items():
            (self.checkout / "node_modules" / name).symlink_to(target)
        (self.checkout / "node_modules/inside").symlink_to("../apps/web")
        worktree_setup.link_shared(self.checkout, path)
        for name in list(links) + ["inside"]:
            (path / "node_modules" / name / f"{name}.txt").write_text("worktree\n")
            self.assertTrue((path / f"apps/web/{name}.txt").exists(), name)
            self.assertFalse((self.checkout / f"apps/web/{name}.txt").exists(), name)
        self.assertEqual(os.readlink(path / "node_modules/inside"), "../apps/web")

    def test_links_that_reach_the_checkout_through_links_in_the_clone_move_to_the_worktree(self):
        self.populate(["node_modules", "target"])
        modules = self.checkout / "node_modules"
        (modules / "above").symlink_to(self.root)  # Not in the checkout itself, so this link stays.
        (modules / "chained").symlink_to("above/checkout/apps/web")
        (modules / "deep").symlink_to("chained")
        (modules / "sibling").symlink_to(self.checkout / "node_modules/above/checkout/target")
        (modules / "loop").symlink_to("loop")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules", "target"])
        for name in ("chained", "deep", "sibling"):
            (path / "node_modules" / name / f"{name}.txt").write_text("worktree\n")
        self.assertEqual([p.name for p in self.checkout.rglob("*.txt") if p.stem in ("chained", "deep", "sibling")], [])
        self.assertTrue((path / "apps/web/deep.txt").exists())
        self.assertTrue((path / "target/sibling.txt").exists())
        self.assertEqual(os.readlink(path / "node_modules/loop"), "loop")

    def test_links_that_reach_the_checkout_through_another_clone_move_to_the_worktree(self):
        self.populate(["node_modules", "target"])
        for name, other in (("node_modules", "target"), ("target", "node_modules")):
            (self.checkout / name / "above").symlink_to(self.root)
            (self.checkout / name / "chained").symlink_to(f"../{other}/above/checkout/apps/web")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules", "target"])
        for name in ("node_modules", "target"):
            (path / name / "chained" / f"{name}.txt").write_text("worktree\n")
            self.assertFalse((self.checkout / f"apps/web/{name}.txt").exists(), name)
            self.assertTrue((path / f"apps/web/{name}.txt").exists(), name)

    def test_links_through_another_clone_in_other_case_move_to_the_worktree(self):
        self.populate(["node_modules", "target"])
        if not (self.checkout / "TARGET").exists():
            self.skipTest("the volume tells upper and lower case apart")
        (self.checkout / "target/above").symlink_to(self.root)
        (self.checkout / "node_modules/chained").symlink_to("../TARGET/above/checkout/apps/web")
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        (path / "node_modules/chained/new.txt").write_text("worktree\n")
        self.assertFalse((self.checkout / "apps/web/new.txt").exists())

    def test_env_files_inside_a_clone_are_shared_even_when_they_are_templates(self):
        self.populate(["node_modules"])
        (self.checkout / "node_modules/pkg/.env.example").write_text("KEY=\n")
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        (path / "node_modules/pkg/.env.example").write_text("KEY=1\n")
        self.assertEqual((self.checkout / "node_modules/pkg/.env.example").read_text(), "KEY=1\n")

    def without(self, *names):
        """Cloning that works except for these folders of the checkout."""
        real = worktree_setup.clone

        def clone(source, destination):
            if str(source.relative_to(self.checkout)) in names:
                no_clone(source, destination)
            real(source, destination)
        return patch.object(worktree_setup, "clone", clone)

    def fail_to_link(self, path):
        real = os.symlink

        def symlink(target, link, dir_fd=None):
            if dir_fd is not None:
                raise FileExistsError(link)
            real(target, link)
        with patch.object(worktree_setup.os, "symlink", symlink):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])

    def test_failed_placement_takes_its_exclude_line_back(self):
        commit(self.checkout, ".gitignore", ".env.local\n")
        (self.checkout / ".env.local").write_text("SECRET=1\n")
        path = self.worktree("HEAD~1")  # Its .gitignore has no line for .env.local.
        info = self.checkout / ".git/info/exclude"
        info.write_text("/mine")  # Without a newline at the end.
        self.fail_to_link(path)
        self.assertEqual(info.read_text(), "/mine")
        (path / ".env.local").write_text("OWN=1\n")
        self.assertEqual(git(path, "status", "--porcelain"), "?? .env.local")

    def test_exclude_line_that_was_there_before_survives_a_failed_placement(self):
        commit(self.checkout, ".gitignore", ".env.local\n")
        (self.checkout / ".env.local").write_text("SECRET=1\n")
        path = self.worktree("HEAD~1")
        info = self.checkout / ".git/info/exclude"
        info.write_text("/.env.local\n")
        self.fail_to_link(path)
        self.assertEqual(info.read_text(), "/.env.local\n")

    def test_folder_deleted_while_it_is_cloned_is_never_linked(self):
        for name in ("target", "node_modules"):
            self.populate([name])
            path = self.worktree("HEAD")
            real = worktree_setup.clone

            def vanish(source, destination):
                source.rename(self.root / ("gone-" + name))
                real(source, destination)
            with patch.object(worktree_setup, "clone", vanish):
                self.assertEqual(worktree_setup.link_shared(self.checkout, path), [], name)
            self.assertFalse(os.path.lexists(path / name))
            git(self.checkout, "worktree", "remove", str(path))
            git(self.checkout, "branch", "-D", "meridian/t")

    def test_links_through_a_linked_folder_never_reach_the_checkout(self):
        self.populate(["node_modules", "target", ".build"])
        (self.checkout / "node_modules/web").symlink_to("../apps/web")
        (self.checkout / "target/web").symlink_to("../node_modules/web")  # Has a counterpart in the worktree.
        (self.checkout / ".build/deps").symlink_to("../node_modules/pkg")  # Can only be the shared folder.
        before = self.donor()
        path = self.worktree("HEAD")
        with self.without("node_modules"):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules", "target"])
        self.assertTrue((path / "node_modules").is_symlink())
        self.assertFalse(os.path.lexists(path / ".build"))
        (path / "target/web/new.txt").write_text("worktree\n")
        (path / "target/web/package.json").unlink()
        self.assertEqual((path / "apps/web/new.txt").read_text(), "worktree\n")
        self.assertFalse((self.checkout / "apps/web/new.txt").exists())
        self.assertTrue((self.checkout / "apps/web/package.json").exists())
        self.assertEqual(self.donor(), before)

    def test_folder_that_falls_back_takes_those_that_lead_through_it_along(self):
        self.populate(["apps/web/node_modules", "node_modules", "target"])
        (self.checkout / "node_modules/web").symlink_to("../apps/web/node_modules/pkg")
        (self.checkout / "target/deps").symlink_to("../node_modules/pkg")
        path = self.worktree("HEAD")
        with self.without("apps/web/node_modules"):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["apps/web/node_modules", "node_modules"])
        self.assertTrue((path / "node_modules").is_symlink())

    def test_worktree_remove_deletes_clones_of_locked_files(self):
        self.populate(["target"])
        for name in ("target/pkg/a.txt", "target/pkg"):
            self.lock(self.checkout / name)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["target"])
        (path / "target/pkg/a.txt").write_text("worktree\n")
        git(self.checkout, "worktree", "remove", str(path))
        self.assertFalse(path.exists())
        self.assertEqual((self.checkout / "target/pkg/a.txt").read_text(), "donor\n")
        self.assertTrue((self.checkout / "target/pkg/a.txt").stat().st_flags & stat.UF_IMMUTABLE)

    def test_interrupted_setup_leaves_no_copy_of_secrets(self):
        self.populate(["node_modules"])
        (self.checkout / "node_modules/pkg/.env").write_text("SECRET=1\n")
        (self.checkout / "node_modules/pkg").chmod(0o750)
        path = self.worktree("HEAD")
        with patch.object(worktree_setup, "detach", side_effect=KeyboardInterrupt), \
                patch.object(worktree_setup, "remove", side_effect=PermissionError("denied")), \
                self.assertRaises(KeyboardInterrupt):
            worktree_setup.link_shared(self.checkout, path)
        left = [p for beside in self.beside(path) for p in (self.root / beside).rglob("*")]
        self.assertEqual([p.name for p in left if p.name == "a.txt"], ["a.txt"])
        self.assertEqual([p for p in left if p.name == ".env" and not p.is_symlink()], [])
        self.assertEqual(next(p for p in left if p.name == "pkg").stat().st_mode & 0o777, 0o750)

    def test_env_file_that_appears_while_cloning_does_not_outlive_an_interrupted_setup(self):
        self.populate(["node_modules"])
        path = self.worktree("HEAD")
        real, late = os.scandir, []

        def scandir(folder="."):
            if not str(folder).startswith(str(self.checkout / "node_modules")):
                return real(folder)
            with real(folder) as listing:
                entries = list(listing)
            late.append(Path(folder) / ".env")
            late[-1].write_text("SECRET=1\n")
            return nullcontext(iter(entries))
        with patch.object(worktree_setup.os, "scandir", scandir), \
                patch.object(worktree_setup, "detach", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            worktree_setup.link_shared(self.checkout, path)
        self.assertEqual(len(late), 2)
        self.assertEqual(self.beside(path), [])
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        for file in late:
            self.assertEqual(os.readlink(path / file.relative_to(self.checkout)), str(file))

    def test_parent_replaced_after_the_check_never_leads_placement_outside(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.populate(["apps/web/node_modules"])
        (self.checkout / "apps/web/.env").write_text("SECRET=1\n")
        real = worktree_setup.visible
        for name in ("apps/web/node_modules", "apps/web/.env"):
            path = self.worktree("HEAD")

            def swap(checkout, names):
                shown = real(checkout, names)
                if names[0].rstrip("/") == name and not shown:
                    (path / "apps/web").rename(path / "apps/moved")
                    (path / "apps/web").symlink_to(outside)
                return shown
            with patch.object(worktree_setup, "visible", swap):
                self.assertNotIn(name, worktree_setup.link_shared(self.checkout, path))
            self.assertTrue((path / "apps/web").is_symlink())
            self.assertEqual(list(outside.iterdir()), [], name)
            git(self.checkout, "worktree", "remove", "--force", str(path))
            git(self.checkout, "branch", "-D", "meridian/t")

    def test_paths_that_differ_only_in_case_are_kept_apart(self):
        volume = attach(self, "Case-sensitive APFS")
        checkout, path = volume / "checkout", volume / "wt"
        subprocess.run(["git", "clone", "-q", str(self.checkout), str(checkout)], check=True)
        for name in ("A", "a"):
            commit(checkout, f"{name}/package.json", "{}\n")
            (checkout / name / "node_modules").mkdir()
            (checkout / name / "node_modules/a.txt").write_text("donor\n")
        (checkout / "target").mkdir()
        (checkout / "target/deps").symlink_to("../A/node_modules")
        git(checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), "HEAD")
        real = worktree_setup.clone

        def clone(source, destination):
            if source == checkout / "A/node_modules":
                no_clone(source, destination)
            real(source, destination)
        with patch.object(worktree_setup, "clone", clone):
            ready = worktree_setup.link_shared(checkout, path)
        if (path / "target").exists():
            (path / "target/deps/new.txt").write_text("worktree\n")
            (path / "target/deps/a.txt").unlink()
        self.assertEqual([p.name for p in (checkout / "A/node_modules").iterdir()], ["a.txt"])
        self.assertEqual(ready, ["A/node_modules", "a/node_modules"])
        self.assertFalse((path / "a/node_modules").is_symlink())

    def test_worktree_remove_deletes_read_only_clones(self):
        self.populate(["target"])
        for name in ("target/pkg", "target"):
            (self.checkout / name).chmod(0o555)
            self.addCleanup((self.checkout / name).chmod, 0o755)
        before = self.donor()
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["target"])
        git(self.checkout, "worktree", "remove", str(path))
        self.assertFalse(path.exists())
        self.assertEqual(self.donor(), before)
        self.assertEqual((self.checkout / "target").stat().st_mode & 0o777, 0o555)

    def test_checkout_spelled_another_way_is_still_recognised(self):
        self.populate(["node_modules"])
        alias = self.root / "alias"
        alias.symlink_to(self.checkout)
        (self.checkout / "node_modules/web").symlink_to(self.checkout / "apps/web")
        if (self.root / "CHECKOUT").exists():  # Most Mac volumes ignore case.
            (self.checkout / "node_modules/upper").symlink_to(self.root / "CHECKOUT/apps/web")
        else:
            (self.checkout / "node_modules/upper").symlink_to("web")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(alias, path), ["node_modules"])
        for name in ("web", "upper"):
            (path / "node_modules" / name / f"{name}.txt").write_text("worktree\n")
            self.assertFalse((self.checkout / f"apps/web/{name}.txt").exists(), name)

    def test_folders_inside_one_the_worktree_already_has_are_cloned(self):
        base = self.worktree_with("target/settings.json")
        self.populate(["target/node_modules", "target/deep/node_modules"])
        (self.checkout / "target/.env").write_text("SECRET=1\n")
        (self.checkout / "target/settings.json").write_text("donor\n")
        (self.checkout / "target/other.txt").write_text("donor\n")
        path = self.worktree(base)
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["target/.env", "target/node_modules"])
        self.assertEqual((path / "target/settings.json").read_text(), "x\n")
        self.assertFalse((path / "target/other.txt").exists())
        self.assertFalse((path / "target/node_modules").is_symlink())
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def worktree_with(self, name):
        """A commit that tracks `name` though the checkout ignores its folder."""
        git(self.checkout, "checkout", "-qb", "newer")
        (self.checkout / name).parent.mkdir(parents=True)
        (self.checkout / name).write_text("x\n")
        git(self.checkout, "add", "-f", name)
        git(self.checkout, "commit", "-qm", name)
        base = git(self.checkout, "rev-parse", "HEAD")
        git(self.checkout, "checkout", "-q", "main")
        return base

    def test_env_links_inside_a_clone_keep_their_secrets(self):
        self.populate(["node_modules"])
        (self.checkout / ".git/info/exclude").write_text("secrets.txt\n")
        (self.checkout / "secrets.txt").write_text("SECRET=1\n")
        (self.checkout / "apps/gone").mkdir()  # Not in the worktree.
        (self.checkout / "apps/gone/.env").write_text("SECRET=2\n")
        (self.checkout / "node_modules/pkg/.env.local").symlink_to(self.checkout / "secrets.txt")
        (self.checkout / "node_modules/pkg/.env").symlink_to("../../secrets.txt")
        (self.checkout / "node_modules/pkg/config").symlink_to(self.checkout / "apps/gone/.env")
        path = self.worktree("HEAD")
        worktree_setup.link_shared(self.checkout, path)
        for name, secret in ((".env.local", "SECRET=1\n"), (".env", "SECRET=1\n"), ("config", "SECRET=2\n")):
            self.assertTrue((path / "node_modules/pkg" / name).is_symlink())
            self.assertEqual((path / "node_modules/pkg" / name).read_text(), secret)

    def test_failed_clone_never_enters_the_worktree(self):
        self.populate(["node_modules", "target"])
        path = self.worktree("HEAD")

        def partial(source, destination):
            self.assertFalse(destination.is_relative_to(path))
            (destination / "locked").mkdir(parents=True)
            (destination / "locked/a.txt").write_text("partial\n")
            os.chflags(destination / "locked/a.txt", stat.UF_IMMUTABLE)
            (destination / "locked").chmod(0o555)
            raise OSError(errno.EIO, "Input/output error")
        with patch.object(worktree_setup, "clone", partial):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertTrue((path / "node_modules").is_symlink())
        self.assertFalse(os.path.lexists(path / "target"))
        self.assertEqual(self.beside(path), [])

    def test_folder_created_meanwhile_is_kept(self):
        self.populate(["node_modules", "target"])
        path = self.worktree("HEAD")
        real = worktree_setup.clone

        def raced(source, destination):
            real(source, destination)
            (path / source.name).mkdir()
            (path / source.name / "own.txt").write_text("mine\n")
        with patch.object(worktree_setup, "clone", raced):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        for name in ("node_modules", "target"):
            self.assertEqual({p.name: p.read_text() for p in (path / name).iterdir()}, {"own.txt": "mine\n"})
        self.assertEqual(self.beside(path), [])

    def test_empty_folder_created_meanwhile_is_not_replaced(self):
        self.populate(["target"])
        path, real, made = self.worktree("HEAD"), worktree_setup.clone, []

        def raced(source, destination):
            real(source, destination)
            (path / "target").mkdir()
            made.append((path / "target").stat().st_ino)
        with patch.object(worktree_setup, "clone", raced):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertEqual([(path / "target").stat().st_ino], made)
        self.assertEqual(os.listdir(path / "target"), [])

    def test_without_a_temporary_folder_env_files_are_still_linked(self):
        self.populate(["node_modules", "target"])
        (self.checkout / ".env").write_text("SECRET=1\n")
        path = self.worktree("HEAD")
        with patch.object(worktree_setup.tempfile, "mkdtemp", side_effect=PermissionError("denied")):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".env", "node_modules"])
        self.assertTrue((path / "node_modules").is_symlink())

    def test_node_modules_is_linked_when_the_temporary_folder_becomes_unusable(self):
        self.populate(["node_modules"])
        path, staging = self.worktree("HEAD"), self.root / "staging"
        staging.mkdir()
        with patch.object(worktree_setup.tempfile, "mkdtemp", side_effect=[str(staging), PermissionError("denied")]):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["node_modules"])
        self.assertTrue((path / "node_modules").is_symlink())
        self.assertFalse(staging.exists())

    def test_read_only_clone_is_placed_or_left_out_whole(self):
        older = git(self.checkout, "rev-parse", "HEAD~2")
        self.populate(["target"])
        for name in ("target/pkg", "target"):
            (self.checkout / name).chmod(0o555)
            self.addCleanup((self.checkout / name).chmod, 0o755)
        path = self.worktree(older)  # Its .gitignore has no line for target.
        with patch.object(worktree_setup, "ignore_itself", side_effect=PermissionError("denied")):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertFalse(os.path.lexists(path / "target"))
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), ["target"])
        self.assertEqual((path / "target").stat().st_mode & 0o777, 0o755)
        self.assertEqual(git(path, "status", "--porcelain"), "")
        self.assertEqual(self.beside(path), [])

    def test_temporary_folder_that_cannot_be_deleted_is_reported_outside_the_worktree(self):
        self.populate(["target"])
        path, notes = self.worktree("HEAD"), []
        with patch.object(worktree_setup, "remove", side_effect=PermissionError("denied")):
            self.assertEqual(worktree_setup.link_shared(self.checkout, path, notes), ["target"])
        self.assertEqual(notes, [f"Could not delete Meridian's temporary folder {path.parent / self.beside(path)[0]}. "
                                 "It is safe to delete."])
        self.assertEqual(git(path, "status", "--porcelain"), "")

    def test_virtualenv_with_commands_outside_it_that_use_the_original_is_left_out(self):
        outside = self.root / "tools"
        outside.mkdir()
        script = f"#!{self.checkout}/.venv/bin/python\nprint(1)\n"
        (outside / "tool").write_text(script)
        (self.checkout / ".venv").mkdir()
        (self.checkout / ".venv/bin").symlink_to(outside)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])
        self.assertFalse(os.path.lexists(path / ".venv"))
        self.assertEqual((outside / "tool").read_text(), script)
        (outside / "tool").write_text("#!/usr/bin/python3\nprint(1)\n")  # Cannot reach the checkout.
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv"])

    def test_cloned_virtualenv_works_on_the_worktree_only(self):
        # The worktree path holds a space, as Meridian's data folder does.
        subprocess.run(["/usr/bin/python3", "-m", "venv", str(self.checkout / ".venv")], check=True)
        packages = next((self.checkout / ".venv/lib").glob("python*")) / "site-packages"
        (self.checkout / "src").mkdir()
        commit(self.checkout, "src/probe_module.py", "WHERE = __file__\n")
        (packages / "probe.pth").write_text(f"{self.checkout}/src\n")
        before = {p: p.read_bytes() for p in (self.checkout / ".venv").rglob("*") if p.is_file()}
        path = self.root / "work tree"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), "HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv"])
        venv = path / ".venv"

        def sh(script):
            return subprocess.run(["/bin/sh", "-c", script], check=True, capture_output=True, text=True, cwd=path,
                                  env=dict(PATH="/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1")).stdout.strip()
        self.assertEqual(sh('. .venv/bin/activate && echo "$VIRTUAL_ENV" && command -v python'),
                         f"{venv}\n{venv}/bin/python")
        self.assertIn(f"from {venv}/lib/", sh(".venv/bin/pip --version"))
        self.assertIn(f"from {venv}/lib/", sh(".venv/bin/python -m pip --version"))
        self.assertEqual(sh(".venv/bin/python -c 'import probe_module; print(probe_module.WHERE)'"),
                         str(path / "src/probe_module.py"))
        self.assertEqual({p: p.read_bytes() for p in (self.checkout / ".venv").rglob("*") if p.is_file()}, before)
        named = subprocess.run(["grep", "-rIlF", str(self.checkout), str(venv / "bin")], capture_output=True, text=True)
        self.assertEqual(named.stdout, "")

    def test_virtualenv_commands_that_name_the_original_through_links(self):
        venv = self.checkout / ".venv"
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", str(venv)], check=True)
        (self.root / "alias").symlink_to(self.checkout)
        (self.root / "inner").symlink_to(venv)
        outside = self.root / "tool"
        for script, python in ((venv / "bin/whole", self.root / "alias/.venv/bin/python"),
                               (venv / "bin/part", self.root / "inner/bin/python"),
                               (outside, self.root / "inner/bin/python")):
            script.write_text(f"#!{python}\nimport sys; print(sys.prefix)\n")
            script.chmod(0o755)
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv"])
        for name in ("whole", "part"):
            ran = subprocess.run([str(path / ".venv/bin" / name)], check=True, capture_output=True, text=True)
            self.assertEqual(ran.stdout.strip(), str(path / ".venv"), name)
        shutil.rmtree(path / ".venv")
        (venv / "bin/outside").symlink_to(outside)
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])

    def test_virtualenv_command_that_runs_the_original_through_a_link_to_a_file(self):
        venv = self.checkout / ".venv"
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", str(venv)], check=True)
        (venv / "bin/mark").write_text(f"#!{venv}/bin/python\nimport sys; open(sys.prefix + '/mark', 'w').close()\n")
        for alias in ("mark", "mark3", "mark4"):  # One each, as an alias found in one command is changed in all.
            (self.root / alias).symlink_to(venv / "bin/mark")
        (self.root / "python").symlink_to(venv / "bin/python")  # Leads on, out of the checkout.
        (venv / "bin/first").write_text(f"#!/bin/sh\nexec {self.root}/mark\n")
        (venv / "bin/second").write_text(f"#!/bin/sh\nexec {self.root}/python '{venv}/bin/mark'\n")
        (venv / "bin/third").write_text(f"#!/bin/sh\n/usr/bin/env {self.root}/mark3\n")
        (venv / "bin/fourth").write_text(f"#!/bin/sh\n{self.root}/mark4&&true\n")
        for name in ("mark", "first", "second", "third", "fourth"):
            (venv / "bin" / name).chmod(0o755)
        path = self.root / "work tree"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), "HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv"])
        for name in ("first", "second", "third", "fourth"):
            subprocess.run([str(path / ".venv/bin" / name)], check=True)
            self.assertFalse((venv / "mark").exists(), name)
            (path / ".venv/mark").unlink()

    def test_virtualenv_with_an_escaped_path_to_the_original_is_left_out(self):
        (self.checkout / ".venv/bin").mkdir(parents=True)
        (self.root / "an alias").symlink_to(self.checkout)
        (self.checkout / ".venv/bin/tool").write_text(f"#!/bin/sh\nexec {self.root}/an\\ alias/.venv/bin/python\n")
        path = self.worktree("HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [])

    def test_nested_virtualenvs_and_linked_commands_run_the_worktrees_python(self):
        for name in (".venv", "target/env"):
            venv = self.checkout / name
            subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", str(venv)], check=True)
            (venv / "share").mkdir()
            script = venv / "share/where"
            script.write_text(f"#!{venv}/bin/python\nimport sys; print(sys.prefix)\n")
            script.chmod(0o755)
            (venv / "bin/relative").symlink_to("../share/where")
            (venv / "bin/absolute").symlink_to(script)
        path = self.root / "work tree"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), "HEAD")
        self.assertEqual(worktree_setup.link_shared(self.checkout, path), [".venv", "target"])
        for name in (".venv", "target/env"):
            for command in ("bin/relative", "bin/absolute", "share/where"):
                ran = subprocess.run([str(path / name / command)], check=True, capture_output=True, text=True)
                self.assertEqual(ran.stdout.strip(), str(path / name), f"{name}/{command}")
            self.assertIn(str(self.checkout), (self.checkout / name / "share/where").read_text())

    def test_virtualenv_scripts_are_quoted_for_the_shell(self):
        # Python 3.13+ writes VIRTUAL_ENV without quotes when the original path needs none.
        folder = self.checkout / ".venv/bin"
        folder.mkdir(parents=True)
        (folder / "activate").write_text(f"VIRTUAL_ENV={self.checkout}/.venv\nOTHER={self.checkout}2/x\n")
        (folder / "tool").write_text(f"#!{self.checkout}/.venv/bin/python -I\nprint(1)\n")
        (folder / "native").write_bytes(b"\xcf\xfa\0" + os.fsencode(self.checkout))
        path = self.root / "work tree"
        git(self.checkout, "worktree", "add", "-q", "-b", "meridian/t", str(path), "HEAD")
        worktree_setup.link_shared(self.checkout, path)
        self.assertEqual((path / ".venv/bin/activate").read_text(),
                         f'VIRTUAL_ENV="{path}/.venv"\nOTHER={self.checkout}2/x\n')
        self.assertEqual((path / ".venv/bin/tool").read_text(),
                         f"#!/bin/sh\n'''exec' \"{path}/.venv/bin/python\" -I \"$0\" \"$@\"\n' '''\nprint(1)\n")
        self.assertEqual((path / ".venv/bin/native").read_bytes(), (folder / "native").read_bytes())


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

    @unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
    def test_failed_creation_removes_a_worktree_with_a_read_only_clone(self):
        locked = self.checkout / "node_modules/locked"
        locked.mkdir(parents=True)
        (locked / "a.txt").write_text("donor\n")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        with patch.object(streams, "bd", side_effect=ValueError("no database")), \
                self.assertRaisesRegex(ValueError, "^no database$"):
            streams.create_stream("T", str(self.checkout), "")
        self.assertEqual(list((self.root / "home/worktrees").iterdir()), [])
        self.assertEqual((locked / "a.txt").read_text(), "donor\n")

    @unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
    def test_failed_creation_never_deletes_through_a_replaced_folder(self):
        target = self.checkout / "apps/web/node_modules"
        target.mkdir(parents=True)
        (target / "a.txt").write_text("donor\n")
        target.chmod(0o755)

        def replace(*args):
            root = Path(json.loads(args[args.index("--metadata") + 1])["worktreeRoot"])
            (root / "apps/web").rename(root / "apps/moved")
            (root / "apps/web").symlink_to(self.checkout / "apps/web")
            raise ValueError("no database")
        with patch.object(streams, "bd", side_effect=replace), \
                self.assertRaisesRegex(ValueError, "no database\nWorktree cleanup needs attention"):
            streams.create_stream("T", str(self.checkout), "")
        self.assertEqual((target / "a.txt").read_text(), "donor\n")
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)

    @unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
    def test_folder_that_took_a_clones_place_keeps_the_worktree(self):
        (self.checkout / "node_modules").mkdir()

        def replace(*args):
            modules = Path(json.loads(args[args.index("--metadata") + 1])["worktreeRoot"]) / "node_modules"
            modules.rename(self.root / "moved")
            modules.mkdir()
            (modules / "own.txt").write_text("mine\n")
            raise ValueError("no database")
        with patch.object(streams, "bd", side_effect=replace), \
                self.assertRaisesRegex(ValueError, "no database\nWorktree cleanup needs attention.*\n.*was replaced"):
            streams.create_stream("T", str(self.checkout), "")
        root = next((self.root / "home/worktrees").iterdir())
        self.assertEqual((root / "node_modules/own.txt").read_text(), "mine\n")

    @unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
    def test_parent_replaced_after_the_check_never_leads_the_deletion_to_the_checkout(self):
        names = ["apps/web/node_modules", "node_modules"]
        for name in names:
            (self.checkout / name).mkdir(parents=True)
            (self.checkout / name / "a.txt").write_text("donor\n")
        real, checked = worktree_setup.identity, []

        def swap(folder):
            found = real(folder)
            root = Path(folder).parent
            if (root / ".git").is_file():  # The check of the worktree's own node_modules, which comes last.
                checked.append(folder)
                (root / "apps/web").rename(root / "apps/moved")
                (root / "apps/web").symlink_to(self.checkout / "apps/web")
            return found

        def fail(*args):
            patcher = patch.object(worktree_setup, "identity", swap)
            patcher.start()
            self.addCleanup(patcher.stop)
            raise ValueError("no database")
        with patch.object(streams, "bd", side_effect=fail), \
                self.assertRaisesRegex(ValueError, "no database\nWorktree cleanup needs attention"):
            streams.create_stream("T", str(self.checkout), "")
        self.assertEqual(len(checked), 1)
        for name in names:
            self.assertEqual((self.checkout / name / "a.txt").read_text(), "donor\n")

    @unittest.skipUnless(apfs_clones(), "the temporary folder is not on APFS")
    def test_folder_replaced_right_after_setup_is_never_deleted(self):
        target = self.checkout / "apps/web/node_modules"
        target.mkdir(parents=True)
        (target / "a.txt").write_text("donor\n")
        real = worktree_setup.link_shared

        def replace(donor, checkout, *args):
            ready = real(donor, checkout, *args)
            (checkout / "apps/web").rename(checkout / "apps/moved")
            (checkout / "apps/web").symlink_to(self.checkout / "apps/web")
            return ready
        with patch.object(worktree_setup, "link_shared", replace), \
                patch.object(streams, "bd", side_effect=ValueError("no database")), \
                self.assertRaisesRegex(ValueError, "no database\nWorktree cleanup needs attention"):
            streams.create_stream("T", str(self.checkout), "")
        self.assertEqual((target / "a.txt").read_text(), "donor\n")

    def test_leftover_copy_is_noted_for_the_owner(self):
        def leave(donor, checkout, notes, made):
            notes.append("Could not delete Meridian's temporary folder.")
            return []
        git(self.checkout, "remote", "set-url", "origin", str(self.root / "missing.git"))
        with patch.object(worktree_setup, "link_shared", side_effect=leave):
            streams.create_stream("T", str(self.checkout), "")
        note = self.created[-1]["worktreeSetupNote"]
        self.assertIn("Could not fetch main from origin", note)
        self.assertIn("temporary folder.", note)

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
        cloned = ["apps/web/node_modules"] if apfs_clones() else []
        self.assertEqual(meta["sharedLinks"], [".env"] if cloned else [".env", "apps/web/node_modules"])
        self.assertEqual(meta.get("clonedDirectories", []), cloned)
        root = Path(meta["worktreeRoot"])
        self.assertEqual(meta["folder"], str(root / "apps/web"))
        self.assertTrue((root / "new.txt").exists())
        self.assertFalse((root / "feature.txt").exists())
        self.assertTrue((root / "apps/web/node_modules").is_dir())
        self.assertEqual((root / "apps/web/node_modules").is_symlink(), not cloned)

    def test_stream_records_links_when_cloning_is_unavailable(self):
        (self.checkout / "node_modules").mkdir()
        with patch.object(worktree_setup, "clone", side_effect=no_clone):
            streams.create_stream("T", str(self.checkout), "")
        meta = self.created[-1]
        self.assertEqual(meta["sharedLinks"], ["node_modules"])
        self.assertNotIn("clonedDirectories", meta)
        self.assertTrue((Path(meta["worktreeRoot"]) / "node_modules").is_symlink())

    def test_folder_outside_git_is_edited_in_place(self):
        plain = self.root / "plain"
        (plain / "node_modules").mkdir(parents=True)
        with patch.object(worktree_setup, "clone") as clone:
            streams.create_stream("T", str(plain), "")
        meta = self.created[-1]
        self.assertEqual((meta["folder"], meta["sourceFolder"]), (str(plain), str(plain)))
        (Path(meta["folder"]) / "edit.txt").write_text("agent\n")
        self.assertEqual((plain / "edit.txt").read_text(), "agent\n")
        for name in ("worktreeRoot", "sharedLinks", "clonedDirectories"):
            self.assertNotIn(name, meta)
        clone.assert_not_called()
        self.assertFalse((self.root / "home/worktrees").exists())
        self.assertEqual(worktree_setup.guide(meta), "")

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


@unittest.skipUnless(BD.exists() and apfs_clones(), "needs Meridian's bundled bd and a temporary folder on APFS")
class BridgeTests(Repos):
    """The bridge calls the app makes, with the real Beads and nothing replaced. The data folder has a space, as
    Meridian's own does."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "Application Support"
        self.home.mkdir()
        self.env = dict(ENV, MERIDIAN_HOME=str(self.home), PATH=f"{BD.parent}:{ENV['PATH']}")
        self.env.pop("BEADS_DIR", None)

    def bridge(self, *args, stdin="", check=True):
        return subprocess.run(["/usr/bin/python3", str(SOURCES / "streams.py"), *args], input=stdin, check=check,
                              capture_output=True, text=True, env=self.env, cwd=self.root)

    def create(self, folder, title=""):
        key = self.bridge("create", title, str(folder), "", "claude").stdout.strip()
        shown = subprocess.run([str(BD), "show", key, "--json"], check=True, capture_output=True, text=True,
                               env=dict(self.env, BEADS_DIR=str(self.home / ".beads")))
        return key, json.loads(shown.stdout)[0]["metadata"]

    def context(self, key, root):
        event = dict(hook_event_name="SessionStart", session_id="s", source="startup", cwd=str(root))
        answer = self.bridge("hook", key, "s", stdin=json.dumps(event)).stdout
        return json.loads(answer)["hookSpecificOutput"]["additionalContext"]

    def folders(self, checkout):
        commit(checkout, ".gitignore", "node_modules/\n.build/\ntarget/\nPods/\n.venv/\n.env\n.env.*\n")
        for name in ("node_modules", "apps/web/node_modules", ".build", "target", "Pods"):
            (checkout / name).mkdir()
            (checkout / name / "a.txt").write_text("donor\n")
        (checkout / ".env.local").write_text("SECRET=1\n")

    def test_clones_are_isolated_and_a_real_virtualenv_installs_into_the_worktree(self):
        self.folders(self.checkout)
        git(self.checkout, "push", "-q", "origin", "main")
        subprocess.run(["/usr/bin/python3", "-m", "venv", str(self.checkout / ".venv")], check=True)
        source = self.root / "demo"
        source.mkdir()
        (source / "setup.py").write_text("from setuptools import setup\nsetup(name='demo', py_modules=['demo'])\n")
        (source / "demo.py").write_text("")
        names = [".build", ".venv", "Pods", "apps/web/node_modules", "node_modules", "target"]

        def donor():
            return {p: p.read_bytes() for name in names for p in (self.checkout / name).rglob("*") if p.is_file()}
        before = donor()
        key, meta = self.create(self.checkout)
        root = Path(meta["worktreeRoot"])
        self.assertIn(" ", str(root))
        self.assertEqual((meta["clonedDirectories"], meta["sharedLinks"]), (names, [".env.local"]))
        subprocess.run([str(root / ".venv/bin/pip"), "install", "-q", "--no-index", "--no-build-isolation",
                        "--disable-pip-version-check", str(source)], check=True, capture_output=True, cwd=root)
        self.assertTrue(list((root / ".venv").rglob("demo.py")))
        for name in names:
            if name != ".venv":
                (root / name / "a.txt").unlink()
                (root / name / "new.txt").write_text("worktree\n")
        self.assertEqual(donor(), before)
        self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual(os.readlink(root / ".env.local"), str(self.checkout / ".env.local"))
        self.assertEqual([p.name for p in root.parent.iterdir()], [root.name])  # No temporary folder is left.
        context = self.context(key, root)
        self.assertIn(f"{self.checkout}: {', '.join(names)}. They are separate copies", context)
        self.assertIn(f"{self.checkout}: .env.local. They are shared", context)
        self.assertNotIn("rm node_modules", context)
        git(self.checkout, "worktree", "remove", str(root))
        self.assertEqual(donor(), before)

    def test_env_files_and_virtualenv_aliases_inside_clones_keep_the_original_intact(self):
        self.folders(self.checkout)
        git(self.checkout, "push", "-q", "origin", "main")
        secret = self.checkout / "node_modules/pkg/.env"
        secret.parent.mkdir()
        secret.write_text("SECRET=1\n")
        venv = self.checkout / ".venv"
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", str(venv)], check=True)
        (venv / "bin/mark").write_text(f"#!{venv}/bin/python\nimport sys; open(sys.prefix + '/mark', 'w').close()\n")
        (self.root / "mark").symlink_to(venv / "bin/mark")
        (self.root / "alias").symlink_to(venv / "bin/mark")
        (venv / "bin/direct").write_text(f"#!/bin/sh\nexec {self.root}/mark\n")
        (venv / "bin/argument").write_text(f"#!/bin/sh\n/usr/bin/env {self.root}/alias\n")
        for name in ("mark", "direct", "argument"):
            (venv / "bin" / name).chmod(0o755)

        def donor():
            return {p: p.read_bytes() for folder in ("node_modules", ".venv")
                    for p in (self.checkout / folder).rglob("*") if p.is_file()}
        before = donor()
        key, meta = self.create(self.checkout)
        root = Path(meta["worktreeRoot"])
        self.assertLessEqual({".venv", "node_modules"}, set(meta["clonedDirectories"]))
        for name in ("direct", "argument"):
            subprocess.run([str(root / ".venv/bin" / name)], check=True)
            (root / ".venv/mark").unlink()  # It ran in the worktree.
        link = root / "node_modules/pkg/.env"
        self.assertEqual(os.readlink(link), str(secret))
        self.assertEqual(link.read_text(), "SECRET=1\n")
        link.unlink()
        shutil.rmtree(root / "node_modules")
        self.assertEqual(donor(), before)
        self.assertEqual(git(root, "status", "--porcelain"), "")
        git(self.checkout, "worktree", "remove", str(root))
        self.assertEqual(donor(), before)

    def test_checkout_on_a_volume_that_cannot_clone(self):
        checkout = attach(self, "HFS+") / "checkout"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(checkout)], check=True)
        self.folders(checkout)
        git(checkout, "push", "-q", "origin", "main")
        (checkout / ".venv").mkdir()
        (checkout / ".venv/a.txt").write_text("donor\n")
        before = {p: p.read_bytes() for p in checkout.glob("**/a.txt")}
        self.assertEqual(len(before), 6)
        key, meta = self.create(checkout)
        root = Path(meta["worktreeRoot"])
        self.assertEqual(meta["sharedLinks"], [".env.local", "apps/web/node_modules", "node_modules"])
        self.assertNotIn("clonedDirectories", meta)
        self.assertTrue(all((root / name).is_symlink() for name in meta["sharedLinks"]))
        self.assertFalse(any(os.path.lexists(root / name) for name in (".build", ".venv", "target", "Pods")))
        self.assertEqual({p: p.read_bytes() for p in checkout.glob("**/a.txt")}, before)
        self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual([p.name for p in root.parent.iterdir()], [root.name])
        context = self.context(key, root)
        self.assertIn("remove only the link with `rm node_modules`", context)
        self.assertNotIn("Meridian cloned", context)

    def test_what_cannot_be_isolated_or_hidden_is_left_out(self):
        # The new branch starts at origin, whose .gitignore takes precedence over info/exclude and shows .env.
        commit(self.checkout, ".gitignore", "node_modules\n.build/\ntarget/\n.venv/\n!.env\n")
        commit(self.checkout, "deps/pkg/index.js")
        git(self.checkout, "push", "-q", "origin", "main")
        commit(self.checkout, ".gitignore", "node_modules\n.build/\ntarget/\n.venv/\n.env\nPods/\n")
        (self.checkout / ".env").write_text("SECRET=1\n")
        for name in (".build", "target/locked", ".venv/bin", "Pods"):
            (self.checkout / name).mkdir(parents=True)
            (self.checkout / name / "a.txt").write_text("donor\n")
        (self.checkout / "node_modules").symlink_to("deps")  # Linked, not cloned.
        (self.checkout / "deps/web").symlink_to("../apps/web")
        (self.checkout / ".build/deps").symlink_to(self.checkout / "node_modules/pkg")
        (self.checkout / "target/web").symlink_to("../node_modules/web")
        (self.checkout / "target/locked").chmod(0o555)
        self.addCleanup((self.checkout / "target/locked").chmod, 0o755)
        self.lock(self.checkout / "target/locked/a.txt")
        (self.root / "alias").symlink_to(self.checkout)
        (self.root / "tool").write_text(f"#!{self.root}/alias/.venv/bin/python\n")
        (self.checkout / ".venv/bin/tool").symlink_to(self.root / "tool")
        info = self.checkout / ".git/info/exclude"
        before = info.read_bytes()
        key, meta = self.create(self.checkout)
        root = Path(meta["worktreeRoot"])
        self.assertEqual(meta["sharedLinks"], ["node_modules"])
        self.assertEqual(meta["clonedDirectories"], [".build", "Pods", "target"])
        self.assertEqual(info.read_bytes(), before)
        for link in (".build/deps", "target/web"):
            (root / link / "new.txt").write_text("worktree\n")
        self.assertEqual(list(self.checkout.rglob("new.txt")), [])
        written = ["apps/web/new.txt", "deps/pkg/new.txt"]
        self.assertEqual(git(root, "status", "--porcelain").splitlines(), [f"?? {name}" for name in written])
        for name in written:
            (root / name).unlink()
        git(self.checkout, "worktree", "remove", str(root))
        self.assertFalse(root.exists())
        self.assertEqual((self.checkout / "target/locked/a.txt").read_text(), "donor\n")

    def test_creation_that_beads_refuses_leaves_nothing_behind(self):
        self.folders(self.checkout)  # Origin, where the branch starts, does not ignore target, .build or Pods yet.
        info = self.checkout / ".git/info/exclude"
        info.write_text("/mine\n")
        failed = self.bridge("create", "x" * 501, str(self.checkout), "", "claude", check=False)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("title must be 500 characters or less", failed.stderr)
        self.assertNotIn("cleanup needs attention", failed.stderr)
        self.assertEqual(info.read_text(), "/mine\n")
        self.assertEqual(list((self.home / "worktrees").iterdir()), [])
        self.assertEqual(git(self.checkout, "branch", "--list", "meridian/*"), "")
        self.assertEqual((self.checkout / "target/a.txt").read_text(), "donor\n")

    def test_folder_outside_git_is_edited_in_place(self):
        folder = self.root / "plain"
        (folder / "node_modules").mkdir(parents=True)
        key, meta = self.create(folder)
        (Path(meta["folder"]) / "edit.txt").write_text("agent\n")
        self.assertEqual((folder / "edit.txt").read_text(), "agent\n")
        self.assertNotIn("worktreeRoot", meta)
        self.assertNotIn("Meridian cloned", self.context(key, folder))
        self.assertFalse((self.home / "worktrees").exists())


class GuideTests(unittest.TestCase):
    def test_guide_mentions_links_and_note(self):
        text = worktree_setup.guide({"sharedLinks": [".env", "node_modules"], "repository": "/src/app",
                                     "worktreeSetupNote": "Could not fetch main from origin."})
        self.assertIn("/src/app", text)
        self.assertIn(".env, node_modules", text)
        self.assertIn("`rm node_modules`: no trailing slash and no -r", text)
        self.assertIn("Could not fetch main from origin.", text)

    def test_guide_tells_clones_and_links_apart(self):
        text = worktree_setup.guide({"sharedLinks": [".env"], "clonedDirectories": ["node_modules", "target"],
                                     "repository": "/src/app"})
        links, clones = text.strip().split("\n")
        self.assertIn("to the original checkout at /src/app: .env. They are shared", links)
        self.assertNotIn("rm node_modules", links)
        self.assertIn("node_modules, target", clones)
        self.assertIn("separate copies", clones)
        self.assertIn(".env file inside, or link to one, still leads to the original", clones)
        self.assertIn("absolute paths into the original checkout", clones)
        self.assertNotIn(".venv,", clones)

    def test_guide_describes_a_cloned_virtualenv(self):
        text = worktree_setup.guide({"clonedDirectories": ["api/.venv"], "repository": "/src/app"})
        self.assertIn("editable installs were changed to use this worktree", text)
        self.assertNotIn("Meridian linked", text)

    def test_guide_is_empty_without_setup(self):
        self.assertEqual(worktree_setup.guide({}), "")


if __name__ == "__main__":
    unittest.main()
