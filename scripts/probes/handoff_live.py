"""Pass one workstream through the real agent CLIs, each time from a tab that has really replied, and compare the
prompt each agent recorded with the one the bridge saved.

    python3 scripts/probes/handoff_live.py PATH_TO_streams.py [FOLDER]

Claude, Codex and Antigravity run on your own logins and cost one short turn each (two for Claude). OpenCode is the real
CLI against a loopback model, so its prompt is read from the request it sent and no provider account is needed.
The workstream is a throwaway repository in a temporary MERIDIAN_HOME, and its only task is finished, so an agent has
nothing to do but say so. The probe answers the CLIs' folder-trust questions for that repository. It removes agy's trust
entry afterwards. Claude keeps its own in ~/.claude.json, which running sessions also write, so the probe never edits that
file: give FOLDER, a deleted folder of an earlier run that Claude already trusts, to add no entry. The probe lists the
entries it added. The CLIs keep their short conversations.
"""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[2] / folder) for folder in ("Tests", "Sources")]
from agy_live import bridge, database, forget_trust, screen, terminal, BRIDGE, HELPERS
from opencode_live import Model

CHAIN = ["opencode", "codex", "agy", "claude"]


def lines(path):
    for line in Path(path).read_text().splitlines():
        try:
            yield json.loads(line)
        except ValueError:
            pass


def received(provider, home, key):
    """Every user message in the agent's own records, or in OpenCode's first request to its model, and what wrapped it."""
    texts, wrapper = [], ""
    session, transcript = database(home, "SELECT session,transcript FROM activity WHERE id=?", key)[0]
    if provider == "claude":
        for row in lines(transcript):
            content = (row.get("message") or {}).get("content")
            if row.get("type") == "user" and not row.get("isMeta"):
                texts.append(content if isinstance(content, str) else "".join(b.get("text", "") for b in content))
    if provider == "codex":
        for path in (Path.home() / ".codex/sessions").glob(f"*/*/*/rollout-*-{session}.jsonl"):
            for row in lines(path):
                item = (row.get("payload") or {}).get("item") or {}
                if item.get("type") == "UserMessage":
                    texts.append("".join(part.get("text", "") for part in item["content"]))
    if provider == "agy":
        for row in lines(transcript):
            if row.get("type") == "USER_INPUT":
                # agy puts what was typed in this block, then adds its own notes on the time and the settings.
                typed = re.fullmatch(r"<USER_REQUEST>\n(.*)\n</USER_REQUEST>(.*)", row["content"], re.S)
                texts.append(typed[1] if typed else row["content"])
                wrapper += typed[2] if typed else ""
    if provider == "opencode":
        for request in Model.requests:
            texts = ["".join([m["content"]] if isinstance(m["content"], str) else [p.get("text", "") for p in m["content"] or []])
                     for m in request["messages"] if m["role"] == "user"]
            # OpenCode also asks its model for a title, quoting the message.
            if any(text.startswith("Continue this work") for text in texts):
                break
    return [text for text in texts if text], wrapper


def trusted():
    projects = json.loads((Path.home() / ".claude.json").read_text()).get("projects", {})
    return {folder for folder, entry in projects.items() if entry.get("hasTrustDialogAccepted")}


def settled(key, env, states):
    """Wait for one of `states`, answering a trust question about the throwaway repository."""
    answered, deadline = False, time.time() + 300
    while time.time() < deadline:
        tab = terminal(key, env)
        # Claude is listed as Ready while it still asks for trust, so look at the screen first.
        if not answered and tab.get("terminalSocket"):
            shown = screen(tab["terminalSocket"], 2)
            if re.search(r"trust", shown, re.I) and re.search(r"No,\s*exit", shown):
                print(f"  {tab['provider']} asks whether to trust the throwaway repository: answering yes", flush=True)
                if re.search(r"❯\s*No", shown):
                    screen(tab["terminalSocket"], 2, b"\x1b[B")  # Claude preselects "No, exit".
                screen(tab["terminalSocket"], 3, b"\r")
                answered = True
                continue
        # A Codex tab can show Review for a moment as its turn starts, with this text in place of a reply.
        if tab.get("state") in states and "whether to trust" not in (tab.get("detail") or "") \
                and tab["detail"] != "Codex finished its turn.":
            return tab
        time.sleep(1)
    raise SystemExit(f"FAIL {key} never reached {states}: {tab}\n" + screen(tab["terminalSocket"], 2)[-1500:])


def main(root, port):
    home, project, config = root / "home", root / "project", root / "config/opencode"
    project.mkdir()
    config.mkdir(parents=True)
    (config / "opencode.json").write_text(json.dumps({"model": "probe/fixture", "providers": {"probe": {
        "env": ["MERIDIAN_PROBE_KEY"], "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": f"http://127.0.0.1:{port}/v1"}, "models": {"fixture": {}}}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN_", "CLAUDE")) and k != "BEADS_DIR"}
    env.update(MERIDIAN_HOME=str(home), PATH=os.pathsep.join([str(HELPERS), env["PATH"]]))
    loopback = dict(env, MERIDIAN_PROBE_KEY="fixture", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
                    NO_PROXY="localhost,127.0.0.1", **{f"XDG_{name}_HOME": str(root / name.lower())
                                                       for name in ("CONFIG", "CACHE", "DATA", "STATE")})
    (project / "note.txt").write_text("one\n")
    for args in (["init", "-qb", "main"], ["add", "."], ["-c", "user.name=Probe", "-c", "user.email=probe@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Start"]):
        subprocess.run(["git", "-C", str(project), *args], check=True)
    stream = bridge("create", "Change note.txt to PELICAN", str(project), "https://example.invalid/issues/7", "claude", env=env)
    (Path(json.loads(bridge("list", env=env))[0]["folder"]) / "note.txt").write_text("PELICAN\n")
    beads = dict(env, HOME=str(home), BEADS_DIR=str(home / ".beads"))
    task = subprocess.check_output(["bd", "create", "--parent", stream, "-t", "task", "--title", "Write PELICAN to note.txt",
                                    "--silent"], env=beads, text=True, stderr=subprocess.DEVNULL).split()[-1]
    subprocess.run(["bd", "close", task, "--reason", "Done"], env=beads, check=True, capture_output=True)
    keys, failed = [stream], False
    try:
        bridge("open", stream, env=env)
        settled(stream, env, ("Ready",))
        bridge("manager-tell", stream, "Reply with only the words HERON IS NEXT. Do not use any tools.", env=env)
        source = settled(stream, env, ("Review", "Needs you"))
        print("claude", stream, "replied:", repr(source["detail"]), flush=True)
        for provider in CHAIN:
            key = bridge("terminal-handoff", source["id"], provider, env=loopback if provider == "opencode" else env)
            keys.append(key)
            saved, = database(home, "SELECT prompt FROM substream_briefs WHERE stream=?", key)[0]
            tab = settled(key, env, ("Review", "Needs you"))
            prompts, wrapper = received(provider, home, key)
            conversation = saved.split("## Recent conversation\n", 1)[1]
            reply = " ".join(source["detail"].split("\n")[0].split())[:60]
            checks = {
                "the agent received the saved prompt once, whole, and no other message": prompts == [saved],
                "goal, reference, task, status and diff": all(part in saved for part in (
                    f"Change note.txt to PELICAN ({stream})", "Reference: https://example.invalid/issues/7",
                    "closed (1)\n- " + task, " M note.txt", "1 file changed")),
                # OpenCode keeps no transcript Meridian reads, so its tab's last activity stands in.
                f"the {source['provider']} conversation": "Last activity: " + reply in conversation if source["provider"] == "opencode"
                else conversation.startswith("<reference>\nUser: ") and "Agent: " + reply in conversation
                and "Last activity:" not in conversation.rsplit("\nAgent: ", 1)[-1],
                "the agent answered": tab["state"] == "Review",
            }
            failed |= not all(checks.values())
            print(f"\n{source['provider']} {source['id']} → {provider} {key}: {tab['state']}, prompt {len(saved)} characters")
            for name, ok in checks.items():
                print("  PASS" if ok else "  FAIL", name)
            if prompts != [saved]:
                print("  received:", repr(prompts))
            if wrapper:
                print("  the agent's own notes after it:", repr(wrapper))
            print("  conversation it was given:", repr(conversation[:160]), "…", repr(conversation[-260:]))
            print("  reply:", repr(tab["detail"][:300]), flush=True)
            if provider == CHAIN[0]:
                print("  the prompt as OpenCode sent it to its model:\n" + "\n".join("  | " + l for l in "\n".join(prompts).split("\n")))
            source = tab
        for key in keys[1:]:
            bridge("close-terminal", key, env=env)
        left = database(home, "SELECT stream FROM substream_briefs")
        failed |= bool(left)
        print("\nFAIL" if left else "\nPASS", "closing the tabs deleted their saved prompts:", left)
        keys = [stream]
    finally:
        for key in keys:
            bridge("close-terminal", key, env=env)
        forget_trust(root)
    return failed


if __name__ == "__main__":
    if len(sys.argv) > 2:
        folder = Path(sys.argv[2])
        folder.mkdir(mode=0o700)  # Refuses one that exists.
    else:
        folder = Path(tempfile.mkdtemp(prefix="mhl-", dir="/tmp"))
    sources = Path(__file__).resolve().parents[2] / "Sources"
    commit, changed = (subprocess.check_output(["git", "-C", str(sources), *args], text=True).split() for args in (
        ["rev-parse", "HEAD"], ["status", "--short"]))
    differ = [f.name for f in sources.glob("*.py") if f.read_bytes() != (BRIDGE.parent / f.name).read_bytes()]
    print(f"commit {commit[0]}, uncommitted changes: {bool(changed)}, bridge modules that differ from Sources: {differ}", flush=True)
    before = trusted()
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            result = main(folder.resolve(), server.server_port)
    finally:
        shutil.rmtree(folder)
        print("trust entries added to ~/.claude.json:", sorted(trusted() - before))
    sys.exit(result)
