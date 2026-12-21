"""Exercise the source bridge with disposable workstreams and real dtach receivers on macOS."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / "Sources"
HELPERS = "/Applications/Meridian.app/Contents/Helpers"
LEGACY_CAPTURE_ERROR = ("Reviewer could not capture this change: The review diff exceeds 2 MB. "
                        "Split the change before handing it back.")
sys.path.insert(0, str(SOURCE))


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def bridge(*args):
    return run(sys.executable, SOURCE / "streams.py", *args)


def github(path, paginate=False):
    if path == "user":
        return {"login": "owner"}
    if path.endswith(("/pulls/1", "/pulls/2", "/pulls/3")):
        return {"state": "closed" if path.endswith("/3") else "open"}
    if paginate:
        return []
    raise AssertionError(path)


def probe(tmp):
    os.environ.update(MERIDIAN_HOME=str(tmp / "state"), PATH=HELPERS + ":" + os.environ["PATH"],
                      DEVELOPER_DIR="/Library/Developer/CommandLineTools")
    import streams
    import manager_comments as comments
    repo = tmp / "repo"
    repo.mkdir()
    run("git", "init", "-q", cwd=repo)
    commit = ["git", "-c", "user.name=Scout probe", "-c", "user.email=scout@example.invalid",
              "-c", "commit.gpgsign=false", "commit", "-qm"]
    run(*commit, "creation", "--allow-empty", cwd=repo)
    urls = [f"https://github.com/probe/local/pull/{n}" for n in (1, 2, 3)]
    busy, idle = [bridge("create", "Scout probe", str(repo), url, "codex") for url in urls[:2]]
    rows = json.loads(bridge("list"))
    root = Path(next(r["folder"] for r in rows if r["id"] == idle))
    run("git", "checkout", "-qb", "feature", cwd=root)
    (root / "upstream").write_text("upstream\n" * 250_000)
    run("git", "add", "upstream", cwd=root)
    run(*commit, "advance default branch", cwd=root)
    run("git", "update-ref", "refs/remotes/origin/trunk", "HEAD", cwd=root)
    run("git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk", cwd=root)
    (root / "feature").write_text("feature change\n")
    diff = Path(json.loads(bridge("workstream-diff", idle))["file"]).read_text()
    assert "+feature change" in diff and "upstream" not in diff
    print("workstream-diff included feature and excluded 2.25 MB of upstream text", flush=True)

    sockets = streams.terminal_directory()
    with ExitStack() as stack:
        stack.callback(sockets.rmdir)
        for key in (busy, idle):
            output = tmp / key
            receiver = subprocess.Popen(["dtach", "-N", str(sockets / key), "/bin/sh", "-c",
                                         'exec /bin/cat > "$1"', "receiver", str(output)])
            stack.callback((sockets / key).unlink, missing_ok=True)
            stack.callback(receiver.wait, 5)
            stack.callback(receiver.terminate)
            for _ in range(100):
                if (sockets / key).is_socket() and output.exists():
                    break
                time.sleep(.05)
            assert key in streams.terminals()
        with streams.database() as db:
            db.executemany("INSERT INTO activity VALUES (?,'test','Needs you',?,NULL)",
                           [(busy, "Codex is waiting for approval."), (idle, LEGACY_CAPTURE_ERROR)])
            db.execute("INSERT INTO activity VALUES ('orphan','test','Working','','missing')")
            for n, target in enumerate([urls[0]] * 20 + urls[1:]):
                key = f"github:comment:{n}:old"
                db.execute("INSERT INTO manager_comments(id,payload,plan) VALUES (?,?,?)",
                           (key, json.dumps(dict(id=key, target=target, url=target)),
                            json.dumps(dict(action="follow", message=f"feedback {n}"))))
        bridge("bot-pause", "scout", "0")
        # Replay provider reads. The worker, stream inventory, queue, terminal guards and PTY are real.
        with patch.object(comments, "gh", github), patch.object(comments, "linear", return_value=[]), \
                patch.object(comments, "graphql", return_value={"search": {"nodes": []}}):
            streams.main("bot-run", "scout", "manual")
            streams.main("bot-run", "scout", "manual")
        assert b"feedback 20" in (tmp / idle).read_bytes() and not (tmp / busy).read_bytes()
        queued = json.loads(bridge("scout-pending"))
        assert len(queued) == 20 and all(item["waiting"] for item in queued)
        with streams.database() as db:
            assert db.execute("SELECT state FROM activity WHERE id='orphan'").fetchone() == ("Offline",)
            events = db.execute("SELECT verdict FROM manager_events WHERE trigger='comments' ORDER BY id").fetchall()
            assert events == [("waiting",), ("tell",)], events
        print("bot-run delivered row 21 through dtach, preserved 20 dialog-blocked rows, retired the closed PR,"
              " recorded one waiting event and reconciled the orphan")
        response = bridge("scout-retire", queued[0]["id"])
        assert json.loads(response) == {"retired": 1} and len(json.loads(bridge("scout-pending"))) == 19
        print("scout-retire", response)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        probe(Path(directory))
