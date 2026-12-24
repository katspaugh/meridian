#!/usr/bin/python3
"""End-to-end live verification probe for build/Meridian.app's code graph indexer.

Runs against an isolated temporary MERIDIAN_HOME and never touches /Applications/Meridian.app
or ~/Library/Application Support/Meridian.
"""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "build" / "Meridian.app"
HELPERS = APP / "Contents" / "Helpers"
RESOURCES = APP / "Contents" / "Resources"
MERIDIAN_TS = HELPERS / "meridian-ts"
MERIDIAN_GRAPH = HELPERS / "meridian-graph"
STREAMS = RESOURCES / "streams.py"
PYTHON = "/usr/bin/python3"


def run(args, *, cwd=None, env=None, input_text=None):
    proc = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {args}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return proc.stdout


def main():
    assert MERIDIAN_TS.is_file(), f"Missing {MERIDIAN_TS}; run ./build.sh first."
    assert MERIDIAN_GRAPH.is_file(), f"Missing {MERIDIAN_GRAPH}; run ./build.sh first."
    assert STREAMS.is_file(), f"Missing {STREAMS}; run ./build.sh first."

    print("1. Helper version & linkage:")
    print("  ", run([str(MERIDIAN_TS), "--version"]).strip())
    otool = run(["otool", "-L", str(MERIDIAN_TS)]).strip()
    print(otool)
    libs = [line.split()[0] for line in otool.splitlines()[1:] if line.strip()]
    assert libs == ["/usr/lib/libSystem.B.dylib"], f"Unexpected libraries: {libs}"

    with tempfile.TemporaryDirectory(prefix="meridian-graph-probe-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=f"{HELPERS}:{os.environ.get('PATH', '')}")

        print("\n2. Self-host index & CLI queries on Meridian's own Swift + Python repo:")
        status_json = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "status", "--json"], env=env)
        status = json.loads(status_json)
        print("  status:", json.dumps(status))
        assert status["state"] == "ready"
        assert status["languages"].get("swift", 0) > 10
        assert status["languages"].get("python", 0) > 20
        assert status["symbols"] > 500

        map_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "map", "Sources", "--limit", "5"], env=env)
        print("  map (top 5):\n" + "\n".join("    " + l for l in map_out.splitlines()[:6]))

        search_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "search", "agent_context"], env=env)
        assert "Sources/streams.py" in search_out
        print("  search agent_context:", search_out.splitlines()[0])

        outline_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "outline", "Sources/code_graph.py"], env=env)
        assert "git_roots" in outline_out and "open_db" in outline_out
        print("  outline Sources/code_graph.py:", outline_out.splitlines()[0])

        sym_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "symbol", "WorkstreamInspector"], env=env)
        assert "Sources/WorkstreamInspector.swift" in sym_out
        print("  symbol WorkstreamInspector:", sym_out.splitlines()[0])

        callers_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "callers", "review_impact"], env=env)
        assert "Sources/workstream_review.py" in callers_out
        print("  callers review_impact:", callers_out.splitlines()[1].strip())

        callees_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "callees", "Sources/workstream_review.py:handoff"], env=env)
        assert "review_impact" in callees_out
        print("  callees handoff (matched review_impact): ok")

        imports_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "imports", "Sources/streams.py"], env=env)
        assert "Sources/code_graph.py" in imports_out
        importers_out = run([str(MERIDIAN_GRAPH), "--repo", str(REPO), "importers", "Sources/code_graph.py"], env=env)
        assert "Sources/streams.py" in importers_out and "Sources/workstream_review.py" in importers_out
        print("  imports/importers Sources/code_graph.py: ok")

        print("\n3. Multi-worktree overlay isolation + blast radius impact:")
        repo2 = Path(tmp) / "sample-repo"
        repo2.mkdir()
        run(["git", "-C", str(repo2), "init", "-b", "main", "-q"])
        (repo2 / "core.py").write_text("def compute_fee(n):\n    return n * 3\n")
        (repo2 / "app.py").write_text("from core import compute_fee\ndef invoice(n):\n    return compute_fee(n)\n")
        run(["git", "-C", str(repo2), "add", "-A"])
        run(["git", "-C", str(repo2), "-c", "user.name=Probe", "-c", "user.email=p@example.invalid",
             "-c", "commit.gpgsign=false", "commit", "-qm", "init"])
        wt1 = Path(tmp) / "wt1"
        wt2 = Path(tmp) / "wt2"
        run(["git", "-C", str(repo2), "worktree", "add", "-q", "-b", "b1", str(wt1)])
        run(["git", "-C", str(repo2), "worktree", "add", "-q", "-b", "b2", str(wt2)])
        (wt1 / "extra.py").write_text("def only_in_wt1():\n    return 99\n")
        (wt1 / "core.py").write_text("def compute_fee(n, rate):\n    return n * rate\n")

        s1 = json.loads(run([str(MERIDIAN_GRAPH), "--repo", str(wt1), "search", "only_in_wt1", "--json"], env=env))
        s2 = json.loads(run([str(MERIDIAN_GRAPH), "--repo", str(wt2), "search", "only_in_wt1", "--json"], env=env))
        assert len(s1) == 1 and len(s2) == 0, f"Isolation broken: {s1} vs {s2}"
        impact_out = run([str(MERIDIAN_GRAPH), "--repo", str(wt1), "impact"], env=env)
        assert "app.py:3" in impact_out and "compute_fee" in impact_out
        print("  worktree isolation + impact (app.py:3): ok")

        target = Path(tmp) / "written"
        refused = subprocess.run([str(MERIDIAN_GRAPH), "--repo", str(wt1), "impact", f"--base=--output={target}"],
                                 env=env, capture_output=True, text=True, timeout=60)
        assert refused.returncode and not target.exists(), refused
        print("  a revision that is a Git option is refused:", refused.stderr.strip())

        print("\n4. Real bundled streams.py bridge (Researcher hook, graph-rebuild, list, review blast radius):")
        stream_id = run([PYTHON, str(STREAMS), "create", "Probe stream", str(repo2), "", "claude"], env=env).strip()
        with (home / "bridge.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # The app's other calls hold it: a rebuild must neither take it nor wait for it.
            rebuilt = json.loads(run([PYTHON, str(STREAMS), "graph-rebuild", stream_id], env=env))
        print("  graph-rebuild finished while another process held bridge.lock")
        assert rebuilt["state"] == "ready" and rebuilt["files"] == 2, rebuilt
        listed = json.loads(run([PYTHON, str(STREAMS), "list"], env=env))
        row = next(r for r in listed if r["id"] == stream_id)
        assert row["codeGraph"]["state"] == "ready" and row["codeGraph"]["files"] == 2, row.get("codeGraph")
        print("  streams.py graph-rebuild & list codeGraph:", json.dumps(row["codeGraph"]))

        # Verify Researcher PreToolUse read-only gate via real streams.py hook invocation.
        q_id = run([PYTHON, str(STREAMS), "create", "Probe Q", str(repo2), "", "claude", "--question"], env=env).strip()
        allow_payload = json.dumps({"session_id": "s1", "hook_event_name": "PreToolUse",
                                    "tool_name": "Bash", "tool_input": {"command": "meridian-graph callers compute_fee"}})
        deny_payload = json.dumps({"session_id": "s1", "hook_event_name": "PreToolUse",
                                   "tool_name": "Bash", "tool_input": {"command": "meridian-graph map > /tmp/x"}})
        allow_out = run([PYTHON, str(STREAMS), "hook", q_id, "s1", "question"], env=env, input_text=allow_payload)
        deny_out = run([PYTHON, str(STREAMS), "hook", q_id, "s1", "question"], env=env, input_text=deny_payload)
        assert "deny" not in allow_out, f"Unexpected deny: {allow_out}"
        assert "deny" in deny_out, f"Expected deny: {deny_out}"
        print("  Researcher PreToolUse gate (allow read / deny write): ok")

        # The snapshot and blast radius that workstream_review.handoff makes. code_graph_app.sh covers the whole handoff.
        wt_folder = Path(row["folder"])
        (wt_folder / "core.py").write_text("def compute_fee(n, currency):\n    return n * 3\n")
        review_check = (
            "import json, os, sys; from pathlib import Path; "
            f"sys.path.insert(0, {str(RESOURCES)!r}); "
            "import streams, workstream_review as wr; "
            f"sid = {stream_id!r}; "
            "issue, _ = streams.terminal_issue(sid); "
            "meta = issue['metadata']; "
            "rev, diff = wr.snapshot(meta, []); "
            f"file = Path({str(Path(tmp) / 'change.diff')!r}); file.write_text(diff); "
            "blast = wr.code_graph.review_impact(streams.ROOT, meta, file); "
            "assert blast and 'app.py:3: return compute_fee(n)' in blast and 'compute_fee' in blast, repr(blast); "
            "print(blast)"
        )
        blast_out = run([PYTHON, "-c", review_check], env=env).strip()
        print("  review_impact output:\n" + "\n".join("    " + l for l in blast_out.splitlines()))

    print("\nALL PROBE CHECKS PASSED")


if __name__ == "__main__":
    main()
