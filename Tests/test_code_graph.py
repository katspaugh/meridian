"""Unit tests for the local Tree-sitter code graph indexer and CLI."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCES = REPO_ROOT / "Sources"
sys.path.insert(0, str(SOURCES))

import code_graph


def git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(cwd), *args],
        text=True,
        stderr=subprocess.STDOUT,
    ).strip()


def commit_all(cwd: Path, msg: str = "commit") -> str:
    git(cwd, "add", "-A")
    git(cwd, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", msg)
    return git(cwd, "rev-parse", "HEAD")


@unittest.skipUnless(code_graph.find_helper(), "meridian-ts helper not built yet")
class CodeGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "meridian-home"
        self.home.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def review(self, meta, diff, **options):
        file = self.root / "change.diff"
        file.write_text(diff)
        return code_graph.review_impact(self.home, meta, file, **options)

    def script(self, name, text):
        file = self.root / name
        file.write_text(text)
        file.chmod(0o755)
        return file

    def names(self, folder):
        """Every symbol the graph shows for a checkout."""
        conn, tree_key, _ = code_graph.sync_tree(self.home, str(folder), force=True)
        with contextlib.closing(conn):
            return {name for name, in conn.execute(
                "SELECT d.name FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key WHERE m.tree_key=?", (tree_key,))}

    def init_repo(self):
        git(self.repo, "init", "-b", "main", "-q")

    def test_all_six_language_families_extract_defs_and_edges(self):
        self.init_repo()
        (self.repo / "App.swift").write_text(
            "import Foundation\n"
            "protocol Runner { func executeTask() }\n"
            "struct Worker: Runner {\n"
            "    let name: String\n"
            "    func executeTask() { swiftHelper() }\n"
            "}\n"
            "func swiftHelper() {}\n"
        )
        (self.repo / "pkg").mkdir()
        (self.repo / "pkg" / "core.py").write_text(
            "DEFAULT_LIMIT = 42\n"
            "class Engine:\n"
            "    def compute_score(self):\n"
            "        return 1\n"
        )
        (self.repo / "pkg" / "main.py").write_text(
            "from pkg.core import Engine\n"
            "class SubEngine(Engine):\n"
            "    def run_pipeline(self):\n"
            "        return self.compute_score()\n"
        )
        (self.repo / "util.ts").write_text(
            "export interface Greeter { greet(): string }\n"
            "export function formatGreeting(who: string) { return who; }\n"
        )
        (self.repo / "view.tsx").write_text(
            'import { formatGreeting } from "./util";\n'
            "export const HelloCard = () => <Banner />;\n"
            "export function Banner() { return formatGreeting('hi'); }\n"
        )
        (self.repo / "legacy.js").write_text(
            'const u = require("./util");\n'
            "class LegacyView { renderLegacy() { return formatGreeting('js'); } }\n"
        )
        (self.repo / "srv.go").write_text(
            'package main\nimport "fmt"\n'
            "type Server struct{}\n"
            "func (s *Server) HandleRequest() { goHelper(); fmt.Println() }\n"
            "func goHelper() {}\n"
        )
        (self.repo / "lib.rs").write_text(
            "pub trait Processor { fn process_item(&self); }\n"
            "pub struct Pipeline;\n"
            "impl Processor for Pipeline {\n"
            "    fn process_item(&self) { rust_helper(); }\n"
            "}\n"
            "fn rust_helper() {}\n"
        )
        commit_all(self.repo, "polyglot")

        status = json.loads(code_graph.query_status(self.home, str(self.repo), as_json=True))
        self.assertEqual(status["state"], "ready")
        self.assertEqual(status["files"], 8)
        for lang in ("swift", "python", "typescript", "tsx", "javascript", "go", "rust"):
            self.assertIn(lang, status["languages"])

        # CamelCase + snake_case FTS5 search
        res = code_graph.query_search(self.home, str(self.repo), "execute task")
        self.assertIn("Worker.executeTask", res)
        res_py = code_graph.query_search(self.home, str(self.repo), "compute score")
        self.assertIn("Engine.compute_score", res_py)

        # Cross-file callers & callees
        callers_swift = code_graph.query_callers(self.home, str(self.repo), "swiftHelper")
        self.assertIn("Worker.executeTask", callers_swift)
        callers_ts = code_graph.query_callers(self.home, str(self.repo), "formatGreeting")
        self.assertIn("view.tsx", callers_ts)
        self.assertIn("legacy.js", callers_ts)
        callers_go = code_graph.query_callers(self.home, str(self.repo), "goHelper")
        self.assertIn("Server.HandleRequest", callers_go)
        callers_rs = code_graph.query_callers(self.home, str(self.repo), "rust_helper")
        self.assertIn("Pipeline.process_item", callers_rs)

        callees_py = code_graph.query_callees(self.home, str(self.repo), "SubEngine.run_pipeline")
        self.assertIn("Engine.compute_score", callees_py)

        # Imports / importers
        importers = code_graph.query_importers(self.home, str(self.repo), "pkg/core.py")
        self.assertIn("pkg/main.py", importers)
        imports = code_graph.query_imports(self.home, str(self.repo), "view.tsx")
        self.assertIn("util.ts", imports)

        # Outline & symbol snippet & map
        outline = code_graph.query_outline(self.home, str(self.repo), "App.swift")
        self.assertIn("Worker.executeTask", outline)
        sym = code_graph.query_symbol(self.home, str(self.repo), "Worker.executeTask", snippet=True)
        self.assertIn("swiftHelper()", sym)
        repo_map = code_graph.query_map(self.home, str(self.repo))
        self.assertIn("util.ts", repo_map)

    def test_multi_worktree_overlay_isolation_and_shared_blobs(self):
        self.init_repo()
        (self.repo / "shared.py").write_text("def shared_fn():\n    return 1\n")
        commit_all(self.repo, "base")

        wt_a = self.root / "wt-a"
        wt_b = self.root / "wt-b"
        git(self.repo, "worktree", "add", "-q", "-b", "branch-a", str(wt_a))
        git(self.repo, "worktree", "add", "-q", "-b", "branch-b", str(wt_b))

        # Uncommitted function only in worktree A.
        (wt_a / "only_a.py").write_text("def secret_worktree_a():\n    return 42\n")

        # Sync both worktrees.
        code_graph.query_status(self.home, str(wt_a))
        code_graph.query_status(self.home, str(wt_b))

        # Both share the same repo SQLite DB (repo_base resolves git common dir).
        self.assertEqual(code_graph.repo_base(wt_a), code_graph.repo_base(wt_b))
        dbs = list((self.home / "code-graphs").glob("*.sqlite"))
        self.assertEqual(len(dbs), 1)

        # Secret function is visible in wt_a, NOT in wt_b.
        self.assertIn("secret_worktree_a", code_graph.query_search(self.home, str(wt_a), "secret_worktree_a"))
        self.assertEqual(json.loads(code_graph.query_search(self.home, str(wt_b), "secret_worktree_a", as_json=True)), [])

        # Shared blob parsed only once across both worktrees.
        with sqlite3.connect(str(dbs[0])) as conn:
            blob_count = conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        self.assertEqual(blob_count, 2)  # shared.py (shared) + only_a.py

    def test_impact_and_review_impact_find_untouched_callers_and_deleted_symbols(self):
        self.init_repo()
        (self.repo / "lib.py").write_text(
            "def compute_total(x):\n    return x * 2\n\n"
            "def obsolete_helper():\n    return 0\n"
        )
        (self.repo / "caller.py").write_text(
            "from lib import compute_total, obsolete_helper\n"
            "def render_bill(x):\n    return compute_total(x) + obsolete_helper()\n"
        )
        base = commit_all(self.repo, "initial")

        # Modify compute_total and delete obsolete_helper without updating caller.py.
        (self.repo / "lib.py").write_text("def compute_total(x, tax):\n    return x * 2 + tax\n")

        out = code_graph.query_impact(self.home, str(self.repo), base_rev=base)
        self.assertIn("compute_total", out)
        self.assertIn("obsolete_helper", out)
        self.assertIn("caller.py:3", out)
        self.assertIn("render_bill", out)

        diff = git(self.repo, "diff", "--unified=8", base)
        meta = dict(folder=str(self.repo), worktreeRoot=str(self.repo), worktreeBase=base)
        blast = self.review(meta, diff)
        self.assertIsNotNone(blast)
        self.assertIn("AST-derived external callers", blast)
        self.assertIn("caller.py:3", blast)
        self.assertIn("compute_total", blast)

    def git_repo_with_callers(self):
        """lib.py has three functions next to each other, and app.py calls all of them."""
        self.init_repo()
        (self.repo / "lib.py").write_text(
            "def changed(n):\n    return n\n\ndef neighbour(n):\n    return n\n\ndef removed():\n    return 0\n")
        (self.repo / "app.py").write_text(
            "from lib import changed, neighbour, removed\n\n\n"
            "def use():\n    return changed(1) + neighbour(2) + removed()\n")
        return commit_all(self.repo, "initial")

    def test_a_function_next_to_a_change_is_not_reported_as_modified(self):
        base = self.git_repo_with_callers()
        (self.repo / "lib.py").write_text(
            "def changed(n, rate):\n    return n * rate\n\ndef neighbour(n):\n    return n\n")
        diff = git(self.repo, "diff", "--unified=8", base)
        self.assertIn(" def neighbour", diff)
        meta = dict(folder=str(self.repo), worktreeRoot=str(self.repo), worktreeBase=base)
        blast = self.review(meta, diff)
        self.assertIn("app.py:5: return changed(1) + neighbour(2) + removed()", blast)
        self.assertIn("- changed (lib.py:1)", blast)
        self.assertIn("- removed (lib.py:7)", blast)
        self.assertNotIn("- neighbour", blast)

    def test_diff_lines_that_look_like_headers_are_counted_as_content(self):
        hunks = code_graph.parse_diff_hunks(
            "diff --git a/old.py b/new.py\nrename from old.py\nrename to new.py\n--- a/old.py\n+++ b/new.py\n"
            "@@ -1,4 +1,4 @@\n context\n--- a comment\n+++ added\n \x0cpage\n last\n\\ No newline at end of file\n"
            "@@ -20 +20,0 @@\n-gone\n"
            "diff --git a/b.py b/b.py\n@@ -0,0 +1,2 @@\n+x\n+y\n")
        self.assertEqual(hunks["new.py"], {"from": "old.py", "old": [(2, 2), (20, 20)], "new": [(2, 2)], "shown": [(1, 4)]})
        self.assertEqual(hunks["b.py"], {"from": "b.py", "old": [], "new": [(1, 2)], "shown": [(1, 2)]})

    def test_impact_covers_the_whole_branch_without_an_explicit_base(self):
        self.git_repo_with_callers()
        worktree = self.root / "branch"
        git(self.repo, "worktree", "add", "-q", "-b", "topic", str(worktree))
        (worktree / "lib.py").write_text("def changed(n, rate):\n    return n * rate\n\ndef neighbour(n):\n    return n\n")
        for state in ("uncommitted", "committed"):
            with self.subTest(state):
                out = code_graph.query_impact(self.home, str(worktree))
                self.assertIn("- changed (lib.py:1)", out)
                self.assertIn("- removed (lib.py:7)", out)
                self.assertNotIn("- neighbour", out)
            if state == "uncommitted":
                commit_all(worktree, "change")

    def test_impact_ignores_the_users_diff_settings(self):
        base = self.git_repo_with_callers()
        for name, value in (("diff.noprefix", "true"), ("color.ui", "always"), ("diff.external", "/usr/bin/false")):
            git(self.repo, "config", name, value)
        (self.repo / "lib.py").write_text("def changed(n, rate):\n    return n * rate\n")
        self.assertIn("- changed (lib.py:1)", code_graph.query_impact(self.home, str(self.repo), base_rev=base))

    def test_a_base_revision_is_never_a_git_option(self):
        self.git_repo_with_callers()
        (self.repo / "lib.py").write_text("def changed():\n    return 1\n")
        target = self.root / "written"
        self.assertEqual(code_graph.query_impact(self.home, str(self.repo), base_rev="HEAD").splitlines()[1], "- changed (lib.py:1):")
        with self.assertRaisesRegex(ValueError, "Unknown revision"):
            code_graph.query_impact(self.home, str(self.repo), base_rev=f"--output={target}")
        self.assertFalse(target.exists())

    def test_review_impact_stops_at_its_time_limit(self):
        base = self.git_repo_with_callers()
        (self.repo / "lib.py").write_text("def changed():\n    return 1\n")
        slow = self.script("slow-helper", "#!/bin/sh\nsleep 30\n")
        # Finding the starting revision is slow here.
        tools = self.root / "tools"
        tools.mkdir()
        self.script("tools/git", "#!/bin/sh\ncase \"$*\" in *symbolic-ref*) sleep 30;; esac\nexec /usr/bin/git \"$@\"\n")
        meta = dict(folder=str(self.repo), worktreeRoot=str(self.repo), worktreeBase=base)
        diff = git(self.repo, "diff", base)
        for change in (dict(MERIDIAN_TS_BIN=str(slow)), dict(PATH=f"{tools}:{os.environ['PATH']}")):
            with self.subTest(*change):
                start = time.monotonic()
                with patch.dict(os.environ, change), self.assertRaises(subprocess.TimeoutExpired):
                    self.review(meta, diff, timeout=1.0)
                self.assertLess(time.monotonic() - start, 5)
        # Nothing is left locked or half written.
        self.assertIn("- changed (lib.py:1)", self.review(meta, diff, timeout=30))

    def test_paths_are_read_as_in_a_shell(self):
        self.init_repo()
        for name in (".hidden/tool.py", "src/app.py"):
            (self.repo / name).parent.mkdir()
            (self.repo / name).write_text(f"def in_{Path(name).stem}():\n    return 1\n")
        commit_all(self.repo)
        inner = self.repo / "src"
        for folder, name in ((self.repo, ".hidden/tool.py"), (self.repo, "./.hidden/tool.py"),
                             (self.repo, str(self.repo / ".hidden/tool.py")), (inner, "../.hidden/tool.py"),
                             (inner, ".hidden/tool.py")):
            with self.subTest(folder=folder.name, name=name):
                self.assertIn("in_tool", code_graph.query_outline(self.home, str(folder), name))
        self.assertIn("in_app", code_graph.query_outline(self.home, str(inner), "app.py"))
        self.assertIn("in_tool", code_graph.query_map(self.home, str(self.repo), "."))
        self.assertNotIn("in_tool", code_graph.query_map(self.home, str(inner), "."))
        self.assertIn("in_tool", code_graph.query_symbol(self.home, str(self.repo), "./.hidden/tool.py:in_tool"))

    def test_every_way_of_naming_a_repository_shares_one_graph(self):
        self.init_repo()
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "kept.py").write_text("def kept():\n    return 1\n")
        commit_all(self.repo)
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "linked", str(linked))
        self.assertEqual(code_graph.repo_base(linked), self.repo)
        # A question asked in a subfolder of a linked worktree, as streams.question_folder records it.
        (linked / "sub" / "fresh.py").write_text("def fresh():\n    return 1\n")
        meta = dict(folder=str(linked / "sub"), sourceFolder=str(linked / "sub"), repository=str(linked))
        self.assertEqual(code_graph.rebuild(self.home, meta)["files"], 2)
        self.assertEqual(code_graph.cached_status(self.home, meta)["files"], 2)
        self.assertIn("fresh", code_graph.query_search(self.home, str(linked / "sub"), "fresh"))
        self.assertEqual(len(list((self.home / "code-graphs").glob("*.sqlite"))), 1)

    def test_symbolic_links_never_lead_outside_the_repository(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("def outside_secret():\n    return 1\n")
        self.init_repo()
        (self.repo / "kept.py").write_text("def kept():\n    return 1\n")
        (self.repo / "swapped.py").write_text("def swapped():\n    return 1\n")
        (self.repo / "tracked.py").symlink_to(outside / "secret.py")
        commit_all(self.repo)
        (self.repo / "untracked.py").symlink_to(outside / "secret.py")
        (self.repo / "folder").symlink_to(outside)
        (self.repo / "swapped.py").unlink()
        (self.repo / "swapped.py").symlink_to(outside / "secret.py")
        plain = self.root / "plain"
        plain.mkdir()
        (plain / "link.py").symlink_to(outside / "secret.py")
        (plain / "folder").symlink_to(outside)
        for folder, files in ((self.repo, 1), (plain, 0)):
            with self.subTest(folder.name):
                self.assertEqual(json.loads(code_graph.query_status(self.home, str(folder), as_json=True))["files"], files)
                self.assertEqual(json.loads(code_graph.query_search(self.home, str(folder), "outside_secret", as_json=True)), [])

    def test_unusual_text_never_stops_the_index(self):
        self.init_repo()
        (self.repo / "separator.py").write_text('def separated():\n    """a\u2028b"""\n')
        (self.repo / "cut.py").write_text('def cut(x="' + "a" + "ж" * 400 + '"):\n    return 1\n')
        (self.repo / "latin.py").write_bytes(b'def latin():\n    """caf\xe9"""\n')
        commit_all(self.repo)
        for name in ("separated", "cut", "latin"):
            self.assertIn(name + ".py" if name != "separated" else "separator.py",
                          code_graph.query_symbol(self.home, str(self.repo), name))

    def test_a_large_broken_file_is_parsed_in_bounded_time(self):
        start = time.monotonic()
        code_graph.parse_blobs([dict(id="broken", lang="swift", content="func (((<<{ " * 60_000)],
                               code_graph.find_helper(), timeout=30)
        self.assertLess(time.monotonic() - start, 15)

    def test_a_file_that_crashes_the_parser_is_skipped_until_a_rebuild(self):
        self.init_repo()
        for name in ("a", "bad", "c"):
            (self.repo / f"{name}.py").write_text(f"def f_{name}():\n    return 1\n")
        commit_all(self.repo)
        calls = self.root / "calls"
        crashing = self.root / "crashing-helper"
        crashing.write_text("#!/usr/bin/python3\nimport os, subprocess, sys\n"
                            "if '--version' in sys.argv: sys.exit(print('crashing'))\n"
                            f"open({str(calls)!r}, 'a').write('x')\n"
                            "for line in sys.stdin:\n"
                            "    if 'f_bad' in line: os.abort()\n"
                            f"    print(subprocess.run([{code_graph.find_helper()!r}, 'parse'], input=line, text=True,"
                            " capture_output=True).stdout, end='', flush=True)\n")
        crashing.chmod(0o755)
        meta = dict(folder=str(self.repo))
        with patch.dict(os.environ, MERIDIAN_TS_BIN=str(crashing)):
            conn, _, status = code_graph.sync_tree(self.home, meta, force=True)
            conn.close()
            self.assertEqual((status["files"], status["symbols"]), (3, 2))
            ran = calls.read_text()
            code_graph.sync_tree(self.home, meta, force=True)[0].close()
            self.assertEqual(calls.read_text(), ran, "a known bad file is not parsed again on each query")
        self.assertEqual(code_graph.rebuild(self.home, meta)["symbols"], 3)

    def test_warm_up_starts_again_after_one_that_was_killed(self):
        self.init_repo()
        meta = dict(folder=str(self.repo))
        code_graph.graph_dir(self.home)
        with patch.object(code_graph.subprocess, "Popen") as popen:
            for age, started in ((5, False), (code_graph.WARM_STALE_SECONDS + 5, True)):
                code_graph._write_meta(code_graph.meta_path(self.home, meta), dict(state="indexing", files=0, updatedAt=time.time() - age))
                self.assertEqual(code_graph.ensure_warm(self.home, meta), started)
            self.assertEqual(popen.call_count, 1)

    def test_high_collision_method_names_filtered_unless_all(self):
        self.init_repo()
        for i in range(7):
            (self.repo / f"mod_{i}.py").write_text(f"class Service{i}:\n    def run(self):\n        return {i}\n")
        (self.repo / "consumer.py").write_text("def entry(obj):\n    return obj.run()\n")
        commit_all(self.repo, "many-runs")

        filtered = code_graph.query_callers(self.home, str(self.repo), "Service0.run")
        self.assertIn("high-collision matches omitted", filtered)
        self.assertNotIn("consumer.py:2", filtered)

        expanded = code_graph.query_callers(self.home, str(self.repo), "Service0.run", include_all=True)
        self.assertIn("consumer.py:2", expanded)

    def test_non_git_folder_skips_ignored_dirs_and_binary_files(self):
        plain = self.root / "plain"
        (plain / "node_modules" / "dep").mkdir(parents=True)
        (plain / "node_modules" / "dep" / "ignored.js").write_text("function shouldSkip() {}\n")
        (plain / "src").mkdir()
        (plain / "src" / "app.py").write_text("def plain_func():\n    return 1\n")
        (plain / "src" / "bin.py").write_bytes(b"\x00\x01\x02binary")

        status = json.loads(code_graph.query_status(self.home, str(plain), as_json=True))
        self.assertEqual(status["files"], 1)
        self.assertIn("plain_func", code_graph.query_search(self.home, str(plain), "plain_func"))
        self.assertEqual(json.loads(code_graph.query_search(self.home, str(plain), "shouldSkip", as_json=True)), [])

    def test_cli_wrapper_runs_subcommands_and_cached_status_is_readonly(self):
        self.init_repo()
        (self.repo / "hello.py").write_text("def greet_user():\n    return 'hi'\n")
        commit_all(self.repo, "init")

        wrapper = REPO_ROOT / "scripts" / "meridian-graph"
        env = dict(os.environ, MERIDIAN_HOME=str(self.home))
        proc = subprocess.run(
            [str(wrapper), "--repo", str(self.repo), "search", "greet"],
            capture_output=True, text=True, env=env, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("greet_user", proc.stdout)

        cached = code_graph.cached_status(self.home, {"folder": str(self.repo)})
        self.assertIsNotNone(cached)
        self.assertEqual(cached["state"], "ready")
        self.assertEqual(cached["files"], 1)

    def test_duplicate_blob_insert_is_idempotent(self):
        code_graph.graph_dir(self.home)
        conn = code_graph.open_db(self.home, "dup-test")
        self.addCleanup(conn.close)
        parsed = {
            "sha-dup": {
                "lines": 3,
                "defs": [{"name": "foo", "qualified_name": "foo", "kind": "function",
                          "signature": "def foo():", "doc": "", "parent": "", "start_line": 1, "end_line": 2}],
                "refs": [{"name": "bar", "receiver": "", "kind": "calls", "line": 2, "from": "foo"}],
            }
        }
        with conn:
            code_graph._insert_parsed_blobs(conn, parsed, {"sha-dup": "python"}, 100.0)
            self.assertGreater(conn.total_changes, 0)
            code_graph._insert_parsed_blobs(conn, parsed, {"sha-dup": "python"}, 200.0)
        for table in ("blobs", "blob_defs", "blob_refs", "defs_fts"):
            self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1, table)

    def test_an_edit_during_indexing_is_never_stored_as_the_committed_file(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def committed():\n    return 1\n")
        (self.repo / "dirty.py").write_text("def before():\n    return 1\n")
        (self.repo / "hidden.py").write_text("def hidden_committed():\n    return 1\n")
        commit_all(self.repo)
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "linked", str(linked))
        git(self.repo, "update-index", "--skip-worktree", "hidden.py")
        (self.repo / "hidden.py").write_text("def hidden_edit():\n    return 1\n")
        (self.repo / "dirty.py").write_text("def first_edit():\n    return 1\n")
        collect = code_graph._collect_manifest

        def edited_meanwhile(conn, folder):
            found = collect(conn, folder)
            (self.repo / "a.py").write_text("def uncommitted():\n    return 1\n")
            (self.repo / "dirty.py").write_text("def second_edit():\n    return 1\n")
            return found

        with patch.object(code_graph, "_collect_manifest", edited_meanwhile):
            self.assertEqual(self.names(self.repo), {"committed", "second_edit", "hidden_committed"})
        self.assertEqual(self.names(linked), {"committed", "before", "hidden_committed"})
        self.assertEqual(self.names(self.repo), {"uncommitted", "second_edit", "hidden_committed"})
        (self.repo / "dirty.py").write_text("def first_edit():\n    return 1\n")
        self.assertEqual(self.names(self.repo), {"uncommitted", "first_edit", "hidden_committed"})

    def test_a_failed_git_command_keeps_the_last_index(self):
        self.init_repo()
        self.assertEqual(self.names(self.repo), set(), "a repository without a commit is empty, not broken")
        (self.repo / "a.py").write_text("def kept():\n    return 1\n")
        self.assertEqual(self.names(self.repo), {"kept"})
        commit_all(self.repo)
        self.assertEqual(self.names(self.repo), {"kept"})
        run = code_graph._run_git
        for command in ("ls-tree", "status", "cat-file"):
            (self.repo / f"new-{command}.py").write_text(f"def f():\n    return {command!r}\n")
            commit_all(self.repo)

            def broken(folder, *args, **options):
                done = run(folder, *args, **options)
                return subprocess.CompletedProcess(args, 128, b"", b"broken") if args[0] == command else done

            with self.subTest(command), patch.object(code_graph, "_run_git", broken):
                with self.assertRaisesRegex(RuntimeError, f"git {command} failed: broken"):
                    self.names(self.repo)
                self.assertEqual(code_graph.cached_status(self.home, dict(folder=str(self.repo)))["files"],
                                 {"ls-tree": 1, "status": 2, "cat-file": 3}[command])
            self.assertEqual(self.names(self.repo), {"kept", "f"})

    def test_the_same_bytes_are_parsed_once_per_language(self):
        self.init_repo()
        text = "class Shared { run() { return 1 } }\n"
        for name in ("a.js", "b.ts", "c.rs"):
            (self.repo / name).write_text(text)
        commit_all(self.repo)
        self.names(self.repo)
        with contextlib.closing(sqlite3.connect(str(next((self.home / "code-graphs").glob("*.sqlite"))))) as conn:
            parsed = conn.execute("SELECT lang FROM blobs ORDER BY lang").fetchall()
        self.assertEqual(parsed, [("javascript",), ("rust",), ("typescript",)])

    def test_a_rebuild_and_a_new_parser_build_parse_again(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def real():\n    return 1\n")
        commit_all(self.repo)
        meta = dict(folder=str(self.repo))

        def spoil():
            self.names(self.repo)
            with contextlib.closing(sqlite3.connect(str(next((self.home / "code-graphs").glob("*.sqlite"))))) as conn, conn:
                conn.execute("UPDATE blob_defs SET name='stale'")
            self.assertEqual(self.names(self.repo), {"stale"})

        spoil()
        code_graph.rebuild(self.home, meta)
        self.assertEqual(self.names(self.repo), {"real"})
        self.assertIn("real", code_graph.query_search(self.home, str(self.repo), "real"))
        spoil()
        with patch.object(code_graph, "extractor_id", return_value="newer"):
            self.assertEqual(self.names(self.repo), {"real"})

    def test_each_worktree_has_its_own_status_and_warm_up(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def one():\n    return 1\n")
        commit_all(self.repo)
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "linked", str(linked))
        main, other = dict(folder=str(self.repo)), dict(folder=str(linked), repository=str(self.repo), worktreeRoot=str(linked))
        code_graph.rebuild(self.home, main)
        self.assertIsNone(code_graph.cached_status(self.home, other))
        with patch.object(code_graph.subprocess, "Popen") as popen:
            self.assertFalse(code_graph.ensure_warm(self.home, main))
            self.assertTrue(code_graph.ensure_warm(self.home, other))
        self.assertEqual(code_graph.cached_status(self.home, other)["state"], "indexing")
        (linked / "b.py").write_text("def two():\n    return 2\n")
        code_graph.run_warm(self.home, *popen.call_args[0][0][-2:])
        self.assertEqual([code_graph.cached_status(self.home, m)["files"] for m in (main, other)], [1, 2])

    def test_the_status_of_an_unchanged_checkout_is_found_without_resolving_it_again(self):
        # watch reads one status per workstream, hundreds of them, each time anything changes.
        self.init_repo()
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q")
        linked = self.root / "linked"
        meta = dict(folder=str(linked), repository=str(self.repo), worktreeRoot=str(linked))

        def resolved():
            """(status file, folders resolved to find it)"""
            with patch.object(code_graph, "git_roots", wraps=code_graph.git_roots) as roots:
                return code_graph.meta_path(self.home, meta), roots.call_count

        def expected():
            base, tree = code_graph.git_roots(self.repo)[1], code_graph.git_roots(linked)[0]
            return self.home / "code-graphs" / f"{code_graph.repo_id(base)}-{code_graph.repo_id(tree)}.meta.json"

        self.assertEqual(resolved()[0], expected())  # The worktree does not exist yet.
        self.assertEqual(resolved()[1], 0)
        linked.mkdir()
        self.assertEqual(resolved(), (expected(), 1))
        self.assertEqual(resolved(), (expected(), 1))  # Outside Git nothing would show a later "git init" above it.
        linked.rmdir()
        (self.repo / "a.py").write_text("def one():\n    return 1\n")
        commit_all(self.repo)
        git(self.repo, "worktree", "add", "-q", "-b", "linked", str(linked))
        self.assertEqual(resolved()[0], expected())
        self.assertEqual(resolved(), (expected(), 0))
        # The same path taken by a checkout of another repository.
        meta["repository"] = str(linked)
        before = resolved()[0]
        git(self.repo, "worktree", "remove", "--force", str(linked))
        (other / "b.py").write_text("def two():\n    return 2\n")
        commit_all(other)
        git(other, "worktree", "add", "-q", "-b", "linked", str(linked))
        after = resolved()[0]
        self.assertNotEqual(after, before)
        self.assertTrue(after.name.startswith(code_graph.repo_id(other) + "-"))

    def test_an_index_with_other_tables_is_built_again(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def one():\n    return 1\n")
        rid = code_graph.repo_id(self.repo)
        code_graph.graph_dir(self.home)
        with contextlib.closing(sqlite3.connect(str(code_graph.db_path(self.home, rid)))) as conn:
            conn.execute("CREATE TABLE blobs (blob_sha TEXT PRIMARY KEY)")
        with contextlib.closing(code_graph._copy_in_memory(self.home, rid, 1)) as conn:
            self.assertEqual(conn.execute("SELECT blob_key FROM blobs").fetchall(), [])
        self.assertEqual(self.names(self.repo), {"one"})
        self.assertEqual(self.names(self.repo), {"one"})

    def test_a_checkpoint_rewind_restores_the_graph_without_parsing_again(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def first():\n    return 1\n")
        checkpoint = commit_all(self.repo)
        self.assertEqual(self.names(self.repo), {"first"})
        (self.repo / "a.py").write_text("def second():\n    return 2\n")
        (self.repo / "b.py").write_text("def added():\n    return 2\n")
        commit_all(self.repo)
        self.assertEqual(self.names(self.repo), {"second", "added"})
        git(self.repo, "reset", "-q", "--hard", checkpoint)
        with patch.object(code_graph, "parse_blobs", side_effect=AssertionError("parsed again")):
            self.assertEqual(self.names(self.repo), {"first"})

    def test_deleted_worktrees_are_forgotten_and_their_files_collected(self):
        self.init_repo()
        (self.repo / "a.py").write_text("def one():\n    return 1\n")
        commit_all(self.repo)
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "linked", str(linked))
        for i in range(3):
            (linked / f"gone_{i}.py").write_text(f"def gone_{i}():\n    return 1\n")
        self.names(linked)
        status = code_graph.meta_path(self.home, str(linked))
        self.assertTrue(status.is_file())
        git(self.repo, "worktree", "remove", "--force", str(linked))
        with patch.object(code_graph, "GC_MIN_BLOBS", 0), patch.object(code_graph, "GC_MAX_AGE_SECONDS", -60):
            self.names(self.repo)
        self.assertFalse(status.exists())
        with contextlib.closing(sqlite3.connect(str(next((self.home / "code-graphs").glob("*.sqlite"))))) as conn:
            for table, rows in (("tree_meta", 1), ("tree_manifests", 1), ("stat_cache", 0), ("blobs", 1), ("blob_defs", 1),
                                ("defs_fts", 1)):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], rows, table)

    def test_a_parser_without_memory_loses_only_that_file(self):
        self.init_repo()
        for name in ("a", "b", "c"):
            (self.repo / f"{name}.py").write_text(f"def f_{name}():\n    return 1\n")
        for lost in ("a", "b"):
            helper = self.script(f"poor-{lost}", "#!/usr/bin/python3\nimport subprocess, sys\n"
                                 "if '--version' in sys.argv: sys.exit(print(sys.argv[0]))\n"
                                 "for line in sys.stdin:\n"
                                 f"    if 'f_{lost}' in line: sys.exit(3)\n"
                                 f"    print(subprocess.run([{code_graph.find_helper()!r}, 'parse'], input=line, text=True,"
                                 " capture_output=True).stdout, end='', flush=True)\n")
            with self.subTest(lost), patch.dict(os.environ, MERIDIAN_TS_BIN=str(helper)):
                self.assertEqual(self.names(self.repo), {"f_a", "f_b", "f_c"} - {f"f_{lost}"})

    def test_names_never_match_across_unrelated_languages(self):
        self.init_repo()
        (self.repo / "app.swift").write_text("func refreshAll() {}\n")
        (self.repo / "tool.py").write_text("def main():\n    refreshAll()\n")
        (self.repo / "util.ts").write_text("export function shared() { return 1 }\n")
        (self.repo / "page.js").write_text("function page() { return shared() }\n")
        base = commit_all(self.repo)
        self.assertIn("No callers found", code_graph.query_callers(self.home, str(self.repo), "refreshAll"))
        self.assertIn("No resolved callees", code_graph.query_callees(self.home, str(self.repo), "main"))
        self.assertIn("page.js:1", code_graph.query_callers(self.home, str(self.repo), "shared"))
        self.assertIn("util.ts", code_graph.query_callees(self.home, str(self.repo), "page"))
        self.assertIn("app.swift  [in:0]", code_graph.query_map(self.home, str(self.repo)))
        (self.repo / "app.swift").write_text("func refreshAll(now: Bool) {}\n")
        self.assertNotIn("tool.py", code_graph.query_impact(self.home, str(self.repo), base_rev=base))

    def test_indexing_leaves_the_repository_untouched_and_does_not_wait_for_the_bridge(self):
        base = self.git_repo_with_callers()
        (self.repo / "lib.py").write_text("def changed():\n    return 1\n")
        (self.repo / "fresh.py").write_text("def fresh():\n    return 1\n")

        def contents():
            return {str(p): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in sorted(self.repo.rglob("*"))}

        before = contents()
        meta = dict(folder=str(self.repo), worktreeRoot=str(self.repo), worktreeBase=base)
        with (self.home / "bridge.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run([sys.executable, str(SOURCES / "streams.py"), "graph-warm", str(self.repo)], check=True, timeout=30,
                           env=dict(os.environ, MERIDIAN_HOME=str(self.home)))
            self.assertEqual(code_graph.cached_status(self.home, meta)["files"], 3)
            code_graph.rebuild(self.home, meta)
            self.assertIn("app.py:5", self.review(meta, git(self.repo, "diff", base), timeout=30))
        code_graph.query_impact(self.home, str(self.repo))
        self.assertEqual(contents(), before)

    @unittest.skipUnless(os.access("/usr/bin/sandbox-exec", os.X_OK), "needs macOS's sandbox")
    def test_a_sandboxed_agent_that_may_not_write_can_query(self):
        self.git_repo_with_callers()
        rules = "(version 1)(allow default)(deny file-write*)(allow file-write* (literal \"/dev/null\"))"

        def query():
            return subprocess.run(["/usr/bin/sandbox-exec", "-p", rules, sys.executable, "-B", str(SOURCES / "code_graph.py"),
                                   "--repo", str(self.repo), "callers", "changed"], capture_output=True, text=True, timeout=60,
                                  env=dict(os.environ, MERIDIAN_HOME=str(self.home)))

        for state in ("no index", "index", "edited after the index"):
            if state == "index":
                code_graph.rebuild(self.home, dict(folder=str(self.repo)))
            elif state != "no index":
                time.sleep(code_graph.SYNC_THROTTLE_SECONDS)
                (self.repo / "more.py").write_text("from lib import changed\ndef more():\n    return changed(2)\n")
            before = sorted(self.home.rglob("*"))
            done = query()
            with self.subTest(state):
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("app.py:5", done.stdout)
                self.assertEqual("more.py:3" in done.stdout, state.startswith("edited"))
                self.assertEqual(sorted(self.home.rglob("*")), before)


if __name__ == "__main__":
    unittest.main()
