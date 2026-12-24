"""Observe the private Codex app-server that powers the workstream's own TUI."""
import base64
import contextlib
import hashlib
import json
import os
import socket
import signal
import struct
import subprocess
import time

import activity_schema
import event_log
from generated_states import Reason, State
import manager_store
import pipeline_tracker as tracker
import workstream_log as trace
import workstream_links as links


class Client:
    """Synchronous JSON-RPC over the app-server's local Unix WebSocket."""
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(4)
        self.socket.connect(str(path))
        self.reader = self.socket.makefile("rb")
        self.sequence = 0
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self.socket.sendall(("GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                                 "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                                 f"Sec-WebSocket-Key: {key}\r\n\r\n").encode())
            if not self.reader.readline().startswith(b"HTTP/1.1 101 "):
                raise ValueError("Codex refused the local connection.")
            while self.reader.readline() not in (b"\r\n", b""):
                pass
            self.call("initialize", {"clientInfo": {"name": "meridian", "version": "1"}})
            self.send(1, b'{"method":"initialized"}')
        except BaseException:
            self.close()
            raise

    def close(self):
        self.reader.close()
        self.socket.close()

    def send(self, opcode, data):
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            size = bytes([128+n])
        elif n < 65536:
            size = b'\xfe'+struct.pack('!H', n)
        else:
            size = b'\xff'+struct.pack('!Q', n)
        self.socket.sendall(bytes([128+opcode])+size+mask+bytes(c ^ mask[i % 4] for i,c in enumerate(data)))

    def call(self, method, params):
        self.sequence += 1
        self.send(1, json.dumps(dict(id=self.sequence, method=method, params=params)).encode())
        message = bytearray()
        while True:
            head = self.reader.read(2)
            if len(head) != 2:
                raise ConnectionError("Codex disconnected.")
            tag, length = head
            opcode = tag & 15
            if length == 126:
                length, = struct.unpack('!H', self.reader.read(2))
            elif length == 127:
                length, = struct.unpack('!Q', self.reader.read(8))
            if length + len(message) > 64 * 1024 * 1024:
                raise ValueError("Codex response too large.")
            data = self.reader.read(length)
            if len(data) != length or opcode == 8:
                raise ConnectionError("Codex disconnected.")
            if opcode == 9:
                self.send(10, data)
            if opcode not in (0, 1):
                continue
            message.extend(data)
            if tag & 128:
                reply = json.loads(message)
                message.clear()
                if reply.get("id") == self.sequence and "method" not in reply:
                    if "error" in reply:
                        raise ValueError(reply["error"]["message"])
                    return reply["result"]


def endpoint(directory, key):
    return directory / ("codex-" + hashlib.sha256(key.encode()).hexdigest()[:16] + ".sock")


def failed(thread, turn):
    kind = thread["status"]["type"]
    return kind == "systemError" or bool(turn) and turn["status"] == "failed" and kind != "active"


def status(thread, turn):
    state = thread["status"]
    if "waitingOnApproval" in state.get("activeFlags", []):
        return State.NEEDS_YOU, "Codex is waiting for approval."
    if "waitingOnUserInput" in state.get("activeFlags", []):
        return State.NEEDS_YOU, "Codex has a question."
    if failed(thread, turn):
        return State.NEEDS_YOU, ((turn or {}).get("error") or {}).get("message") or "Codex encountered an error."
    if state["type"] == "active":
        return State.WORKING, "Codex is working on your request."
    if not turn:
        return State.READY, "Codex is ready for a prompt."
    if turn["status"] == "interrupted":
        return State.READY, "Turn interrupted."
    reply = next((i["text"] for i in reversed(turn["items"]) if i["type"] == "agentMessage"), "")
    return State.REVIEW, reply or "Codex finished its turn."


def observe_prompts(db, key, path, cache):
    """Consume complete user-message records, including follow-ups during an active turn."""
    if not path:
        return
    try:
        with open(path, "rb") as rollout:
            offset = cache.get(("offset", path), 0)
            if offset <= os.fstat(rollout.fileno()).st_size:
                rollout.seek(offset)
            offset = rollout.tell()
            for line in rollout:
                if not line.endswith(b"\n"):
                    break
                offset = rollout.tell()
                if b'"UserMessage"' not in line and b'"user_message"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(record, dict) or record.get("type") != "event_msg":
                    continue
                stamp = tracker.timestamp(record.get("timestamp"))
                if stamp < cache["started"]:
                    continue
                event = record.get("payload") or {}
                if event.get("type") == "user_message":
                    prompt = event.get("message", "")
                elif event.get("type") == "item_completed" and (event.get("item") or {}).get("type") == "UserMessage":
                    prompt = "".join(part["text"] for part in event["item"]["content"] if part["type"] == "text")
                else:
                    continue
                manager_store.record_user_prompt_time(db, key, prompt, now=stamp)
            cache[("offset", path)] = offset
    except OSError:
        return


def observe(client, db, key, previous, cache, capture_handoff=None, turn_started=None, *, bridge):
    ids = []
    cursor = None
    while True:
        page = client.call("thread/loaded/list", {"cursor": cursor})
        ids.extend(page["data"])
        cursor = page.get("nextCursor")
        if not cursor:
            break
    # Threads this process has observed: a turn already complete at a thread's first sighting is a replay.
    seen = cache.setdefault("pipeline:seen", set())
    for identity in ids:
        thread = client.call("thread/read", {"threadId": identity})["thread"]
        parent = thread.get("parentThreadId")
        if not parent and previous and identity != previous:
            continue
        latest = None
        new_turn = False
        if not parent:
            observe_prompts(db, key, thread.get("path"), cache)
            db.commit()  # Hooks wait for the write lock, and the calls to Codex below take a while.
        if thread["status"]["type"] == "active":
            idle = cache.pop(identity, None)
            cache.pop(("handoff", identity), None)
            if idle and not parent and turn_started:
                db.commit()  # It writes through its own connection.
                turn_started(key)
        else:
            params = {"threadId": identity, "limit": 1}
            try:
                page = client.call("thread/turns/list", dict(params, itemsView="notLoaded"))
            except ValueError as error:
                if "not materialized" not in str(error):
                    raise
                # A brand new, empty thread cannot be resumed after exit.
                if not parent:
                    with event_log.change(bridge, "codex", key, db=db):
                        db.execute(f"UPDATE activity SET state='{State.READY}',detail='Codex is ready for a prompt.' WHERE id=?", (key,))
                seen.add(identity)
                continue
            summary = next(iter(page["data"]), {})
            stamp = (summary.get("id"), summary.get("status"))
            if identity not in cache or cache[identity][0] != stamp:
                result = client.call("thread/turns/list", dict(params, itemsView="full"))
                latest = next(iter(result["data"]), None)
                cache[identity] = (stamp, latest)
                new_turn = True
            latest = cache[identity][1]
        state, detail = status(thread, latest)
        if not parent and state == State.REVIEW and capture_handoff and latest:
            receipt = cache.get(("handoff", identity))
            if new_turn and identity in seen:
                # The provider thread ID also identifies the implementation session in the handoff.
                with event_log.change(bridge, "codex", key, db=db):
                    db.execute("UPDATE activity SET session=? WHERE id=?", (identity, key))
                receipt = (latest["id"], capture_handoff(key, identity, detail))
                cache[("handoff", identity)] = receipt
            if receipt and receipt[0] == latest["id"]:
                state, detail = receipt[1]
        if parent:
            title = thread.get("agentNickname") or thread.get("name") or thread.get("preview") or "Codex subagent"
            db.execute("INSERT OR REPLACE INTO codex_children VALUES (?,?,?,?,?)",
                       (key,identity,title,thread.get("agentRole") or "Subagent",State.FINISHED if state==State.REVIEW else state))
        else:
            previous = identity
            with event_log.change(bridge, "codex", key, db=db):
                db.execute("UPDATE activity SET session=?,state=?,detail=? WHERE id=?", (identity,state,detail,key))
                if state == State.NEEDS_YOU and not thread["status"].get("activeFlags") and failed(thread, latest):
                    db.execute("INSERT OR REPLACE INTO agent_errors VALUES (?,?)", (key, detail))
                    activity_schema.remember_reason(db, key, detail, Reason.ERROR)
        if new_turn and latest:
            for item in latest["items"]:
                if item["type"] == "agentMessage":
                    links.collect(db,key,item["text"])
                elif item["type"] == "commandExecution" and item.get("exitCode") == 0:
                    links.tool_result(db,key,"Bash",{"command":item["command"]},item.get("aggregatedOutput") or "",thread["cwd"])
                    if not parent and identity in seen:
                        # Commit first: a failing tracker rolls back, and must not take Codex state with it.
                        db.commit()
                        tracker.guarded(db, None, tracker.command_event, db, key, item["command"],
                                        item.get("aggregatedOutput") or "", time.time())
        db.commit()
        seen.add(identity)
    for child, in db.execute(f"SELECT id FROM codex_children WHERE stream=? AND state IN ('{State.WORKING}','{State.NEEDS_YOU}')", (key,)).fetchall():
        if child not in ids:
            db.execute(f"UPDATE codex_children SET state='{State.OFFLINE}' WHERE stream=? AND id=?", (key,child))
    db.commit()
    return previous


def server_command(path, guide, beads, read_only=False):
    # A question's sandbox cannot write anywhere, and a denied write fails instead of asking.
    sandbox = (["-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"'] if read_only
               else ["-c", "sandbox_workspace_write.writable_roots=" + json.dumps([str(beads)])])
    return ["codex", "-c", "developer_instructions=" + json.dumps(guide), *sandbox, "app-server",
            "--listen", "unix://" + str(path)]


def tui_command(path, previous, prompt, read_only=False):
    args = ["codex", "--remote", "unix://" + str(path)]
    if read_only:
        # The TUI starts the threads, so it carries the same policy as the server.
        args += ["-s", "read-only", "-a", "never"]
    if previous:
        args += ["resume", previous]
    elif prompt:
        args.append(prompt)
    return args


def run(key, db, directory, beads, guide, capture_handoff=None, *, read_only=False, prompt=None,
        turn_started=None, bridge):
    path = endpoint(directory,key)
    started = time.time()
    path.unlink(missing_ok=True)
    previous = db.execute("SELECT session FROM activity WHERE id=?", (key,)).fetchone()[0]
    def shutdown(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGHUP, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    trace.record("starting Codex app-server")
    server = subprocess.Popen(server_command(path, guide, beads, read_only), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        trace.record(f"waiting for Codex socket server_pid={server.pid}")
        for _ in range(200):
            if path.exists():
                break
            if server.poll() is not None:
                raise ValueError("Codex app-server failed to start. Check your Codex CLI installation.")
            time.sleep(.05)
        else:
            raise ValueError("Timed out starting the Codex app-server.")
        if not previous:
            import linear_workstreams
            import substreams
            prompt = linear_workstreams.initial_prompt(db, key) or substreams.initial_prompt(db, key) or prompt
        args = tui_command(path, previous, prompt, read_only)
        trace.record("Codex socket ready, starting TUI")
        tui = subprocess.Popen(args)
        trace.record(f"Codex TUI started pid={tui.pid}")
        try:
            cache = {"started": started}
            while tui.poll() is None and server.poll() is None:
                try:
                    with contextlib.closing(Client(path)) as client:
                        while tui.poll() is None:
                            previous = observe(client,db,key,previous,cache,capture_handoff,turn_started,bridge=bridge)
                            time.sleep(1)
                except (OSError, ValueError, EOFError, struct.error) as error:
                    with event_log.change(bridge, "codex", key, db=db):
                        db.execute(f"UPDATE activity SET detail=? WHERE id=? AND state='{State.READY}'",
                                   ("Waiting for Codex session: "+str(error),key))
                    time.sleep(.5)
        finally:
            if tui.poll() is None:
                tui.terminate()
            tui.wait()
    finally:
        server.terminate()
        server.wait()
        path.unlink(missing_ok=True)
