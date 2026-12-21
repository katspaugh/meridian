"""Run the real Meridian bridge and OpenCode 2 against a loopback model, with temporary app and CLI data.

    python3 Tests/opencode_live.py /path/to/Meridian.app/Contents/Resources/streams.py
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from agy_live import bridge, screen, terminal, HELPERS, PYTHON


class Model(BaseHTTPRequestHandler):
    requests = []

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
        if last["role"] == "user" and "Request the fixture file." in str(last["content"]):
            tools = {t["function"]["name"]: t["function"] for t in body["tools"]}
            if "read" not in tools:
                raise AssertionError(f"OpenCode did not advertise read: {sorted(tools)}")
            read = tools["read"]
            field = next(k for k in read["parameters"]["properties"] if "path" in k.lower())
            call = dict(index=0, id="fixture-read", type="function",
                        function=dict(name="read", arguments=json.dumps({field: "sample.txt"})))
            deltas = [({"role": "assistant", "tool_calls": [call]}, None), ({}, "tool_calls")]
        for delta, reason in deltas:
            chunk = dict(id="fixture", object="chat.completion.chunk", created=1, model="fixture",
                         choices=[dict(index=0, delta=delta, finish_reason=reason)])
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def wait(key, env, predicate):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        tab = terminal(key, env)
        if predicate(tab):
            return tab
        time.sleep(0.5)
    shown = screen(tab["terminalSocket"], seconds=1) if tab.get("terminalSocket") else ""
    raise AssertionError(f"OpenCode did not reach expected state: {tab}\n{shown[-1500:]}")


def main(root, port):
    config = root / "config/opencode"
    config.mkdir(parents=True)
    (config / "opencode.json").write_text(json.dumps({
        "model": "probe/fixture",
        "permissions": [{"action": "read", "resource": "*sample.txt", "effect": "ask"}],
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
    keys = []
    try:
        # The Build this sheet gives its build a first prompt; use the same bridge call here.
        question = bridge("create", "Probe question", str(folder), "", "claude", "--question",
                          "--brief", "What is in this folder?", env=env)
        result = json.loads(bridge("start", "create", "Probe", str(folder), "", "opencode",
                                   "--from-question", question, "--brief", "Reply to the first prompt.", env=env))
        key = result["id"]
        keys.append(key)
        assert not result.get("error"), result
        tab = wait(key, env, lambda t: t.get("state") == "Review")
        assert tab["provider"] == "opencode" and tab["detail"] == "OpenCode probe reply", tab
        assert any("Meridian workstream " + key in json.dumps(req["messages"]) for req in Model.requests)
        print("PASS New workstream delivered its brief and shared instructions and recorded the model reply.", flush=True)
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
        # Recreate the persisted state after a reboot: the session is registered but its dtach socket is gone.
        bridge("close-terminal", key, env=env)
        wait(key, env, lambda t: not t)
        with sqlite3.connect(root / "meridian/activity.sqlite") as db:
            db.execute("DELETE FROM closed_terminals WHERE id=?", (key,))
        bridge("open", key, env=env)
        resumed = wait(key, env, lambda t: t.get("live") and t.get("state") == "Ready")
        screen(resumed["terminalSocket"], seconds=3)
        bridge("manager-tell", key, "Reply after restart.", env=env)
        again = wait(key, env, lambda t: t.get("state") == "Review")
        assert again["session"] == tab["session"]
        assert any("Reply after restart." in json.dumps(req["messages"])
                   and "Reply to the first prompt." in json.dumps(req["messages"])
                   and "Reply to the second tab." not in json.dumps(req["messages"]) for req in Model.requests)
        print("PASS A restarted CLI received its original conversation history and excluded the second tab.", flush=True)
        bridge("manager-tell", other, "Request the fixture file.", env=env)
        pending = wait(other, env, lambda t: t.get("state") == "Needs you")
        print("PASS OpenCode requested permission to read the fixture and Meridian displayed Needs you.", flush=True)
        assert pending["session"] == added["session"]
        refused = subprocess.run([PYTHON, str(Path(sys.argv[1]).resolve()), "create", "Question", str(folder), "",
                                  "opencode", "--question"], env=env, capture_output=True, text=True)
        assert refused.returncode and "read-only" in refused.stderr, refused
        print("PASS Read-only questions reject OpenCode.", flush=True)
    finally:
        for key in reversed(keys):
            bridge("close-terminal", key, env=env)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="meridian-opencode-") as directory, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        main(Path(directory), server.server_port)
