"""Run the real Meridian bridge and OpenCode 2 against a loopback model, with temporary app and CLI data.

    python3 Tests/opencode_live.py /path/to/Meridian.app/Contents/Resources/streams.py
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from agy_live import bridge, screen, terminal, BRIDGE, HELPERS, PYTHON


class Model(BaseHTTPRequestHandler):
    requests = []
    resume = threading.Event()

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        deltas = [({"role": "assistant", "content": "OpenCode probe reply"}, None), ({}, "stop")]
        last = body["messages"][-1]
        # Hold the reply after a question so execution.succeeded cannot hide a stuck form.
        if last["role"] == "tool" and not self.resume.wait(100):
            raise TimeoutError("Question result was never released")
        if last["role"] == "user":
            prompt = str(last["content"])
            if "Exercise gate" in prompt:
                deltas = self.tool("shell", command="touch local.meridian.linear")
            if "Request the fixture file." in prompt:
                tools = {t["function"]["name"]: t["function"] for t in body["tools"]}
                field = next(k for k in tools["read"]["parameters"]["properties"] if "path" in k.lower())
                deltas = self.tool("read", **{field: "sample.txt"})
            if "Ask the fixture question" in prompt or "Cancel the fixture question" in prompt:
                options = [dict(label="One", description="The first"), dict(label="Two", description="The second")]
                deltas = self.tool("question", questions=[dict(header="Fixture", question="Choose", options=options)])
            if "Capture fixture handoff" in prompt:
                reply = ("Ready for review.\n<!-- meridian-review\nRequest: Verify sample\n"
                         "Evidence: Local test\nFiles:\n- sample.txt\n-->")
                deltas = [({"role": "assistant", "content": reply}, None), ({}, "stop")]
        for delta, reason in deltas:
            chunk = dict(id="fixture", object="chat.completion.chunk", created=1, model="fixture",
                         choices=[dict(index=0, delta=delta, finish_reason=reason)])
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


    @staticmethod
    def tool(name, **args):
        call = dict(index=0, id="fixture-" + name, type="function",
                    function=dict(name=name, arguments=json.dumps(args)))
        return [({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")]


def interrupt_terminal(tab):
    # A sudden supervisor and daemon exit leaves only persisted state, just as on power loss.
    path = tab["terminalSocket"]
    daemon = int(subprocess.check_output(["/usr/sbin/lsof", "-t", "-a", "-U", "-c", "meridian-host", "-c", "dtach", path]))
    supervisor = int(subprocess.check_output(["/usr/bin/pgrep", "-P", str(daemon)]))
    command = subprocess.check_output(["ps", "-o", "command=", "-p", str(supervisor)], text=True)
    assert "terminal-run " + tab["id"] in command, command
    os.kill(supervisor, signal.SIGKILL)
    try:
        os.kill(daemon, signal.SIGTERM)
    except ProcessLookupError:
        pass


def wait(key, env, predicate):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        tab = terminal(key, env)
        if predicate(tab):
            return tab
        time.sleep(0.5)
    shown = screen(tab["terminalSocket"], seconds=1) if tab.get("terminalSocket") else ""
    raise AssertionError(f"OpenCode did not reach expected state: {tab}\n{shown[-1500:]}")


def git(env, folder, *args):
    return subprocess.check_output(["git", "-C", str(folder), "-c", "user.name=Fixture",
                                    "-c", "user.email=fixture@example.invalid", *args], env=env, text=True).strip()


def repository(env, root, folder):
    # The substream command requires a GitHub origin. Route both SSH operations to a local bare repo.
    origin = root / "origin.git"
    git(env, root, "init", "-q", "--bare", "-b", "main", str(origin))
    transport = root / "local-transport"
    transport.write_text("""#!/bin/sh
case "$*" in
  *git-upload-pack*) exec git upload-pack "$FIXTURE_ORIGIN" ;;
  *git-receive-pack*) exec git receive-pack "$FIXTURE_ORIGIN" ;;
  *) exit 1 ;;
esac
""")
    transport.chmod(0o755)
    env.update(GIT_SSH=str(transport), GIT_SSH_VARIANT="ssh", FIXTURE_ORIGIN=str(origin))
    git(env, folder, "init", "-q", "-b", "main")
    git(env, folder, "add", "sample.txt")
    git(env, folder, "commit", "-qm", "base")
    git(env, folder, "remote", "add", "origin", "git@github.com:fixture/local.git")
    git(env, folder, "push", "-q", "origin", "main")
    git(env, folder, "remote", "set-head", "origin", "main")


def refused(env, reason, *args):
    result = subprocess.run([PYTHON, str(BRIDGE.resolve()), *args], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode and reason in result.stderr, result


def question_transition(key, env, cancel):
    prompt = "Cancel the fixture question" if cancel else "Ask the fixture question"
    Model.resume.clear()
    try:
        bridge("manager-tell", key, prompt, env=env)
        form = wait(key, env, lambda t: t.get("state") == "Needs you")
        assert form["detail"] == "Questions", form
        start = len(Model.requests)
        screen(form["terminalSocket"], seconds=2, send=b"\x1b" if cancel else b"\r")
        if cancel:
            # Escape interrupts execution in the 2.5 TUI. There is no next model step.
            ready = wait(key, env, lambda t: t.get("state") == "Ready")
            assert ready["detail"] == "Turn interrupted.", ready
            print("PASS Escape cancelled the form and returned the terminal to Ready.", flush=True)
            return
        working = wait(key, env, lambda t: t.get("state") == "Working" and any(
            req["messages"][-1]["role"] == "tool" for req in Model.requests[start:]))
        result = next(req["messages"][-1] for req in Model.requests[start:] if req["messages"][-1]["role"] == "tool")
        assert "One" in str(result["content"]), result
        print("PASS Answered One. State before model completion:", working["state"], flush=True)
    finally:
        Model.resume.set()
    wait(key, env, lambda t: t.get("state") == "Review")


def main(root, port):
    print("Bridge", BRIDGE.resolve(), flush=True)
    Model.resume.set()
    config = root / "config/opencode"
    config.mkdir(parents=True)
    (config / "opencode.json").write_text(json.dumps({
        "model": "probe/fixture",
        "permissions": [{"action": "shell", "resource": "touch local.meridian.linear", "effect": "allow"},
                        {"action": "read", "resource": "*sample.txt", "effect": "ask"}],
        "providers": {"probe": {
            "env": ["MERIDIAN_PROBE_KEY"], "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{port}/v1"}, "models": {"fixture": {}}
        }}
    }))
    folder = root / "sample"
    folder.mkdir()
    (folder / "sample.txt").write_text("Fixture input")
    env = dict(PATH=f"{HELPERS}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
               HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="localhost,127.0.0.1",
               HOME=str(root), XDG_CONFIG_HOME=str(config.parent), XDG_CACHE_HOME=str(root / "cache"),
               XDG_DATA_HOME=str(root / "data"), XDG_STATE_HOME=str(root / "state"), TERM="xterm-256color",
               MERIDIAN_PROBE_KEY="fixture", MERIDIAN_HOME=str(root / "meridian"), SHELL="/bin/zsh")
    print(subprocess.check_output(["opencode", "--version"], env=env, text=True).strip(), flush=True)
    for reviewer in ("claude", "codex"):
        binary = shutil.which(reviewer)
        if binary:
            target = root / ".local/bin" / reviewer
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(binary)
    repository(env, root, folder)
    keys = []
    try:
        # The Build this sheet gives its build a first prompt; use the same bridge call here.
        question = bridge("create", "Probe question", str(folder), "", "claude", "--question",
                          "--brief", "What is in this folder?", env=env)
        # Fail after version validation and session allocation but before the TUI receives the brief.
        wrapper = root / "opencode"
        executable = shlex.quote(shutil.which("opencode", path=env["PATH"]))
        wrapper.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then exec {executable} --version; fi\nexit 1\n')
        wrapper.chmod(0o755)
        failing = dict(env, PATH=str(root) + ":" + env["PATH"])
        result = json.loads(bridge("start", "create", "Probe", str(folder), "", "opencode",
                                   "--from-question", question, "--brief", "Reply to the first prompt.", env=failing))
        key = result["id"]
        keys.append(key)
        assert not result.get("error"), result
        checkout = Path(result["stream"]["folder"])
        failed = wait(key, env, lambda t: t.get("state") == "Offline" and t.get("session"))
        bridge("terminal-exited", key, env=env)
        bridge("open", key, env=env)
        tab = wait(key, env, lambda t: t.get("state") == "Review")
        assert failed["session"] == tab["session"]
        assert any("Reply to the first prompt." in json.dumps(req["messages"]) for req in Model.requests)
        print("PASS Failed startup recovered its brief on retry.", flush=True)
        assert tab["provider"] == "opencode" and tab["detail"] == "OpenCode probe reply", tab
        assert any("Meridian workstream " + key in json.dumps(req["messages"]) for req in Model.requests)
        assert any("[claude|codex|opencode]" in str(req["messages"]) for req in Model.requests)
        print("PASS New workstream delivered its brief and shared instructions and recorded the model reply.", flush=True)
        bridge("manager-tell", key, "Exercise gate", env=env)
        wait(key, env, lambda t: t.get("state") == "Review" and any(
            "Meridian holds commands" in str(req["messages"][-1]) for req in Model.requests))
        assert not (checkout / "local.meridian.linear").exists()
        print("PASS Linear key gate intercepted a harmless marker command.", flush=True)
        question_transition(key, env, False)
        question_transition(key, env, True)
        # Another checkout publishes a change after the workstream was created.
        (folder / "foreign.txt").write_text("Someone else's commit")
        git(env, folder, "add", "foreign.txt")
        git(env, folder, "commit", "-qm", "upstream")
        git(env, folder, "push", "-q", "origin", "main")
        git(env, checkout, "merge", "--ff-only", "origin/main")
        (checkout / "sample.txt").write_text("Pushed implementation")
        git(env, checkout, "commit", "-qam", "implementation")
        git(env, checkout, "push", "-q", "origin", "HEAD:main")
        assert git(env, checkout, "rev-parse", "origin/main") == git(env, checkout, "rev-parse", "HEAD")
        bridge("manager-tell", key, "Capture fixture handoff", env=env)
        tab = wait(key, env, lambda t: t.get("detail") == "Ready for review.")
        with sqlite3.connect(root / "meridian/activity.sqlite") as db:
            packet, = db.execute("SELECT packet FROM workstream_reviews WHERE owner=? AND implementer_provider='opencode'",
                                 (key,)).fetchone()
            captured = (Path(packet) / "change.diff").read_text()
            assert captured == git(env, checkout, "diff", "-U8", "HEAD^", "HEAD") + "\n", captured
            assert "+Pushed implementation" in captured and "foreign.txt" not in captured
        print("PASS Pushed review exactly matched HEAD^..HEAD and excluded the intervening upstream commit.", flush=True)
        # A fresh checkout must use the loopback model, independent of the TUI's last-model cache.
        child_env = dict(env, XDG_DATA_HOME=str(root / "child-data"), XDG_STATE_HOME=str(root / "child-state"),
                         XDG_CACHE_HOME=str(root / "child-cache"))
        child = bridge("substream", key, "Child", "Check the child brief.", "opencode", env=child_env).splitlines()[0]
        keys.append(child)
        sub = wait(child, env, lambda t: t.get("state") == "Review")
        assert sub["provider"] == "opencode"
        assert any("Check the child brief." in str(req["messages"]) for req in Model.requests)
        print("PASS The substream command launched OpenCode and delivered the child brief.", flush=True)
        # Select the actual TUI command after the child has completed its first turn.
        menu = screen(sub["terminalSocket"], seconds=3, send=b"/exit")
        assert "Exit the app" in menu, menu[-600:]
        screen(sub["terminalSocket"], seconds=2, send=b"\r")
        wait(child, env, lambda t: t.get("provider") == "shell" and t.get("live"))
        print("PASS OpenCode /exit left a live shell.", flush=True)
        bridge("close-terminal", child, env=env)
        keys.remove(child)
        other = bridge("add-terminal", key, "opencode", env=env)
        keys.append(other)
        added = wait(other, env, lambda t: t.get("provider") == "opencode" and t.get("session"))
        assert tab["session"] != added["session"]
        bridge("open", key, env=env)
        assert terminal(key, env)["session"] == tab["session"]
        print("PASS Add terminal created a separate conversation. Reopening the running original kept its session.", flush=True)
        # Submit via the normal manager bridge after the second TUI is visible.
        screen(added["terminalSocket"], seconds=2)
        bridge("manager-tell", other, "Reply to the second tab.", env=env)
        second = wait(other, env, lambda t: t.get("state") == "Review")
        assert second["detail"] == "OpenCode probe reply"
        assert terminal(key, env)["detail"] == tab["detail"]
        print("PASS A follow-up through the second terminal reached its own session.", flush=True)
        interrupt_terminal(tab)
        wait(key, env, lambda t: t.get("provider") == "opencode" and not t["live"])
        bridge("open", key, env=env)
        resumed = wait(key, env, lambda t: t.get("live") and t.get("state") == "Ready")
        screen(resumed["terminalSocket"], seconds=3)
        bridge("manager-tell", key, "Reply after restart.", env=env)
        again = wait(key, env, lambda t: t.get("state") == "Review")
        assert again["session"] == tab["session"]
        assert any("Reply after restart." in json.dumps(req["messages"])
                   and json.dumps(req["messages"]).count("Reply to the first prompt.") == 1
                   and "Reply to the second tab." not in json.dumps(req["messages"]) for req in Model.requests)
        print("PASS A restarted CLI received its original conversation history and excluded the second tab.", flush=True)
        bridge("manager-tell", other, "Request the fixture file.", env=env)
        pending = wait(other, env, lambda t: t.get("state") == "Needs you")
        assert pending["detail"] == "OpenCode is waiting for approval.", pending
        print("PASS OpenCode requested permission to read the fixture and Meridian displayed Needs you.", flush=True)
        assert pending["session"] == added["session"]
        refused(env, "read-only", "create", "Question", str(folder), "", "opencode", "--question")
        print("PASS Read-only questions reject OpenCode.", flush=True)
        # Mark this disposable parent as a review checkout and exercise all entry points.
        with sqlite3.connect(root / "meridian/activity.sqlite") as db:
            db.execute("INSERT INTO review_streams VALUES (?)", (key,))
        refused(env, "Review requests", "add-terminal", child, "opencode")
        restricted = bridge("create", "Review", str(folder), "", "opencode", env=env)
        keys.append(restricted)
        with sqlite3.connect(root / "meridian/activity.sqlite") as db:
            db.execute("INSERT INTO review_streams VALUES (?)", (restricted,))
        refused(env, "Review requests", "open", restricted)
        refused(env, "build workstream", "opencode-run", restricted)
        refused(env, "Review requests", "add-terminal", key, "opencode")
        refused(env, "Review requests", "substream", key, "Blocked child", "Must refuse", "opencode")
        print("PASS Review checkout refused open, opencode-run, add-terminal and substream.", flush=True)
        agy = bridge("create", "Missing CLI", str(folder), "", "agy", env=env)
        keys.append(agy)
        with sqlite3.connect(root / "meridian/activity.sqlite") as db:
            db.execute("INSERT INTO review_streams VALUES (?)", (agy,))
        refused(env, "Install the Antigravity CLI", "open", agy)
        print("PASS Missing agy is checked before review eligibility. Guide advertises Claude, Codex and OpenCode.", flush=True)
    finally:
        for key in reversed(keys):
            bridge("close-terminal", key, env=env)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="meridian-opencode-") as directory, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        main(Path(directory), server.server_port)
