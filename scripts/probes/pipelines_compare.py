#!/usr/bin/env python3
"""Compare pipelines and scores in Rust with the Python they came from, and let both work on one database in turn.

    /usr/bin/python3 scripts/probes/pipelines_compare.py events [SEED [SECONDS]]
    /usr/bin/python3 scripts/probes/pipelines_compare.py real DATABASE ISSUES
    /usr/bin/python3 scripts/probes/pipelines_compare.py list HOME

The old Python is read from Git, at the last commit that held the logic. Both versions run as the app runs them, each in
a process of its own with a data folder of its own; this checkout's `meridian` must be built.

`events` gives both the same random tool calls, commands, file changes, refreshes, polls, merges and reviews, and
compares each answer and the five tables after each step. At times the versions change places, so that each goes on with
what the other wrote.

`real` takes private copies, of activity.sqlite and of cache/issues.json, and compares the snapshot of every workstream
and the scores of every period and project. It reads the workstreams' folders, writes to temporary copies only, and
prints numbers only.

`list` compares what `streams.py list` shows of both, as the app reads it, on a home made by scratch_home.py with such a
copy of activity.sqlite. Expected times are left out: they move with the clock.
Exits with 1 at a difference.
"""
import collections
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
OLD = "3654dc40740c9dca920d9baf22dcf577afe3b80e"
TABLES = ("pipeline_runs", "pipeline_docs", "pipeline_scans", "pipeline_closed", "pr_merges")


def work(sources, issues):
    """One version: answers each JSON line on stdin with one on stdout."""
    sys.path.insert(0, sources)
    import streams
    import pipeline_tracker as tracker
    import workflow_data
    import workflow_scores
    streams.bd = lambda *_: Path(issues).read_text()
    out, sys.stdout = sys.stdout, sys.stderr

    def snapshots(asked, now):
        with streams.database() as db:
            if hasattr(tracker, "snapshots"):
                return tracker.guarded(db, None, tracker.snapshots, db, asked, now)
            return [tracker.guarded(db, (None, []), tracker.snapshot, db, row["stream"], row["root"], now=now, **dict(
                {name: row[name] for name in ("own_worktree", "closed", "waiting", "active_agents")},
                created=tracker.timestamp(row["created"]))) for row in asked]

    def on_database(function):
        def run(*arguments):
            with streams.database() as db:
                return tracker.guarded(db, "failed", function, db, *arguments)
        return run

    commands = dict(
        tool=on_database(tracker.tool_event), command=on_database(tracker.command_event), reset=on_database(tracker.reset),
        poll=on_database(tracker.poll_pull_requests), snapshots=snapshots,
        merges=lambda merges: workflow_data.record_pulls(streams, merges, lambda: "Me"),
        merged=lambda since, viewer: on_database(lambda db: sorted(workflow_data.merged_streams(db, since, viewer, {"mx-b"})))(),
        summary=lambda *arguments: workflow_scores.summary(streams, *arguments))
    for line in sys.stdin:
        name, *arguments = json.loads(line)
        print(json.dumps(commands[name](*arguments)), file=out, flush=True)


class Version:
    def __init__(self, sources, home, issues, path=""):
        env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=path + os.environ["PATH"])
        self.process = subprocess.Popen(["/usr/bin/python3", __file__, "--work", str(sources), str(issues)], env=env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def send(self, *request):
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()

    def answer(self):
        line = self.process.stdout.readline()
        assert line, "A version ended."
        return json.loads(line)

    def end(self):
        self.process.stdin.close()
        self.process.wait()


def tables(home):
    """What the five tables hold, a run without the order of its fields."""
    db = sqlite3.connect(f"file:{home / 'activity.sqlite'}?mode=ro", uri=True)
    rows = {table: sorted(db.execute(f"SELECT * FROM {table}").fetchall(), key=repr) for table in TABLES}
    db.close()
    rows["pipeline_runs"] = [(stream, json.loads(run)) for stream, run in rows["pipeline_runs"]]
    return rows


def same(old, new):
    """With their types: the app reads 1, 1.0 and true as different things."""
    return json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)


def differences(name, old, new):
    if same(old, new):
        return 0
    print(f"  DIFFERENT {name}: {json.dumps([old, new])[:1500]}")
    return 1


PLANS = ("# A Plan\n", "#  \n", "", "### Task 1: One\n", "## Task 2 — Two **bold**\n", "#### Task 3.\n", "### Task 1: Again\n", "```\n### Task 9: no\n```\n",
         "~~~\n", "### Task 99999: big\n", "\r\n", "### Task 12: É \u2028x\n", "text\n", "# Second\n", "### Task 0 Zero\n")
LEDGER = ("# SDD ledger\n", "Task 1: complete\n", "Task 2: complete (a..b)\n", "- Task 2: fix round 1\n", "Task 1: fix round 3\n", "Task 77: complete\n", "xTask 3: complete\n",
          "Task 12: complete\n", "Task 3: complete\n", "Task 1: fix round 12345\n")
CHECKS = ({"status": "COMPLETED", "conclusion": "SUCCESS"}, {"status": "COMPLETED", "conclusion": "FAILURE"}, {"status": "IN_PROGRESS"}, {"state": "SUCCESS"},
          {"state": "PENDING"}, {"state": "ERROR"}, {"status": "COMPLETED", "conclusion": "SKIPPED"}, {"status": "COMPLETED", "conclusion": "TIMED_OUT"}, {}, None, 3)


class Events:
    """Random steps. A step that changes files is None for the versions."""

    def __init__(self, seed, folder):
        self.r, self.folder = random.Random(seed), folder
        self.roots = dict({"mx-a": folder / "tree", "mx-b": folder / "plain", "mx-c": folder / "shared"})
        git = lambda root, *arguments: subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *arguments],
                                                      check=True, capture_output=True)
        for name, root in self.roots.items():
            for kind in ("specs", "plans"):
                (root / "docs/superpowers" / kind).mkdir(parents=True)
            if name != "mx-b":
                (root / "docs/superpowers/plans/2026-01-01-tracked.md").write_text("# Tracked\n### Task 1: One\n")
                git(root, "init", "-q")
                git(root, "add", ".")
                git(root, "commit", "-qm", "x")
        (folder / "link").symlink_to(self.roots["mx-a"])
        self.view = folder / "view"
        gh = folder / "bin/gh"
        gh.parent.mkdir()
        gh.write_text(f'#!/bin/sh\ncat "{self.view}"\n')
        gh.chmod(0o755)
        self.now, self.closed = 1_800_000_000.0, set()

    def some(self, parts, most):
        return "".join(self.r.choice(parts) for _ in range(self.r.randint(0, most)))

    def document(self):
        stream = self.r.choice(list(self.roots))
        root = self.folder / "link" if stream == "mx-a" and self.r.random() < .3 else self.roots[stream]
        kind, name = self.r.choice(["specs", "plans"]), self.r.choice(["2026-11-10-a", "2026-11-10-b-design", "c", "é\u2028 x"])
        return stream, root / "docs/superpowers" / kind / (name + self.r.choice([".md", ".md", ".md", ".txt"]))

    def change_files(self):
        r, (stream, path) = self.r, self.document()
        kind = r.random()
        if kind < .5:
            path.write_bytes(self.some(PLANS, 6).encode() + r.choice([b"", b"", b"", b"\xff\n"]))
            os.utime(path, ns=(0, r.randint(1_700_000_000, 1_900_000_000) * 10**9 + r.randint(0, 10**9 - 1)))
        elif kind < .6:
            path.unlink(missing_ok=True)
        elif kind < .65:
            path.with_suffix(".txt").write_text("# Text\n")
            if not path.exists():
                path.symlink_to(path.with_suffix(".txt"))
        else:
            space = self.roots[stream] / ".superpowers/sdd" / path.stem
            space.mkdir(parents=True, exist_ok=True)
            (space / "plan-path").write_text(r.choice([f"docs/superpowers/plans/{path.stem}.md\n", str(path), "", "nowhere.md"]))
            (space / "progress.md").write_text(self.some(LEDGER, 6))

    def tool(self):
        r = self.r
        key = r.choice(["mx-a", "mx-a", "mx-b", "mx-c", "term-a", "term-b"])
        kind = r.random()
        url = "https://github.com/o/r/pull/" + r.choice(["12", "7", "0", "123456"])
        if kind < .3:
            skill = r.choice(["brainstorming", "writing-plans", "executing-plans", "subagent-driven-development", "requesting-code-review",
                              "verification-before-completion", "finishing-a-development-branch", "commit", "receiving-code-review"])
            return ["tool", key, "Skill", {"skill": r.choice(["superpowers:", "superpowers:", "", "x:"]) + skill}, "", self.now]
        if kind < .5:
            _, path = self.document()
            return ["tool", key, r.choice(["Write", "Edit"]), {"file_path": str(path)}, r.choice([{}, {"type": "create"}, {"type": "update"}, "ok", None]), self.now]
        if kind < .6:
            return ["tool", key, r.choice(["mcp__github__create_pull_request", "mcp__x_GitHub__Create_Pull_Request", "mcp__github__get"]), {},
                    r.choice([url, {"url": url}, [{"text": f'{{"html_url":"{url}"}}'}], None]), self.now]
        stream = r.choice(list(self.roots))
        space = self.roots[stream] / ".superpowers/sdd" / r.choice(["2026-11-10-a", "c", "none"])
        command, output = r.choice([
            (f"bash x/sdd-workspace p.md", f"{space}\n"), (f"x/sdd-workspace p && ls", f"note\n{space}  \n"), ("sdd-workspace", "failed"),
            (f"task-brief docs/p.md {r.choice([1, 2, 3, 12, 99999])}", "wrote"), ('"/a b/task-brief" "p q.md" 2', ""), ("task-brief", ""), ("review-package a b", ""),
            ("gh pr create --fill", url), ("gh pr create", "no"), ("gh pr merge " + r.choice(["12", "#7", "--auto", "12 --auto --squash", ""]), ""), ("git status", url)])
        if r.random() < .5:
            return ["command", key, command, output, self.now]
        return ["tool", key, "Bash", {"command": command}, r.choice([{"stdout": output}, {"stdout": output, "stderr": "é"}, output, None]), self.now]

    def step(self):
        r = self.r
        self.now += r.choice([0, .5, 3, 61, 900]) + r.random()
        kind = r.random()
        if kind < .2:
            return self.change_files()
        if kind < .6:
            return self.tool()
        if kind < .85:
            if r.random() < .15:
                self.closed ^= {r.choice(list(self.roots))}
            return ["snapshots", [dict(stream=stream, root=str(root), created=r.choice(["2026-11-10T05:41:25Z", "2027-01-15T08:00:00+01:00", ""]), own_worktree=stream == "mx-a",
                                       closed=stream in self.closed, waiting=r.random() < .3, active_agents=r.randint(0, 2)) for stream, root in self.roots.items()], self.now]
        if kind < .93:
            rollup = [r.choice(CHECKS) for _ in range(r.randint(0, 4))]
            self.view.write_text(r.choice([json.dumps(dict(state=r.choice(["OPEN", "OPEN", "MERGED", "CLOSED"]), statusCheckRollup=rollup)), "no", "[]", '{"state":null}']))
            return ["poll", list(self.roots), self.now]
        if kind < .94:
            return ["reset", r.choice(list(self.roots))]
        if kind < .97:
            return ["merges", {f"https://github.com/{r.choice(['o/r', 'O/R'])}/pull/{r.randint(1, 9)}": dict(author=r.choice(["me", "ME", "you", None]),
                    mergedAt=r.choice(["2027-01-10T05:41:25Z", "2027-01-14T05:41:25.123Z", "", None])) for _ in range(3)}]
        if kind < .975:
            return ["merged", r.choice([None, self.now - 30 * 86400]), r.choice(["me", "Me", ""])]
        return ["summary", r.choice(["7d", "30d", "all"]), r.choice(["all", str(self.roots["mx-a"]), "/gone"]), self.now]


def history(r, homes, start):
    """The same reviews, links and settings in both."""
    rows, reviewer = [], 0
    for number in range(1, 400):
        owner = r.choice(["mx-a", "mx-b", "mx-c", "term-a", "mx-gone"])
        rows.append(("INSERT INTO workstream_reviews (id,stream,owner,revision,packet,rules,created,implementer_provider,implementer_model) VALUES (?,?,?,'','','',?,?,?)",
                     (number, {"term-a": "mx-a"}.get(owner, owner), owner, start - r.randint(0, 60 * 86400), r.choice([None, "", "claude", "codex"]), r.choice([None, "m1", "m2"]))))
        for _ in range(r.randint(0, 3)):
            reviewer += 1
            rows.append(("INSERT INTO workstream_reviewers (terminal,review,provider,model,status) VALUES (?,?,?,'m',?)",
                         (f"r{reviewer}", number, f"p{reviewer}", r.choice(["Passed", "Passed", "Changes requested", "Queued", "Reviewing", "Failed"]))))
    for number in range(1, 10):
        rows.append(("INSERT OR IGNORE INTO links VALUES (?,?,'pr','x',?)", (r.choice(["mx-a", "term-a", "mx-b"]), f"i{number}", f"https://github.com/o/r/pull/{number}")))
        rows.append(("INSERT INTO manager_events (time,stream,trigger,verdict) VALUES (?,?,'comments',?)", (start - number * 5 * 86400, "mx-a", r.choice(["tell", "reopen", "restart"]))))
    rows += [("INSERT INTO workstream_terminals VALUES (?,?,'codex','x')", pair) for pair in (("term-a", "mx-a"), ("term-b", "mx-b"))]
    rows += [("INSERT INTO manager_settings VALUES ('project:mx-gone','/gone')", ()), ("INSERT INTO review_streams VALUES ('mx-c')", ())]
    for home in homes:
        with sqlite3.connect(home / "activity.sqlite") as db:
            for query, values in rows:
                db.execute(query, values)


def old_sources(folder):
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", OLD, "Sources"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(folder)], input=archive, check=True)
    return folder / "Sources"


def both(versions, request):
    for version in versions:
        version.send(*request)
    return [version.answer() for version in versions]


def events(folder, seed=1, seconds=50):
    made, homes = Events(int(seed), folder), [folder / "old home", folder / "new home"]
    issues = folder / "issues.json"
    issues.write_text(json.dumps([dict(id=stream, status=status, created_at="2027-01-10T05:41:25Z", external_ref=f"https://github.com/O/r/pull/{number}/files",
                                       metadata=dict(folder=str(root), origin=origin, provider={"mx-a": "", "mx-b": "claude"}.get(stream)))
                                  for number, ((stream, root), status, origin) in enumerate(zip(made.roots.items(), ("open", "closed", "open"), (None, "question", "scout")), 5)]))
    sources = [old_sources(folder), ROOT / "Sources"]
    path = str(made.view.parent / "bin") + os.pathsep
    start = lambda: [Version(source, home, issues, path) for source, home in zip(sources, homes)]
    for home in homes:
        home.mkdir()
    versions = start()
    both(versions, ["reset", "mx-a"])  # Makes the tables.
    history(made.r, homes, made.now)
    counts, wrong, swaps, end = collections.Counter(), 0, 0, time.monotonic() + float(seconds)
    seen, states = collections.Counter(), collections.Counter()
    while time.monotonic() < end and wrong < 5:
        request = made.step()
        if request is None:
            continue
        old, new = both(versions, request)
        if swaps % 2:
            old, new = new, old
        wrong += differences(json.dumps(request), old, new)
        wrong += differences("tables after " + json.dumps(request), *map(tables, homes))
        counts[request[0]] += 1
        seen["failed steps"] += old == "failed"
        if request[0] == "snapshots":
            for view, documents in old:
                seen["with a run" if view else "without a run"] += 1
                seen["with documents"] += bool(documents)
        for _, run in tables(homes[0])["pipeline_runs"]:
            states[max(range(8), key=lambda at: (list(run["phases"].values())[at]["status"] != "todo", at))] += 1
        if sum(counts.values()) % 300 == 0:  # Each goes on with what the other wrote.
            for version in versions:
                version.end()
            sources.reverse()
            swaps += 1
            versions = start()
    for version in versions:
        version.end()
    print(f"seed {seed}: {sum(counts.values())} steps ({', '.join(f'{name} {count}' for name, count in counts.items())}), "
          f"{swaps} changes of place; {dict(seen)}; "
          f"runs by their last phase {[states[at] for at in range(8)]}; {wrong} differences")
    return wrong


def real(folder, database, issues):
    if Path(database).resolve().parent == Path.home() / "Library/Application Support/Meridian":
        sys.exit("Pass a private copy.")
    homes = [folder / "old", folder / "new"]
    for home in homes:
        home.mkdir()
        shutil.copy(database, home / "activity.sqlite")
    found = json.loads(Path(issues).read_text())
    found = found["issues"] if isinstance(found, dict) else found
    issues = folder / "issues.json"
    issues.write_text(json.dumps(found))
    parents = [issue for issue in found if not issue.get("parent") and (issue.get("metadata") or {}).get("folder")]
    asked = [dict(stream=issue["id"], root=issue["metadata"].get("worktreeRoot") or issue["metadata"]["folder"], created=issue.get("created_at") or "",
                  own_worktree=bool(issue["metadata"].get("worktreeRoot")), closed=issue["status"] == "closed", waiting=number % 3 == 0, active_agents=number % 2)
             for number, issue in enumerate(parents)]
    sources, wrong, now = [old_sources(folder), ROOT / "Sources"], 0, time.time()
    versions = [Version(source, home, issues) for source, home in zip(sources, homes)]
    for name, at in (("first", now), ("second", now + 5), ("retried after a minute", now + 70)):
        old, new = both(versions, ["snapshots", asked, at])
        apart = sum(not same(a, b) for a, b in zip(old, new))
        print(f"{name} refresh: {len(old)} and {len(new)} workstreams, {sum(bool(view) for view, _ in old)} with a run, "
              f"{sum(len(documents) for _, documents in old)} documents; {apart} differences")
        wrong += apart + (len(old) != len(new))
    projects = [project["key"] for project in both(versions, ["summary", "all", "all", now])[0]["projects"]]
    pairs = [both(versions, ["summary", period, project, now]) for period in ("7d", "30d", "all") for project in ["all", *projects]]
    apart = sum(not same(old, new) for old, new in pairs)
    print(f"scores: {len(pairs)} summaries ({len(projects)} projects), {sum(old['review']['rounds'] > 0 for old, _ in pairs)} with reviews; {apart} differences")
    wrong += apart
    for version in versions:
        version.end()

    def compare(name):
        old, new = map(tables, homes)
        apart = [table for table in TABLES if not same(old[table], new[table])]
        print(f"{name}: {', '.join(f'{table} {len(old[table])}' for table in TABLES)} rows; {len(apart)} tables differ")
        return len(apart)
    wrong += compare("tables")
    # The previous version goes on with the database that the new one wrote, and the other way round.
    versions = [Version(source, home, issues) for source, home in zip(reversed(sources), homes)]
    new, old = both(versions, ["snapshots", asked, now + 75])
    apart = sum(not same(a, b) for a, b in zip(old, new))
    print(f"after they changed places: {apart} differences")
    for version in versions:
        version.end()
    return wrong + apart + compare("tables")


def listed(folder, home):
    if not (Path(home) / ".beads").is_dir() or Path(home).resolve() == Path.home() / "Library/Application Support/Meridian":
        sys.exit("Pass a scratch home made by scratch_home.py.")
    env = dict(os.environ, MERIDIAN_HOME=home, PATH="/Applications/Meridian.app/Contents/Helpers" + os.pathsep + os.environ["PATH"])

    def rows(sources):
        done = subprocess.run(["/usr/bin/python3", str(sources / "streams.py"), "list"], env=env, check=True, capture_output=True, text=True)
        found = {row["id"]: row for row in json.loads(done.stdout)}
        for row in filter(None, (row["pipeline"] for row in found.values())):
            for part in (row, *row["phases"]):
                for name in ("finishAt", "time"):
                    if isinstance(part.get(name), float) and part[name] > start:
                        part[name] = "expected"
        return found
    start, sources = time.time(), old_sources(folder)
    rows(sources)  # Both then read the same saved list of issues.
    old, new = rows(sources), rows(ROOT / "Sources")
    apart = sum(not same([old[name][part] for part in ("pipeline", "documents")], [new[name][part] for part in ("pipeline", "documents")]) for name in old)
    print(f"list: {len(old)} and {len(new)} workstreams, {sum(bool(row['pipeline']) for row in new.values())} with a run, "
          f"{sum(len(row['documents']) for row in new.values())} documents; {apart} differences")
    failed = sum(path.read_text().count("pipeline failed") for path in Path(home).rglob("*.log"))
    print(f"failures in the log: {failed}")
    return apart + failed + (old.keys() != new.keys())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--work"]:
        work(*sys.argv[2:])
    elif sys.argv[1:2] in (["events"], ["real"], ["list"]):
        with tempfile.TemporaryDirectory() as temp:
            sys.exit(bool(dict(events=events, real=real, list=listed)[sys.argv[1]](Path(temp).resolve(), *sys.argv[2:])))
    else:
        sys.exit(__doc__)
