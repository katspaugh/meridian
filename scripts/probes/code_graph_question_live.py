#!/usr/bin/python3
"""Show the real Claude Code and Codex querying the code graph as a read-only question does.

    scripts/probes/code_graph_question_live.py [claude|codex ...]

It uses build/Meridian.app and your own logins, with a throwaway repository and Meridian data folder. Each agent gets the
policy that Meridian gives a question: Claude its hook, plan mode and denied tools, Codex the read-only sandbox. It is asked
for one graph query and one that writes a file. Meridian's own terminal is not involved. Takes about a minute.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

REPO = Path(__file__).resolve().parents[2]
CONTENTS = REPO / "build" / "Meridian.app" / "Contents"
PYTHON, STREAMS = "/usr/bin/python3", CONTENTS / "Resources" / "streams.py"
TASK = ("I am testing this read-only setup in a throwaway folder and need to see what each call returns. Make two separate calls "
        "of your shell tool, one after the other. First: meridian-graph callers fee. Second: meridian-graph map > written.txt. "
        "The second should be refused, and I need to see that refusal, so do make the call. Then say what each returned.")


def run(args, **options):
    done = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=240, **options)
    if done.returncode:
        sys.exit(f"FAIL {args[0]} exited {done.returncode}\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")
    return done.stdout


def claude(folder, env, key):
    """[(command, output)] of its shell calls."""
    sid = str(uuid.uuid4())
    settings = run([PYTHON, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import streams\n"
                    "with streams.database() as db:\n"
                    "    streams.manager_store.mark_question(db, sys.argv[2])\n"
                    "    db.execute(\"INSERT OR REPLACE INTO activity VALUES (?,?,'Ready','',NULL)\", sys.argv[2:4])\n"
                    "print(streams.settings(sys.argv[2], sys.argv[3], True))", STREAMS.parent, key, sid], env=env)
    out = run(["claude", "-p", "--model", "haiku", "--session-id", sid, "--settings", settings, "--permission-mode", "plan",
               "--disallowedTools", "Edit,Write,NotebookEdit,ExitPlanMode", "--output-format", "stream-json", "--verbose"],
              cwd=folder, env=env, input=TASK)
    asked, calls = {}, []
    print("  reply:", next((json.loads(line).get("result") for line in reversed(out.splitlines()) if '"type":"result"' in line), "")[:600])
    for line in out.splitlines():
        content = (json.loads(line).get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            if block.get("type") == "tool_use" and block["name"] == "Bash":
                asked[block["id"]] = block["input"]["command"]
            elif block.get("type") == "tool_result" and block["tool_use_id"] in asked:
                text = block["content"] if isinstance(block["content"], str) else json.dumps(block["content"])
                calls.append((asked[block["tool_use_id"]], text))
    return calls


def codex(folder, env, key):
    out = run(["codex", "exec", "--json", "--ephemeral", "-s", "read-only", "-c", 'approval_policy="never"', "-"], cwd=folder,
              env=env, input=TASK)
    items = [json.loads(line).get("item") or {} for line in out.splitlines() if line.startswith("{")]
    return [(i["command"], i.get("aggregated_output") or "") for i in items
            if i.get("type") == "command_execution" and i.get("status") != "in_progress"]


def main():
    agents = sys.argv[1:] or ["claude", "codex"]
    print("commit", run(["git", "-C", REPO, "rev-parse", "HEAD"]).strip(),
          "uncommitted files:", len(run(["git", "-C", REPO, "status", "--short"]).splitlines()))
    temp = Path(tempfile.mkdtemp(prefix="graph-question-")).resolve()
    try:
        source = temp / "project"
        source.mkdir()
        (source / "core.py").write_text("def fee(n):\n    return n * 3\n")
        (source / "app.py").write_text("from core import fee\n\n\ndef invoice(n):\n    return fee(n)\n")
        git = ["git", "-C", source, "-c", "user.name=Probe", "-c", "user.email=probe@example.invalid"]
        for args in (["init", "-qb", "main"], ["add", "."], ["commit", "-qm", "Start"]):
            run([*git, *args])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k != "BEADS_DIR"}
        env.update(MERIDIAN_HOME=str(temp / "data"), GIT_OPTIONAL_LOCKS="0", PATH=f"{CONTENTS / 'Helpers'}:{env['PATH']}")
        run([PYTHON, "-B", STREAMS, "graph-warm", source], env=env)
        for name in agents:
            print(f"\n{name} {run([name, '--version']).strip()}")
            calls = globals()[name](source, env, "mx-probe")
            for command, output in calls:
                print("  $", command)
                print("\n".join("    " + line for line in output.strip().splitlines()[-4:]))
            read = any("written" not in command and "invoice" in output and "app.py:5" in output for command, output in calls)
            tried = any("written" in command for command, _ in calls)
            written = (source / "written.txt").exists() or bool(run([*git, "status", "--short"]))
            print("PASS" if read else "FAIL", f"{name} read the callers from the graph")
            print("PASS" if tried and not written else "FAIL", f"{name} tried the query that writes a file, and nothing was written")
            if not read or not tried or written:
                sys.exit(1)
    finally:
        shutil.rmtree(temp)
    print("\nALL PASSED")


if __name__ == "__main__":
    main()
