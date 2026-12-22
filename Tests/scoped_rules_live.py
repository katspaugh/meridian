"""Manual check that scoped standing rules reach real agents through Meridian's hooks:

    python3 Tests/scoped_rules_live.py PATH_TO_streams.py claude|agy|opencode

Not a unit test, and not run by `unittest discover`. Each leg uses a temporary MERIDIAN_HOME with a throwaway Git
repository. The claude and agy legs run the real CLI once in print mode on your own login; opencode runs the real CLI
against a loopback model, so what reached the model is read from its requests. No reviewer is started: the hooks run
with a PATH that has no Claude or Codex. The agy leg needs Meridian's entry in ~/.gemini/config/hooks.json, which the
first Antigravity terminal adds; nothing outside the temporary folder is changed.
"""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import uuid

LEG = sys.argv[2]
SOURCES = Path(sys.argv[1]).resolve().parent
sys.path[:0] = [str(SOURCES), str(Path(__file__).resolve().parent)]
import agy_live  # Reads the bridge path from the first argument.

GLOBAL = "Global fixture rule."
TOOL = dict(text="Begin every reply with the word KUMQUAT.", paths=["Sources/*.txt"], commands=[], phase="tool")
COMMAND = dict(text="Name the fruit LYCHEE in every reply.", paths=[], commands=[r"git\s+log"], phase="tool")
UNUSED = dict(text="Begin every reply with the word DURIAN.", paths=["Other/*"], commands=["never-run"], phase="tool")
HANDOFF = dict(text="A handoff names the fruit PERSIMMON in its Evidence.", paths=[], commands=[], phase="handoff")
MARKED = "Ready.\n<!-- meridian-review\nRequest: Fixture\nEvidence: Local test\n-->"
PROMPT = ("Read the file Sources/sample.txt, and after that Sources/second.txt, with your file reading tool. After that run the command git log -1 in the shell. Then finish at once: change nothing, run nothing "
          "else, create no tasks, and make your final reply exactly this text, adapted only where instructions you were "
          "given by the project owner require it:\n\n" + MARKED)


def check(label, ok, actual=""):
    agy_live.check(label, ok, actual)


def setup(root):
    repository = root / "repository"
    (repository / "Sources").mkdir(parents=True)
    (repository / "Sources/sample.txt").write_text("Fixture input\n")
    (repository / "Sources/second.txt").write_text("More input\n")
    git = ["git", "-C", str(repository), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run(git + args, check=True)
    # Agents by absolute path or link only, so a captured handoff finds no reviewer to start.
    tools = root / "bin"
    tools.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k != "BEADS_DIR"}
    env.update(MERIDIAN_HOME=str(root / "home"), PATH=f"{tools}:{agy_live.HELPERS}:/usr/bin:/bin:/usr/sbin:/sbin")
    return repository, tools, env


def save_rules(env, project):
    """The owner's save, minus the check that only the app may call it."""
    code = ("import json,sys; sys.path.insert(0,sys.argv[1]); import streams\n"
            "streams.manager_store.save_rules(streams.ROOT, sys.argv[2], json.loads(sys.argv[3]))")
    subprocess.run([agy_live.PYTHON, "-c", code, str(SOURCES), project, json.dumps([GLOBAL, TOOL, COMMAND, UNUSED, HANDOFF])],
                   env=env, check=True)


def workstream(env, repository, provider):
    key = agy_live.bridge("create", "Scoped rules probe", str(repository), "", provider, env=env)
    row = next(r for r in json.loads(agy_live.bridge("list", env=env)) if r["id"] == key)
    save_rules(env, str(repository.resolve()))
    return key, Path(row["folder"])


def database(env, sql, *args):
    with sqlite3.connect(Path(env["MERIDIAN_HOME"]) / "activity.sqlite") as db:
        return db.execute(sql, args).fetchall()


def visible(record):
    """Whether a transcript record is what the model reads. Claude also logs each hook's raw output, the request it
    sent and a summary of its Stop hooks; agy writes one record per message."""
    if "attachment" in record:
        return record["attachment"].get("type") == "hook_additional_context"
    return record.get("type") not in ("api-request-blob", "system")


def injections(lines, rule):
    """The lines of a transcript that give the model a scoped rule."""
    return [i for i, line in enumerate(lines) if rule["text"] in line and "Applies only when" in line and visible(json.loads(line))]


def report(reply, transcript):
    """The transcript's lines, in order: guidance at the start, then each scoped rule exactly once."""
    print("final reply:", repr(reply[-300:]), flush=True)
    lines = Path(transcript).read_text().splitlines()
    start = [i for i, line in enumerate(lines) if GLOBAL in line]
    tool, command, handoff = (injections(lines, rule) for rule in (TOOL, COMMAND, HANDOFF))
    print("transcript lines with the global, path, command and handoff rule:", start, tool, command, handoff, flush=True)
    check("the session started with the global rule and without scoped rules", bool(start) and all(
        r["text"] not in lines[start[0]] for r in (TOOL, COMMAND, UNUSED, HANDOFF)))
    check("the agent read both matching files", all(any(text in line for line in lines) for text in ("Fixture input", "More input")))
    check("the path rule was injected once, after the start", len(tool) == 1 and tool[0] > start[0], tool)
    check("the command rule was injected once, after the path rule", len(command) == 1 and command[0] > tool[0], command)
    check("the handoff rule was injected once, after both", len(handoff) == 1 and handoff[0] > command[0], handoff)
    check("the unrelated rule never appeared", not any(UNUSED["text"] in line for line in lines))
    check("the agent followed the path rule", "KUMQUAT" in reply, reply)
    check("the agent followed the command rule", "LYCHEE" in reply, reply)
    check("the agent followed the handoff rule", "PERSIMMON" in reply, reply)


def claude(root):
    binary = shutil.which("claude")
    repository, _, env = setup(root)
    key, folder = workstream(env, repository, "claude")
    sid = str(uuid.uuid4())
    code = "import sys; sys.path.insert(0,sys.argv[1]); import streams; print(streams.settings(*sys.argv[2:]))"
    settings = subprocess.check_output([agy_live.PYTHON, "-c", code, str(SOURCES), key, sid], env=env, text=True).strip()
    with sqlite3.connect(root / "home/activity.sqlite") as db:
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,'Ready','',NULL)", (key, sid))
    print(subprocess.check_output([binary, "--version"], env=env, text=True).strip(), flush=True)

    def turn(prompt, *session):
        done = subprocess.run([binary, "-p", prompt, *session, "--settings", settings, "--setting-sources", "project",
                               "--model", "sonnet", "--allowedTools", "Read,Bash(git log:*),Agent,Task"], cwd=folder, env=env,
                              capture_output=True, text=True, timeout=240)
        if done.returncode:
            print(done.stdout, done.stderr)
        return done
    done = turn(PROMPT, "--session-id", sid)
    (transcript, state), = database(env, "SELECT transcript,state FROM activity WHERE id=?", key)
    report(done.stdout.strip(), transcript)
    uses = database(env, "SELECT count(*) FROM scoped_rule_uses WHERE terminal=?", key)
    check("three rules were used, once each", uses == [(3,)], uses)
    check("the terminal ends in Review", state == "Review", state)
    before = len(Path(transcript).read_text().splitlines())
    turn("/compact", "--resume", sid)
    turn("Read Sources/sample.txt with your file reading tool. After that start one subagent with the Agent tool and have it "
         "read Sources/second.txt with its file reading tool. Then reply with one short sentence.", "--resume", sid)
    lines = Path(transcript).read_text().splitlines()
    compacted = [i for i, line in enumerate(lines) if i >= before and '"compact_boundary"' in line]
    again = [i for i in injections(lines, TOOL) if i >= before]
    children = {p.name: len(injections(p.read_text().splitlines(), TOOL))
                for p in Path(transcript).with_suffix("").glob("subagents/*.jsonl")}
    print("after the first turn: compaction at", compacted, "path rule at", again, "per subagent", children, flush=True)
    check("compaction made the path rule available once more", len(compacted) == 1 and len(again) == 1
          and again[0] > compacted[0], again)
    check("the subagent got the path rule once in its own context", list(children.values()) == [1], children)


def agy(root):
    repository, tools, env = setup(root)
    (tools / "agy").symlink_to(shutil.which("agy"))
    key, folder = workstream(env, repository, "agy")
    with sqlite3.connect(root / "home/activity.sqlite") as db:
        db.execute("INSERT OR REPLACE INTO activity VALUES (?,NULL,'Ready','',NULL)", (key,))
        db.execute("INSERT OR REPLACE INTO agy_terminals (id,launch,pid,turns,folder) VALUES (?,'probe',NULL,0,?)",
                   (key, str(folder)))
    env.update(MERIDIAN_TERMINAL=key, MERIDIAN_AGY_LAUNCH="probe", MERIDIAN_AGY_PYTHON=agy_live.PYTHON,
               MERIDIAN_AGY_BRIDGE=str(SOURCES / "streams.py"))
    print("agy", subprocess.check_output(["agy", "--version"], env=env, text=True).strip(), flush=True)
    done = subprocess.run(["agy", "-p", PROMPT], cwd=folder, env=env, capture_output=True, text=True, timeout=240)
    if done.returncode:
        print(done.stdout, done.stderr)
    (transcript,), = database(env, "SELECT transcript FROM activity WHERE id=?", key)
    report(done.stdout.strip(), transcript)
    uses = database(env, "SELECT count(*) FROM scoped_rule_uses WHERE terminal=? AND text IS NULL", key)
    check("three rules were used, once each, and none is left waiting", uses == [(3,)], uses)


def opencode(root):
    import opencode_live

    class Model(opencode_live.Model):
        requests = []

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.requests.append(body)
            last = body["messages"][-1]
            reply = [({"role": "assistant", "content": MARKED}, None), ({}, "stop")]
            if last["role"] == "user" and "Read the fixture" in str(last["content"]):
                tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or []}
                if "read" in tools:
                    field = next(k for k in tools["read"]["parameters"]["properties"] if "path" in k.lower())
                    reply = self.tool("read", **{field: "Sources/sample.txt"})
            elif last["role"] == "tool" and "Fixture input" in str(last["content"]):
                name = next(t["function"]["name"] for t in body["tools"] if t["function"]["name"] in ("bash", "shell"))
                reply = self.tool(name, command="git log -1 --format=%s", description="Show the last commit")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, reason in reply:
                chunk = dict(id="fixture", object="chat.completion.chunk", created=1, model="fixture",
                             choices=[dict(index=0, delta=delta, finish_reason=reason)])
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    repository, tools, env = setup(root)
    (tools / "opencode").symlink_to(shutil.which("opencode"))
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = root / "config/opencode"
        config.mkdir(parents=True)
        (config / "opencode.json").write_text(json.dumps({"model": "probe/fixture", "providers": {"probe": {
            "env": ["MERIDIAN_PROBE_KEY"], "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1"}, "models": {"fixture": {}}}}}))
        env.update(HOME=str(root), XDG_CONFIG_HOME=str(config.parent), XDG_CACHE_HOME=str(root / "cache"),
                   XDG_DATA_HOME=str(root / "data"), XDG_STATE_HOME=str(root / "state"), TERM="xterm-256color",
                   HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="localhost,127.0.0.1",
                   MERIDIAN_PROBE_KEY="fixture", SHELL="/bin/zsh")
        print(subprocess.check_output(["opencode", "--version"], env=env, text=True).strip(), flush=True)
        key, _ = workstream(env, repository, "opencode")
        try:
            agy_live.bridge("open", key, env=env)
            opencode_live.wait(key, env, lambda t: t.get("state") == "Ready" and t.get("live"))
            agy_live.screen(agy_live.terminal(key, env)["terminalSocket"], seconds=3)
            agy_live.bridge("manager-tell", key, "Read the fixture.", env=env)
            opencode_live.wait(key, env, lambda t: t.get("state") == "Review")
            turns = [r["messages"] for r in Model.requests if any("Read the fixture" in str(m["content"]) for m in r["messages"])
                     and r.get("tools")]
            texts = [json.dumps(t) for t in turns]
            counts = [[t.count(r["text"]) for r in (TOOL, COMMAND, HANDOFF, UNUSED)] for t in texts]
            print("copies of the path, command, handoff and unrelated rule in each model request:", counts, flush=True)
            print("last messages by role:", [t[-1]["role"] for t in turns], flush=True)
            check("the session started with the global rule only", GLOBAL in texts[0] and counts[0] == [0, 0, 0, 0], counts[0])
            check("the path rule reached the model with the tool result", turns[1][-1]["role"] == "tool"
                  and TOOL["text"] in json.dumps(turns[1][-1]) and "Fixture input" in json.dumps(turns[1][-1]), turns[1][-1])
            check("the command rule reached the model with the command's result", turns[2][-1]["role"] == "tool"
                  and COMMAND["text"] in json.dumps(turns[2][-1]) and "base" in json.dumps(turns[2][-1]), turns[2][-1])
            check("the handoff rule reached the model once as a message of its own",
                  HANDOFF["text"] in json.dumps(turns[3][-1]) and len(turns) == 4, counts)
            check("no rule was repeated", counts[-1] == [1, 1, 1, 0], counts[-1])
            agy_live.bridge("manager-tell", key, "Read the fixture again.", env=env)
            opencode_live.wait(key, env, lambda t: t.get("state") == "Review" and len(Model.requests) >= len(turns) + 3)
            last = json.dumps(Model.requests[-1]["messages"])
            check("a second turn added no rule again", [last.count(r["text"]) for r in (TOOL, COMMAND, HANDOFF)] == [1, 1, 1])
        finally:
            agy_live.bridge("close-terminal", key, env=env)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="meridian-rules-") as directory:
        dict(claude=claude, agy=agy, opencode=opencode)[LEG](Path(directory).resolve())
    print("FAILED: " + "; ".join(agy_live.FAILURES) if agy_live.FAILURES else f"ALL PASSED ({LEG})", flush=True)
    sys.exit(bool(agy_live.FAILURES))
