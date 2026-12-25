#!/usr/bin/env python3
"""Checkpoints of the old Python and of Rust on the same generated worktrees, in one database.

Usage: checkpoints_compare.py [--seed N] [--seconds N]    (default 1 and 45)
Each round changes files at random: edits, deletions, ignored and untracked files, links, modes, folders in the place
of files, unusual names, commits and staging. Then both versions record the same files, which must give the same tree
and no second checkpoint. Each rewind runs in both versions on copies of the worktree and the database, which must end
alike, and the version that did not do it undoes it from its safety checkpoint. Each version also forks a checkpoint
into a new worktree: the files and what the new workstream is told must be the same. Needs a debug build of the program.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Sources"))
BEFORE = "8ebec21"  # The last commit with checkpoints in Python.
NAMES = ["a.txt", "b c.txt", "-dash", "ü/é.txt", "sub/d.txt", "sub/deep/e.txt", ":(top)x", "*.star", "new\nline", "x.log",
         "sub/y.log", "z.csv", "[q]", "日本/😀.txt"]


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


def files(folder):
    found = {}
    for path in folder.rglob("*"):
        name = str(path.relative_to(folder))
        if path.is_symlink():
            found[name] = os.readlink(path)
        elif path.is_file() and name != ".git" and not name.startswith(".git/"):
            found[name] = (path.read_bytes(), os.access(path, os.X_OK))
    return found


def ignored(folder, name):
    return not subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", "--no-index", "--", name]).returncode


def change(r, work):
    for _ in range(r.randint(1, 5)):
        path = work / r.choice(NAMES)
        kind = r.random()
        if kind < .25 and (path.is_symlink() or path.is_file()):
            path.unlink()
            continue
        if kind < .32:
            (work / ".gitignore").write_text(r.choice(["*.log\n", "*.csv\n", "*.log\n*.csv\n", "sub\n", "*.txt\n[[]q]\n", ""]))
            continue
        if kind < .36:
            git(work, "add", "-A")
            if r.random() < .5:
                git(work, "commit", "-q", "--allow-empty", "-m", "work")
            continue
        if path.is_dir() and not path.is_symlink():
            subprocess.run(["rm", "-rf", path], check=True)  # In this probe's own temporary folder.
        elif path.is_symlink():
            path.unlink()
        for parent in reversed(path.relative_to(work).parents):
            if (work / parent).is_symlink() or (work / parent).is_file():
                (work / parent).unlink()
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind < .42 and not path.exists():
            path.symlink_to("a.txt")
        elif kind < .52 and not path.exists():
            path.mkdir()
            (path / "inner").write_text("inner\n")
        else:
            path.write_text(r.choice(["", "one\n", "two\r\n", "three", str(r.random())]))
            path.chmod(r.choice([0o644, 0o755]))


def main(options):
    r = random.Random(options.seed)
    with tempfile.TemporaryDirectory() as folder:
        temp = Path(folder).resolve()
        os.environ["MERIDIAN_HOME"] = str(temp / "home")
        home = temp / "home"
        home.mkdir(mode=0o700)
        import checkpoints as new
        import streams
        source = temp / "old_checkpoints.py"
        source.write_text(subprocess.run(["git", "show", BEFORE + ":Sources/checkpoints.py"], cwd=ROOT, check=True,
                                         capture_output=True, text=True).stdout)
        spec = importlib.util.spec_from_file_location("old_checkpoints", source)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        versions = {"old": old, "new": new}
        streams.TERMINALS = temp / "terminals"
        counts = dict(rounds=0, checkpoints=0, old_rewinds=0, new_rewinds=0, refused=0, old_failures_at_links=0, lost_by_the_old=0,
                      forks=0)
        end = time.monotonic() + options.seconds
        while time.monotonic() < end:
            stream = f"s{counts['rounds']}"
            work = temp / stream
            work.mkdir()
            git(work, "init", "-q")
            (work / ".gitignore").write_text("*.log\n")
            (work / "a.txt").write_text("one\n")
            git(work, "add", ".")
            git(work, "commit", "-qm", "first")
            issue = dict(id=stream, title="T", status="open", metadata=dict(worktreeRoot=str(work)))
            streams.bd = lambda *args: json.dumps([issue])
            saved = {}

            def record():
                first = r.choice(["old", "new"])
                second = "new" if first == "old" else "old"
                summary = r.choice(["## Done\nmore", "x" * 150, "", "- é\u2028b", "  > # quoted"])
                one = versions[first].capture(streams, issue, summary)
                two = versions[second].capture(streams, issue, summary)
                if two != dict(seq=one["seq"], created=False):
                    sys.exit(f"{stream}: {first} recorded {one}, then {second} {two}")
                saved[one["seq"]] = files(work)
                headline = old.history(streams, stream)
                if headline != new.history(streams, stream):
                    sys.exit(f"{stream}: the histories differ")
                if one["created"]:
                    counts["checkpoints"] += 1
                    if headline[0]["summary"] != old.headline(summary) or one["seq"] != headline[0]["seq"]:
                        sys.exit(f"{stream}: {headline[0]}")
            record()
            for _ in range(3):
                change(r, work)
                record()
            for name in r.sample(["old", "new"], 2):
                change(r, work)
                before, seq = files(work), r.choice(sorted(saved))
                other = "new" if name == "old" else "old"
                side = temp / "side"
                subprocess.run(["rm", "-rf", side], check=True)
                side.mkdir()
                subprocess.run(["cp", "-Rp", home, side / "home"], check=True)
                subprocess.run(["cp", "-Rp", work, side / "work"], check=True)

                def rewind(name, seq, home, work):
                    streams.ROOT, issue["metadata"]["worktreeRoot"] = home, str(work)
                    try:
                        return versions[name].rewind(streams, stream, seq), files(work)
                    except ValueError as error:  # Git refuses, for example, to replace a folder of ignored files.
                        return str(error).replace(str(work), ""), files(work)
                ref = f"refs/meridian/checkpoints/{stream}/{seq}"
                tracked = git(work, "ls-tree", "-r", "-z", "--name-only", ref).split("\0")
                folders = {str(parent) for path in tracked for parent in Path(path).parents}
                below = {n for n in before if {str(parent) for parent in Path(n).parents} & set(tracked)}
                if any(ignored(work, n) for n in folders & set(before) | below):
                    # The old version lost an ignored file in the place of a folder, and a folder of ignored files in
                    # the place of a file, so only the new one is looked at.
                    name = other = "new"
                    counts["lost_by_the_old"] += 1
                aside = rewind(other, seq, side / "home", side / "work")
                done = rewind(name, seq, home, work)
                if any("is beyond a symbolic link" in str(result) for result, _ in (aside, done)):
                    # The old version ended with an error after a folder became a link again, its files changed.
                    if done[1] != aside[1]:
                        sys.exit(f"{stream}: at a link: {done} {aside}")
                    counts["old_failures_at_links"] += 1
                    break
                if done != aside:
                    sys.exit(f"{stream}: {name} {done}\n{other} {aside}")
                if isinstance(done[0], str):
                    if done[1] != before:
                        sys.exit(f"{stream}: refused and changed files: {done[0]}")
                    counts["refused"] += 1
                    continue
                wrong = [n for n, content in saved[seq].items() if done[1].get(n) != content]
                if set(wrong) & set(tracked):
                    sys.exit(f"{stream}: {name} did not bring back {wrong} of {seq}")
                # The other version undoes it. Files that are ignored, before or after, may stay beside those that
                # were there.
                left = {n for n in done[1] if n not in before and ignored(work, n)}
                undone, after = rewind(other, done[0]["safety"], home, work)
                extra = [n for n in after if n not in before and n not in left]
                if {n: after.get(n) for n in before} != before or any(not ignored(work, n) for n in extra):
                    sys.exit(f"{stream}: {other} did not undo the rewind of {name} to {seq}: {undone}, extra {extra}")
                counts[name + "_rewinds"] += 1
                counts[other + "_rewinds"] += 1
            made = {}
            for name in versions:
                folder = temp / f"{stream}-{name}"

                def create(title, source, reference, provider, start_commit, prepare, **told):
                    git(work, "worktree", "add", "-q", "--detach", str(folder), start_commit)
                    prepare(dict(worktreeRoot=str(folder)))
                    return title, source, provider, start_commit, told, files(folder), git(folder, "status", "--porcelain")
                streams.create_stream, streams.start_created = create, lambda created: created
                streams.ROOT, issue["metadata"] = home, dict(worktreeRoot=str(work), repository=str(work), epicBranch="epic")
                try:
                    made[name] = versions[name].fork(streams, stream, max(saved), "codex")
                except ValueError as error:
                    if name == "new" or "is beyond a symbolic link" not in str(error):
                        raise
                    counts["old_failures_at_links"] += 1
            if made.get("old", made["new"]) != made["new"]:
                sys.exit(f"{stream}: the forks differ: {made}")
            if any(made["new"][5].get(n) != content for n, content in saved[max(saved)].items() if n in git(
                    work, "ls-tree", "-r", "-z", "--name-only", f"refs/meridian/checkpoints/{stream}/{max(saved)}").split("\0")):
                sys.exit(f"{stream}: the fork lacks files of the checkpoint")
            counts["forks"] += len(made)
            counts["rounds"] += 1
        print(f"seed {options.seed}: " + ", ".join(f"{value} {name.replace('_', ' ')}" for name, value in counts.items())
              + ", 0 differences")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=45)
    main(parser.parse_args())
