"""Turn checkpoints: hidden tree snapshots of real Git worktrees, reversible rewind, and forks."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import checkpoints
import core_binary
import codex_session
import core_binary
import manager_store
import opencode_session
import workstream_review


def setUpModule():
    core_binary.build()


ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")


def setUpModule():
    core_binary.build()


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                          env=ENV).stdout.strip()


class Beads:
    """An in-memory stand-in for the bd commands the bridge uses here."""

    def __init__(self):
        self.issues = []

    def __call__(self, *args):
        if args[0] == "create":
            option = lambda name: args[args.index(name) + 1] if name in args else ""
            issue = dict(id="mx-%d" % (len(self.issues) + 1), title=option("--title"), status="open",
                         metadata=json.loads(option("--metadata")), description=option("--description"),
                         created_at="2026-12-07T00:00:00Z")
            self.issues.append(issue)
            return json.dumps(issue) if "--json" in args else issue["id"]
        if args[0] == "show":
            return json.dumps([self.get(args[1])])
        if args[0] == "list":
            return "[]" if "--parent" in args else json.dumps(self.issues)
        raise AssertionError(args)

    def get(self, key):
        return next(i for i in self.issues if i["id"] == key)


class Case(unittest.TestCase):
    """One workstream in its own linked worktree of a real repository, with a bare origin."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.checkout = self.root / "home", self.root / "checkout"
        self.home.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.checkout)], check=True)
        (self.checkout / ".gitignore").write_text("*.log\nnode_modules\n.env\n")
        (self.checkout / "a.txt").write_text("one\n")
        (self.checkout / "sub").mkdir()
        (self.checkout / "sub/b.txt").write_text("b\n")
        git(self.checkout, "add", ".")
        git(self.checkout, "commit", "-qm", "init")
        self.beads, self.launched = Beads(), []
        self.live = {}
        for p in (patch.object(streams, "ROOT", self.home), patch.object(streams, "TERMINALS", self.home / "sockets"),
                  patch.object(streams, "bd", side_effect=self.beads),
                  patch.object(streams, "legacy_sessions", return_value=set())):
            p.start()
            self.addCleanup(p.stop)
        self.start_launch = patch.object(streams, "launch", side_effect=lambda key, created=None: self.launched.append(key))
        self.start_launch.start()
        self.addCleanup(patch.stopall)
        self.stream = streams.create_stream("Task", str(self.checkout), "", "claude", brief="Fix the bug.")
        self.meta = self.beads.get(self.stream)["metadata"]
        with streams.database() as db:
            streams.beads.remember_metadata(db, self.stream, self.meta)  # As its launch does.
        self.work = Path(self.meta["worktreeRoot"])

    def bridge(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            streams.main(*args)
        return json.loads(out.getvalue())

    def create(self, summary="turn"):
        return self.bridge("checkpoint-create", self.stream, summary)

    def rewind(self, seq):
        return self.bridge("checkpoint-rewind", self.stream, str(seq))

    def rows(self):
        return self.bridge("checkpoint-list", self.stream)

    def files(self, root=None):
        root = root or self.work
        return {p.relative_to(root).as_posix(): os.readlink(p) if p.is_symlink() else p.read_text()
                for p in root.rglob("*") if (p.is_symlink() or p.is_file()) and p.name != ".git"}

    def activity(self, state, key=None, provider="claude", session="s", transcript=None, live=True):
        key = key or self.stream
        with streams.database() as db:
            db.execute("INSERT OR REPLACE INTO workstream_terminals VALUES (?,?,?,?)", (key, self.stream, provider, "T"))
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,'',?)", (key, session, state, transcript))
        if live and key not in self.live:
            daemon = self.live[key] = socket.socket(socket.AF_UNIX)
            self.addCleanup(daemon.close)
            daemon.bind(str(streams.terminal_directory() / key))
            daemon.listen()


class CaptureTests(Case):
    def test_snapshot_holds_tracked_changes_and_untracked_files_but_not_ignored_ones(self):
        (self.work / "a.txt").write_text("two\n")
        (self.work / "sub/b.txt").unlink()
        (self.work / "new file.txt").write_text("new\n")
        (self.work / "debug.log").write_text("ignored\n")
        row = self.create()
        ref = f"refs/meridian/checkpoints/{self.stream}/{row['seq']}"
        self.assertEqual(git(self.work, "cat-file", "-t", ref), "tree")
        self.assertEqual(git(self.work, "ls-tree", "-r", "--name-only", ref).splitlines(),
                         [".gitignore", "a.txt", "new file.txt"])
        self.assertEqual(git(self.work, "show", ref + ":a.txt"), "two")

    def test_snapshot_leaves_index_staging_and_history_alone(self):
        (self.work / "a.txt").write_text("staged\n")
        git(self.work, "add", "a.txt")
        (self.work / "a.txt").write_text("unstaged\n")
        (self.work / "new.txt").write_text("new\n")
        index = Path(git(self.work, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        observe = lambda: (index.read_bytes(), index.stat().st_mtime_ns, git(self.work, "rev-parse", "HEAD"),
                           git(self.work, "log", "--all", "--format=%H"), git(self.work, "for-each-ref", "refs/heads"),
                           git(self.work, "reflog"), git(self.work, "stash", "list"))
        before = observe()
        self.create()
        self.assertEqual(observe(), before)
        self.assertEqual(git(self.work, "status", "--porcelain").splitlines(), ["MM a.txt", "?? new.txt"])

    def test_repository_hooks_and_inherited_git_variables_do_not_reach_the_snapshot(self):
        hooks = self.checkout / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("post-index-change", "reference-transaction"):
            (hooks / name).write_text(f"#!/bin/sh\ntouch '{self.root}/ran'\n")
            (hooks / name).chmod(0o755)
        (self.work / "new.txt").write_text("new\n")
        with patch.dict(os.environ, GIT_DIR=str(self.root / "wrong"), GIT_INDEX_FILE=str(self.root / "wrong-index")):
            row = self.create()
        self.assertFalse((self.root / "ran").exists())
        self.assertEqual(git(self.work, "show", f"refs/meridian/checkpoints/{self.stream}/{row['seq']}:new.txt"), "new")

    def test_unchanged_working_tree_adds_no_checkpoint(self):
        first, again = self.create("one"), self.create("two")
        self.assertEqual((first["created"], again["created"]), (True, False))
        self.assertEqual(again["seq"], first["seq"])
        # Staging and committing the same files is not a change to them.
        (self.work / "new.txt").write_text("new\n")
        self.assertEqual(self.create()["seq"], 2)
        git(self.work, "add", ".")
        git(self.work, "commit", "-qm", "work")
        self.assertFalse(self.create()["created"])
        self.assertEqual(len(git(self.work, "for-each-ref", "refs/meridian").splitlines()), 2)

    def test_list_is_newest_first_with_summary_and_time(self):
        self.create("Added the parser.\n\nDetails")
        (self.work / "a.txt").write_text("two\n")
        self.create("\n## Fixed **it**\n<!-- meridian-review\nRequest: x\n-->")
        rows = self.rows()
        self.assertEqual([(r["seq"], r["summary"]) for r in rows], [(2, "Fixed **it**"), (1, "Added the parser.")])
        self.assertGreaterEqual(rows[0]["time"], rows[1]["time"])

    def test_simultaneous_captures_get_one_checkpoint_per_state(self):
        (self.work / "a.txt").write_text("two\n")
        errors = []

        def capture():
            try:
                checkpoints.command(streams, "checkpoint-create", [self.stream])
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=capture) for _ in range(5)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual([r["seq"] for r in self.rows()], [1])

    def test_only_git_workstreams_have_checkpoints(self):
        plain = self.root / "plain"
        plain.mkdir()
        folder = streams.create_stream("Folder", str(plain), "", "claude")
        question = streams.create_stream("Question", str(self.checkout), "", "claude", kind="question")
        for key in (folder, question):
            with self.assertRaisesRegex(ValueError, "own Git worktree"):
                self.bridge("checkpoint-create", key)
            checkpoints.boundary(streams, key, "turn")
            self.assertEqual(self.bridge("checkpoint-list", key), [])


class RewindTests(Case):
    def test_rewind_restores_files_and_is_itself_reversible(self):
        (self.work / "keep.txt").write_text("keep\n")
        good = self.create("good")["seq"]
        before = self.files()
        (self.work / "a.txt").write_text("bad\n")
        (self.work / "sub/b.txt").unlink()
        (self.work / "keep.txt").unlink()
        (self.work / "junk/deep").mkdir(parents=True)
        (self.work / "junk/deep/x").write_text("junk\n")
        after = self.files()
        result = self.rewind(good)
        self.assertEqual(self.files(), before)
        self.assertFalse((self.work / "junk").exists())
        safety = next(r for r in self.rows() if r["seq"] == result["safety"])
        self.assertEqual((result["restored"], safety["kind"]), (good, "safety"))
        self.rewind(result["safety"])
        self.assertEqual(self.files(), after)
        # Going back and forth between recorded states adds nothing.
        self.assertEqual(len(self.rows()), 2)

    def test_rewind_keeps_commits_staging_and_ignored_files(self):
        good = self.create()["seq"]
        (self.work / "a.txt").write_text("committed\n")
        git(self.work, "commit", "-qam", "agent commit")
        (self.work / "a.txt").write_text("staged\n")
        git(self.work, "add", "a.txt")
        (self.work / "debug.log").write_text("ignored\n")
        head, index = git(self.work, "rev-parse", "HEAD"), git(self.work, "ls-files", "-s")
        self.rewind(good)
        self.assertEqual((self.work / "a.txt").read_text(), "one\n")
        self.assertEqual((git(self.work, "rev-parse", "HEAD"), git(self.work, "ls-files", "-s")), (head, index))
        self.assertEqual((self.work / "debug.log").read_text(), "ignored\n")

    def test_no_op_turn_after_a_rewind_adds_no_checkpoint(self):
        good = self.create()["seq"]
        (self.work / "a.txt").write_text("bad\n")
        self.rewind(good)
        self.assertFalse(self.create()["created"])

    def test_rewind_handles_modes_symlinks_and_file_folder_swaps(self):
        (self.work / "run.sh").write_text("#!/bin/sh\n")
        (self.work / "run.sh").chmod(0o755)
        (self.work / "link").symlink_to("a.txt")
        good = self.create()["seq"]
        before = self.files()
        (self.work / "run.sh").chmod(0o644)
        (self.work / "link").unlink()
        (self.work / "link").write_text("file\n")
        (self.work / "a.txt").unlink()
        (self.work / "a.txt").mkdir()
        (self.work / "a.txt/inner").write_text("inner\n")
        self.rewind(good)
        self.assertEqual(self.files(), before)
        self.assertTrue((self.work / "link").is_symlink())
        self.assertTrue(os.access(self.work / "run.sh", os.X_OK))

    def test_a_file_the_turn_started_ignoring_is_saved_and_restored(self):
        (self.work / "data.csv").write_text("good\n")
        good = self.create()["seq"]
        (self.work / ".gitignore").write_text("*.log\nnode_modules\n.env\n*.csv\n")
        (self.work / "data.csv").write_text("bad\n")
        safety = self.rewind(good)["safety"]
        self.assertEqual((self.work / "data.csv").read_text(), "good\n")
        self.rewind(safety)
        self.assertEqual((self.work / "data.csv").read_text(), "bad\n")

    def test_files_ignored_again_by_the_rewind_stay(self):
        good = self.create()["seq"]
        (self.work / ".env").write_text("KEY=1\n")
        (self.work / ".gitignore").unlink()  # The bad turn makes the env file look like a new file.
        self.rewind(good)
        self.assertEqual((self.work / ".env").read_text(), "KEY=1\n")

    def test_a_link_in_the_place_of_a_folder_comes_back(self):
        (self.work / "link").symlink_to("sub")
        good = self.create()["seq"]
        before = self.files()
        (self.work / "link").unlink()
        (self.work / "link").mkdir()
        (self.work / "link/inner").write_text("inner\n")
        safety = self.rewind(good)["safety"]
        self.assertEqual(self.files(), before)
        self.rewind(safety)
        self.assertEqual((self.work / "link/inner").read_text(), "inner\n")

    def test_an_ignored_file_in_the_place_of_a_folder_is_saved(self):
        (self.work / "data").mkdir()
        (self.work / "data/part.txt").write_text("part\n")
        good = self.create()["seq"]
        (self.work / "data/part.txt").unlink()
        (self.work / "data").rmdir()
        (self.work / "data").write_text("results\n")
        (self.work / ".gitignore").write_text("*.log\ndata\n")
        before = self.files()
        safety = self.rewind(good)["safety"]
        self.assertEqual((self.work / "data/part.txt").read_text(), "part\n")
        self.rewind(safety)
        self.assertEqual(self.files(), before)

    def folder_of_ignored_files_in_the_place_of_a_file(self):
        (self.work / "data").write_text("one file\n")
        good = self.create()["seq"]
        (self.work / "data").unlink()
        (self.work / "data/deep").mkdir(parents=True)
        (self.work / "data/deep/results.txt").write_text("ignored\n")
        (self.work / "data/link").symlink_to("deep")
        (self.work / ".gitignore").write_text("*.log\ndata\n")
        return good, self.files()

    def test_a_folder_of_ignored_files_in_the_place_of_a_file_is_saved(self):
        good, before = self.folder_of_ignored_files_in_the_place_of_a_file()
        safety = self.rewind(good)["safety"]
        self.assertEqual((self.work / "data").read_text(), "one file\n")
        self.rewind(safety)
        self.assertEqual(self.files(), before)

    def test_a_repository_inside_that_is_ignored_since_stays(self):
        inner = self.work / "vendor"
        inner.mkdir()
        git(inner, "init", "-q")
        (inner / "code.txt").write_text("code\n")
        git(inner, "add", ".")
        git(inner, "commit", "-qm", "inner")
        good = self.create()["seq"]
        (self.work / ".gitignore").write_text("*.log\nvendor\n")
        (self.work / "a.txt").write_text("bad\n")
        self.rewind(good)
        self.assertEqual((self.work / "a.txt").read_text(), "one\n")
        self.assertEqual((inner / "code.txt").read_text(), "code\n")
        self.assertEqual(git(inner, "log", "--format=%s"), "inner")

    def test_rewind_refuses_to_replace_a_folder_with_a_repository_in_it(self):
        good, _ = self.folder_of_ignored_files_in_the_place_of_a_file()
        git(self.work / "data/deep", "init", "-q")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "^The folder data/deep is a Git repository"):
            self.rewind(good)
        self.assertEqual(self.files(), before)
        self.assertEqual([row["seq"] for row in self.rows()], [good])

    def test_rewind_refuses_while_an_agent_works(self):
        good = self.create()["seq"]
        (self.work / "a.txt").write_text("in progress\n")
        self.activity("Working", key="term-2", provider="codex")
        with self.assertRaisesRegex(ValueError, "still working"):
            self.rewind(good)
        self.assertEqual((self.work / "a.txt").read_text(), "in progress\n")
        self.live["term-2"].close()  # The terminal died without reporting the end of its turn.
        self.rewind(good)

    def test_rewind_refuses_when_an_agent_starts_while_it_waits(self):
        good = self.create()["seq"]
        (self.work / "a.txt").write_text("in progress\n")
        asked, call = threading.Event(), checkpoints.core_client.call

        def ask(*args, **arguments):
            asked.set()
            return call(*args, **arguments)
        path = Path(git(self.work, "rev-parse", "--absolute-git-dir")) / "meridian-checkpoints.lock"
        with ThreadPoolExecutor() as pool, patch.object(checkpoints.core_client, "call", side_effect=ask):
            with path.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                rewind = pool.submit(checkpoints.command, streams, "checkpoint-rewind", [self.stream, str(good)])
                self.assertTrue(asked.wait(30))
                self.activity("Working", key="term-2", provider="codex")
            with self.assertRaisesRegex(ValueError, "still working"):
                rewind.result(60)
        self.assertEqual((self.work / "a.txt").read_text(), "in progress\n")
        self.assertEqual([row["seq"] for row in self.rows()], [good])

    def test_rewind_allows_an_interrupted_claude_turn(self):
        # Claude Code runs no hook when the owner presses Esc, so the terminal still says Working.
        good = self.create()["seq"]
        transcript = self.root / "t.jsonl"
        transcript.write_text(json.dumps(dict(type="user", message=dict(role="user", content=[
            dict(type="text", text="[Request interrupted by user]")]))) + "\n")
        self.activity("Working", transcript=str(transcript))
        self.rewind(good)
        with transcript.open("a") as file:
            file.write(json.dumps(dict(type="user", message=dict(role="user", content="Go on"))) + "\n")
        with self.assertRaisesRegex(ValueError, "still working"):
            self.rewind(good)

    def test_rewind_refuses_unknown_checkpoints_and_completed_workstreams(self):
        self.create()
        with self.assertRaisesRegex(ValueError, "no checkpoint 9"):
            self.rewind(9)
        self.beads.get(self.stream)["status"] = "closed"
        with self.assertRaisesRegex(ValueError, "Reopen"):
            self.rewind(1)

    def test_nothing_changes_when_the_safety_checkpoint_fails(self):
        good = self.create()["seq"]
        (self.work / "a.txt").write_text("bad\n")
        with streams.database() as db:
            db.execute("CREATE TRIGGER full BEFORE INSERT ON checkpoints BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        with self.assertRaisesRegex(ValueError, "disk full"):
            self.rewind(good)
        self.assertEqual((self.work / "a.txt").read_text(), "bad\n")


class ForkTests(Case):
    def fork(self, seq, provider="codex", start=False):
        return self.bridge(*(["start"] if start else []), "checkpoint-fork", self.stream, str(seq), provider)

    def test_fork_starts_a_workstream_with_the_checkpoint_applied(self):
        (self.work / "done.txt").write_text("done\n")
        git(self.work, "add", ".")
        git(self.work, "commit", "-qm", "first part")
        head = git(self.work, "rev-parse", "HEAD")
        (self.work / "a.txt").write_text("draft\n")
        (self.work / "sub/b.txt").unlink()
        (self.work / "new.txt").write_text("new\n")
        seq = self.create("Half way")["seq"]
        wanted = self.files()
        (self.work / "a.txt").write_text("later\n")
        git(self.work, "commit", "-qam", "later")
        source = self.files()
        key = self.fork(seq, start=True)["id"]
        issue = self.beads.get(key)
        fork = Path(issue["metadata"]["worktreeRoot"])
        self.assertNotEqual(fork, self.work)
        self.assertEqual(self.files(fork), wanted)
        self.assertEqual(git(fork, "rev-parse", "HEAD"), head)
        self.assertEqual(git(fork, "diff", "--cached", "--name-only"), "")
        self.assertEqual(issue["metadata"]["provider"], "codex")
        self.assertEqual(issue["metadata"]["forkedFrom"], f"{self.stream}#{seq}")
        self.assertIn("Fix the bug.", issue["description"])
        self.assertIn("Half way", issue["description"])
        self.assertEqual(self.launched, [key])
        self.assertEqual(self.files(), source)

    def test_fork_is_reviewed_against_where_the_source_started(self):
        (self.work / "done.txt").write_text("done\n")
        git(self.work, "add", ".")
        git(self.work, "commit", "-qm", "first part")
        key = self.fork(self.create()["seq"])["id"]
        _, diff = workstream_review.snapshot(self.beads.get(key)["metadata"], [])
        self.assertIn("+done", diff)

    def test_every_agent_can_take_a_fork(self):
        seq = self.create()["seq"]
        for provider in ("claude", "codex", "opencode", "agy"):
            key = self.fork(seq, provider)["id"]
            self.assertEqual(self.beads.get(key)["metadata"]["provider"], provider)
        with self.assertRaisesRegex(ValueError, "Unknown agent"):
            self.fork(seq, "shell")
        self.assertEqual(len(self.launched), 4)

    def test_fork_of_a_pull_request_under_review_is_refused(self):
        seq = self.create()["seq"]
        with patch.object(streams, "review_chain", return_value=True):
            with self.assertRaisesRegex(ValueError, "under review"):
                self.fork(seq, "claude")
        self.assertEqual(len(self.beads.issues), 1)

    def test_failed_apply_leaves_no_workstream_or_worktree(self):
        seq = self.create()["seq"]
        with patch.object(checkpoints, "apply", side_effect=ValueError("no space")):
            with self.assertRaisesRegex(ValueError, "no space"):
                self.fork(seq)
        self.assertEqual(len(self.beads.issues), 1)
        self.assertEqual(len(git(self.checkout, "worktree", "list").splitlines()), 2)
        self.assertEqual(len(git(self.checkout, "branch", "--list", "meridian/*").splitlines()), 1)


class BoundaryTests(Case):
    def hook(self, name, **event):
        event = dict(hook_event_name=name, session_id="s", **event)
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
                patch.object(streams.signal, "signal"), contextlib.redirect_stdout(io.StringIO()):
            streams.hook(self.stream, "s")

    def test_claude_turn_boundaries_capture_only_changes(self):
        self.activity("Ready")
        self.hook("UserPromptSubmit", prompt="Do it")
        self.assertEqual([r["seq"] for r in self.rows()], [1])
        (self.work / "a.txt").write_text("two\n")
        self.hook("Stop", last_assistant_message="Changed a.\nMore")
        self.hook("UserPromptSubmit", prompt="Explain")
        self.hook("Stop", last_assistant_message="It says two.")
        self.assertEqual([r["summary"] for r in self.rows()], ["Changed a.", checkpoints.BEFORE_PROMPT])
        (self.work / "a.txt").write_text("owner edit\n")
        self.hook("UserPromptSubmit", prompt="Next")
        (self.work / "a.txt").write_text("half\n")
        self.hook("StopFailure", error_details="API error")
        self.assertEqual([r["summary"] for r in self.rows()][:2], ["API error", checkpoints.BEFORE_PROMPT])

    def test_a_prompt_in_a_workstream_nobody_has_saved_leaves_a_trace(self):
        self.activity("Ready")
        with streams.database() as db:
            db.execute("DELETE FROM manager_settings WHERE key=?", ("metadata:" + self.stream,))
        with patch.object(streams.trace, "record") as record:
            checkpoints.boundary(streams, self.stream)
        self.assertEqual(self.rows(), [])
        record.assert_any_call("checkpoint skipped: the workstream's folder is not saved yet")

    def test_every_agents_finished_turn_reaches_the_checkpoint(self):
        # Codex, Antigravity and OpenCode report the end of a turn through capture_handoff.
        for number, provider in enumerate(("codex", "agy", "opencode")):
            (self.work / "a.txt").write_text(provider)
            self.activity("Working", key="term-" + provider, provider=provider)
            self.assertEqual(streams.capture_handoff("term-" + provider, "s", "Done by " + provider),
                             ("Review", "Done by " + provider))
            self.assertEqual(self.rows()[0]["summary"], "Done by " + provider)
            self.assertEqual(len(self.rows()), number + 1)

    def test_half_a_surrogate_pair_in_a_reply_costs_no_checkpoint(self):
        checkpoints.boundary(streams, self.stream, "Done.\n\ud83d")
        self.assertEqual([r["summary"] for r in self.rows()], ["Done."])

    def test_opencode_prompt_captures_the_owners_edits(self):
        self.activity("Ready", provider="opencode")
        with streams.database() as db:
            manager_store.set_setting(db, "opencode_launch:" + self.stream, "L")
        (self.work / "a.txt").write_text("owner edit\n")
        opencode_session.event(streams, self.stream, "s", "L", dict(state="Working", detail="", prompt="Go"))
        self.assertEqual([r["summary"] for r in self.rows()], [checkpoints.BEFORE_PROMPT])

    def test_agy_prompt_captures_the_owners_edits(self):
        self.activity("Ready", provider="agy")
        with streams.database() as db:
            db.execute("INSERT INTO agy_terminals (id,launch) VALUES (?,'L')", (self.stream,))
        (self.work / "a.txt").write_text("owner edit\n")
        with patch.dict(os.environ, MERIDIAN_TERMINAL=self.stream, MERIDIAN_AGY_LAUNCH="L"):
            streams.agy_event(dict(hookEventName="PreInvocation", invocationNum=0, conversationId="c",
                                   lastUserInput="Go"), None)
        self.assertEqual([r["summary"] for r in self.rows()], [checkpoints.BEFORE_PROMPT])

    def test_codex_turn_start_captures_the_owners_edits(self):
        self.activity("Ready", provider="codex")
        thread = dict(id="s", status=dict(type="idle"), cwd=str(self.work))
        turn = dict(id="t1", status="completed", items=[])

        class Client:
            def call(self, method, params):
                return {"thread/loaded/list": dict(data=["s"]), "thread/read": dict(thread=thread),
                        "thread/turns/list": dict(data=[turn])}[method]
        cache = {"started": 0}
        with streams.database() as db:
            observe = lambda: codex_session.observe(Client(), db, self.stream, "s", cache, None,
                                                    lambda key: checkpoints.boundary(streams, key), bridge=None)
            observe()
            self.assertEqual(self.rows(), [])
            (self.work / "a.txt").write_text("owner edit\n")
            thread["status"] = dict(type="active", activeFlags=[])
            observe()
            (self.work / "a.txt").write_text("agent edit\n")
            observe()  # The same turn, polled again.
        self.assertEqual([r["summary"] for r in self.rows()], [checkpoints.BEFORE_PROMPT])

    def test_first_launch_records_where_the_workstream_started(self):
        self.start_launch.stop()
        self.meta["provider"] = "codex"
        started = []
        with patch.object(streams, "run", side_effect=lambda args, **_: started.append(args)), \
                patch.object(streams.shutil, "which", return_value="/usr/bin/true"):
            streams.launch(self.stream)
            (self.work / "a.txt").write_text("two\n")
            streams.launch(self.stream)
        self.assertEqual(len(started), 2)
        self.assertEqual([r["summary"] for r in self.rows()], [checkpoints.STARTED])

    def test_a_failed_capture_never_fails_the_turn(self):
        self.activity("Working")
        with patch.object(checkpoints.core_client, "call", side_effect=subprocess.TimeoutExpired("meridian", 1)):
            self.assertEqual(streams.capture_handoff(self.stream, "s", "Done."), ("Review", "Done."))
            self.hook("UserPromptSubmit", prompt="Go")
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
