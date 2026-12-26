"""What the installed Codex app-server says about a thread whose last turn never ended, as after a crash.

codex_session.status shows a turn in progress as Working. That would never end if Codex went on calling a dead turn
`inProgress`. A made-up session in a private CODEX_HOME; no model is called and no account is needed.

    python3 scripts/probes/codex_unfinished_turn.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile

THREAD = "019b0000-0000-7000-8000-000000000001"
TIME = "2026-12-26T10:00:00.000Z"
ROWS = (
    ("session_meta", dict(id=THREAD, timestamp=TIME, cwd="/", originator="probe", cli_version="0", source="cli",
                          model_provider="openai")),
    ("event_msg", dict(type="task_started", turn_id="turn-1", model_context_window=1000)),
    ("response_item", dict(type="message", role="user", content=[dict(type="input_text", text="Hello")])),
    ("event_msg", dict(type="user_message", message="Hello", images=[], local_images=[], text_elements=[])),
)

print(subprocess.run(["codex", "--version"], capture_output=True, text=True).stdout.strip())
with tempfile.TemporaryDirectory() as home:
    folder = Path(home, "sessions/2026/12/26")
    folder.mkdir(parents=True)
    (folder / f"rollout-2026-12-26T10-00-00-{THREAD}.jsonl").write_text(
        "".join(json.dumps(dict(timestamp=TIME, type=kind, payload=payload)) + "\n" for kind, payload in ROWS))
    server = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, env=dict(os.environ, CODEX_HOME=home))

    def call(number, method, **params):
        server.stdin.write(json.dumps(dict(id=number, method=method, params=params)) + "\n")
        server.stdin.flush()
        for line in server.stdout:
            answer = json.loads(line)
            if answer.get("id") == number and "method" not in answer:
                return answer["result"]
        raise SystemExit("Codex ended.")

    try:
        call(1, "initialize", clientInfo=dict(name="probe", version="1"))
        server.stdin.write('{"method":"initialized"}\n')
        for number, when in ((10, "before a resume"), (20, "after it")):
            if number == 20:
                call(2, "thread/resume", threadId=THREAD)
            loaded = call(number, "thread/loaded/list")["data"]  # codex_session.observe looks at no others.
            thread = call(number + 1, "thread/read", threadId=THREAD)["thread"]["status"]["type"]
            turn = call(number + 2, "thread/turns/list", threadId=THREAD, limit=1, itemsView="full")["data"][0]["status"]
            print(f"{when}: thread {thread}, observed {THREAD in loaded}, last turn {turn}")
    finally:
        server.kill()
        server.wait()
