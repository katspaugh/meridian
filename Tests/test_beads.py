"""The cached Beads issue list: when it may stand in for bd, and when it must not."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
with tempfile.TemporaryDirectory() as home:
    with patch.dict(os.environ, MERIDIAN_HOME=home):
        import streams
import beads
import core_binary
import linear_workstreams
import substreams
import workflow_data

HELPERS = Path("/Applications/Meridian.app/Contents/Helpers")
BD = str(HELPERS / "bd") if (HELPERS / "bd").exists() else shutil.which("bd")
LISTING = ("list", "--all", "--limit", "0", "--json")


def setUpModule():
    core_binary.build()


def lay_out(root):
    """The files of an embedded Dolt store that the signature reads. Returns the folder of its data files."""
    noms = root / ".beads/embeddeddolt/mx/.dolt/noms"
    noms.mkdir(parents=True)
    (root / ".beads/metadata.json").write_text(json.dumps(dict(database="dolt", dolt_mode="embedded")))
    (noms / "manifest").write_text("5:__DOLT__:one")
    (noms / "journal").write_text("chunks")
    return noms


class Bridge:
    """A bridge whose bd only counts its calls and answers with `rows`."""
    def __init__(self, root):
        self.ROOT, self.rows, self.calls, self.during = root, [dict(id="mx-1")], 0, None

    def bd(self, *args):
        assert args == LISTING, args
        self.calls += 1
        answer = self.rows if isinstance(self.rows, str) else json.dumps(self.rows)
        if self.during:
            self.during()
        return answer


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.noms = lay_out(self.root)
        self.bridge = Bridge(self.root)
        self.cache = self.root / "cache/issues.json"
        self.now = 1_800_000_000.0
        clock = patch.object(beads.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def write(self, bridge_rows):
        """What a bd write does to the store: the journal grows."""
        with (self.noms / "journal").open("a") as journal:
            journal.write("more")
        self.bridge.rows = bridge_rows


class CacheTests(StoreTestCase):
    def test_second_read_comes_from_the_cache(self):
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
        self.assertEqual(self.bridge.calls, 1)
        self.write([dict(id="mx-2")])
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-2")])

    def test_write_during_read_is_not_cached(self):
        def land():
            self.bridge.during = None
            self.write([dict(id="mx-1"), dict(id="mx-2")])
        self.bridge.during = land
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
        self.assertFalse(self.cache.exists())
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1"), dict(id="mx-2")])

    def test_cache_older_than_60_seconds_is_reread(self):
        beads.issues(self.bridge)
        self.now += 59
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 1)
        self.now += 1
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 2)

    def test_age_counts_from_before_a_slow_read(self):
        def slow():
            self.now += 46
        self.bridge.during = slow
        beads.issues(self.bridge)
        self.bridge.during = None
        self.now += 15
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 2)

    def test_cache_from_the_future_is_reread(self):
        beads.issues(self.bridge)
        self.now -= 5
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 2)

    def test_what_a_concurrent_read_does_to_the_store_keeps_the_answer(self):
        beads.issues(self.bridge)
        for name in ("manifest", "journal"):
            os.utime(self.noms / name, (1, 1))
        (self.noms / "nbs_manifest_1").write_text("5:__DOLT__:one")
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 1)

    def test_a_new_manifest_of_the_same_size_is_reread(self):
        beads.issues(self.bridge)
        (self.noms / "manifest").write_text("5:__DOLT__:two")
        beads.issues(self.bridge)
        self.assertEqual(self.bridge.calls, 2)

    def test_fresh_bypasses_the_cache(self):
        beads.issues(self.bridge)
        self.bridge.rows = [dict(id="unseen")]  # As if the signature had missed a write.
        self.assertEqual(beads.issues(self.bridge, fresh=True), [dict(id="unseen")])
        self.assertEqual(beads.issues(self.bridge), [dict(id="unseen")])
        self.assertEqual(self.bridge.calls, 2)

    def test_broken_cache_is_a_miss(self):
        beads.issues(self.bridge)
        saved = json.loads(self.cache.read_text())
        broken = [b"", b"{", b"\xff\xfe", b"[]", b"null", b"{}"] + [
            json.dumps(dict(saved, **{field: value})).encode()
            for field in saved for value in (None, {}, "x")]
        for content in broken:
            with self.subTest(content=content):
                self.cache.write_bytes(content)
                calls = self.bridge.calls
                self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
                self.assertEqual(self.bridge.calls, calls + 1)

    def test_unusable_cache_folder_is_not_an_error(self):
        (self.root / "cache").write_text("a file where the folder belongs")
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
        self.assertEqual(beads.issues(self.bridge), [dict(id="mx-1")])
        self.assertEqual(self.bridge.calls, 2)

    def test_unknown_layout_is_never_cached(self):
        def remove_manifest(root):
            (root / ".beads/embeddeddolt/mx/.dolt/noms/manifest").unlink()

        def add_database(root):
            (root / ".beads/embeddeddolt/other/.dolt/noms").mkdir(parents=True)

        def metadata(text):
            return lambda root: (root / ".beads/metadata.json").write_text(text)
        changes = dict(no_manifest=remove_manifest, two_databases=add_database,
                       no_metadata=lambda root: (root / ".beads/metadata.json").unlink(),
                       server=metadata('{"dolt_mode": "server"}'), no_mode=metadata("{}"), list=metadata("[]"),
                       no_store=lambda root: shutil.rmtree(root / ".beads"))
        for name, change in changes.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                lay_out(root)
                bridge = Bridge(root)
                beads.issues(bridge)
                (root / "cache/issues.json").unlink()
                change(root)
                self.assertIsNone(beads.signature(root / ".beads"))
                beads.issues(bridge)
                beads.issues(bridge)
                self.assertEqual(bridge.calls, 3)
                self.assertFalse((root / "cache/issues.json").exists())

    def test_cache_file_is_private(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        beads.issues(self.bridge)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.cache.parent.stat().st_mode), 0o700)
        self.assertEqual([p.name for p in self.cache.parent.iterdir()], ["issues.json"])

    def test_empty_output_is_an_empty_list(self):
        for output in ("", "null", "[]"):
            with self.subTest(output=output):
                self.bridge.rows = output
                self.assertEqual(beads.issues(self.bridge, fresh=True), [])

    def test_errors_and_other_output_raise_and_leave_no_cache(self):
        for output in ('{"error": "x"}', "not JSON", "{}", "false", "0", '""'):
            with self.subTest(output=output):
                self.bridge.rows = output
                self.assertRaises(ValueError, beads.issues, self.bridge)
                self.assertFalse(self.cache.exists())
        beads.issues(Bridge(self.root))
        self.write([])
        self.bridge.bd = lambda *args: (_ for _ in ()).throw(ValueError("bd is broken"))
        with self.assertRaisesRegex(ValueError, "bd is broken"):
            beads.issues(self.bridge)  # The older answer must not hide the failure.


class CallerTests(StoreTestCase):
    def database(self):
        db = sqlite3.connect(self.root / "activity.sqlite")
        self.addCleanup(db.close)
        linear_workstreams.initialize(db)
        return db

    def setUp(self):
        super().setUp()
        self.bridge.rows = []
        beads.issues(self.bridge)
        self.bridge.database = self.database
        self.bridge.bridge_lock = contextlib.nullcontext

    def test_cap_check_never_rests_on_the_cache(self):
        self.bridge.rows = [dict(id=f"mx-{n}", status="open", metadata=dict(parentStream="mx-p"))
                            for n in range(substreams.LIMIT)]
        with self.assertRaisesRegex(ValueError, "already has"):
            substreams.check_cap(self.bridge, "mx-p")

    def test_linear_match_never_rests_on_the_cache(self):
        self.bridge.rows = [dict(id="mx-9", status="open", metadata=dict(folder="/x", linearIssueID="issue-1"))]
        issue = dict(id="issue-1", identifier="ABC-1", url="https://linear.app/o/issue/ABC-1")
        with patch.object(linear_workstreams, "fetch", return_value=issue):
            found = linear_workstreams.command(self.bridge, "linear-preview", ["ABC-1"], None)
        self.assertEqual(found["existing"], "mx-9")

    def test_a_parents_tasks_are_never_cached(self):
        calls = []
        self.bridge.bd = lambda *args: calls.append(args) or '[{"id": "mx-1.1"}]'
        for _ in range(2):
            self.assertEqual(beads.children(self.bridge, "mx-1"), [dict(id="mx-1.1")])
        self.assertEqual(calls, [("list", "--parent", "mx-1", "--all", "--limit", "0", "--json")] * 2)

    def test_reference_streams_treats_errors_and_other_output_as_no_issues(self):
        self.write('{"error": "x"}')
        self.assertEqual(workflow_data.reference_streams(self.bridge), {})
        self.bridge.bd = lambda *args: (_ for _ in ()).throw(OSError("no bd"))
        self.assertEqual(workflow_data.reference_streams(self.bridge), {})


class GateTests(unittest.TestCase):
    """bd refuses every command while a flatten holds its workspace gate."""
    BUSY = ('{"error": "a maintenance operation is running on this workspace; retry when it completes: '
            'workspacegate: x.gate.lock (shared mode) held by another bd process: workspace gate busy"}')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / ".beads").mkdir()
        (root / ".beads/metadata.json").write_text("{}")
        self.now = 0.0
        self.clock = types.SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)
        for name, value in (("ROOT", root), ("time", self.clock)):
            replaced = patch.object(streams, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)

    def sleep(self, seconds):
        self.now += seconds

    def test_gate_busy_is_retried(self):
        with patch.object(streams, "run", side_effect=[ValueError(self.BUSY)] * 3 + ["done"]) as run:
            self.assertEqual(streams.bd("list"), "done")
        self.assertEqual(run.call_count, 4)
        self.assertGreater(self.now, 0)

    def test_gate_busy_is_reported_after_20_seconds(self):
        with patch.object(streams, "run", side_effect=ValueError(self.BUSY)), \
                self.assertRaisesRegex(ValueError, "workspace gate busy"):
            streams.bd("list")
        self.assertGreaterEqual(self.now, 20)
        self.assertLess(self.now, 22)

    def test_other_errors_are_not_retried(self):
        with patch.object(streams, "run", side_effect=ValueError("no such issue")) as run, \
                self.assertRaisesRegex(ValueError, "no such issue"):
            streams.bd("show", "mx-1")
        self.assertEqual((run.call_count, self.now), (1, 0))


@unittest.skipUnless(BD, "No bd found: neither Meridian's bundled one nor one on PATH")
class RealStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.template = Path(temp.name).resolve() / "home"
        cls.template.mkdir()
        cls.command(cls.template, "init", "--quiet", "--stealth", "--prefix", "mx")
        cls.command(cls.template, "create", "--title", "First", "-t", "task", "--silent")

    @staticmethod
    def command(root, *args):
        env = dict(os.environ, HOME=str(root), BEADS_DIR=str(root / ".beads"))
        done = subprocess.run([BD, *args], cwd=root, env=env, capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(f"bd {' '.join(args)} exited {done.returncode}: {done.stderr or done.stdout}")
        return done.stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "home"
        shutil.copytree(self.template, self.root)
        self.started, run = [], streams.run

        def counted(args, **kwargs):
            if args[0] == "bd":
                self.started.append(args[1])
            return run(args, **kwargs)
        for change in (patch.object(streams, "ROOT", self.root), patch.object(streams, "TERMINALS", self.root / "sockets"),
                       patch.object(streams, "run", counted), patch.object(streams, "legacy_sessions", return_value=set()),
                       patch.dict(os.environ, PATH=str(Path(BD).parent) + os.pathsep + os.environ["PATH"])):
            change.start()
            self.addCleanup(change.stop)

    def bd(self, *args):
        return self.command(self.root, *args)

    def signature(self):
        found = beads.signature(self.root / ".beads")
        self.assertIsNotNone(found, "bd made a store this module does not know")
        return found

    def test_reads_keep_the_signature(self):
        issue = self.bd("create", "--title", "Second", "-t", "task", "--silent")
        before = self.signature()
        for read in (LISTING, ("show", issue, "--json"), ("ready", "--json"), ("children", issue, "--json")):
            self.bd(*read)
            self.assertEqual(self.signature(), before, read)

    def test_each_write_changes_the_signature(self):
        before = self.signature()
        first = json.loads(self.bd(*LISTING))[0]["id"]
        second = self.bd("create", "--title", "Second", "-t", "task", "--silent")
        writes = [("update", second, "--set-metadata", "a=b"), ("update", second, "--title", "Renamed"),
                  ("dep", "add", second, first), ("comment", second, "A note"), ("close", first, "--reason", "Done")]
        self.assertNotEqual(self.signature(), before, "create")
        seen = {before, self.signature()}
        for write in writes:
            self.bd(*write)
            self.assertNotIn(self.signature(), seen, write)
            seen.add(self.signature())

    def test_unchanged_store_starts_no_bd(self):
        folder = self.root / "work"
        folder.mkdir()
        self.bd("create", "--title", "Stream", "-t", "task", "--metadata", json.dumps(dict(folder=str(folder))))
        first = streams.streams()
        self.assertEqual([row["title"] for row in first], ["Stream"])
        self.assertEqual(self.started, ["list"])
        self.assertEqual(streams.streams(), first)
        self.assertEqual(self.started, ["list"])
        self.bd("update", first[0]["id"], "--title", "Renamed")
        self.assertEqual([row["title"] for row in streams.streams()], ["Renamed"])
        self.assertEqual(self.started, ["list", "list"])

    def test_flatten_invalidates(self):
        before = beads.issues(streams)
        self.bd("flatten", "--force")
        self.assertEqual(beads.issues(streams), before)
        self.assertEqual(self.started, ["list", "list"])


if __name__ == "__main__":
    unittest.main()
