"""`meridian hook` against `streams.py hook`: the same calls to both programs get the same answers.

The gates are compared in two ways. A few hundred calls go through the built program and through streams.hook. Thousands
of generated ones go through the same Rust function in one process (core/crates/cli/examples/gates.rs) and through the
Python functions. An answer that lets through more than Python's is reported first and on its own.

The programs are built here with cargo. Without cargo the module is skipped, except on CI, where it fails.
"""
import collections
import concurrent.futures
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_manager
import test_researcher
import test_workstream_terminals as fixture

streams, manager = fixture.streams, fixture.streams.manager
ROOT = Path(__file__).resolve().parents[1]
DENIED, ALLOWED = test_researcher.DENIED, test_researcher.ALLOWED
KEY_COMMANDS = test_manager.LinearWritesTests.KEY_COMMANDS
GATED = ("PreToolUse", "PermissionRequest", "PermissionDenied")
GENERATED = int(os.environ.get("MERIDIAN_GENERATED") or 20_000)
HELLO = b'{"hello":1}\n'
PROGRAM = GATES = HOME = None


def setUpModule():
    global PROGRAM, GATES, HOME
    cargo = shutil.which("cargo") or shutil.which("cargo", path=str(Path.home() / ".cargo/bin"))
    if not cargo:
        if os.environ.get("CI"):
            raise RuntimeError("CI must compare the two programs, and cargo is missing.")
        raise unittest.SkipTest("cargo is not installed")
    built = subprocess.run([cargo, "build", "--locked", "-j", "4", "-p", "meridian-cli", "--bins", "--examples"],
                           cwd=ROOT / "core", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if built.returncode:
        raise RuntimeError(built.stdout)
    target = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "core/target") / "debug"
    PROGRAM, GATES, HOME = target / "meridian", target / "examples/gates", target / "examples/home"


def call(tool, tool_input, name="PreToolUse", **fields):
    return dict(dict(session_id="sid", hook_event_name=name, tool_name=tool, tool_input=tool_input), **fields)


def bash(command, name="PreToolUse", **fields):
    return call("Bash", {"command": command}, name, **fields)


# Every tool call of test_researcher.py and test_manager.py, and inputs of the wrong type.
TOOLS = [(tool, {}) for tool in ("ExitPlanMode", "Edit", "Write", "NotebookEdit", "MultiEdit", "Monitor", "SomeNewTool",
                                 "mcp__github__create_pull_request", "mcp__playwright__browser_click",
                                 "AskUserQuestion", "", "mcp__get_x", "mcp__a__b__GET_x", "MCP__a__get_x", "mcp____get_")]
TOOLS += [(tool, {"file_path": "a"}) for tool in ("Read", "Grep", "Glob", "WebFetch", "WebSearch", "Task", "Write",
                                                  "mcp__linear__get_issue", "mcp__github__list_pull_requests")]
TOOLS += [test_manager.LinearWritesTests.WRITE, ("mcp__plugin_linear_linear__save_issue", {"id": "ABC-1", "state": "Done"})]
TOOLS += [("Bash", value) for value in ({}, "ls", None, [], 0, {"command": None}, {"command": ""}, {"command": 0},
                                        "security -s local.meridian.linear")]
COMMANDS = DENIED + ALLOWED + list(KEY_COMMANDS) + [
    "make dist", "make clean", "make", "rm -rf ~/x", "npm test", "psql -c 'DROP TABLE x'", "x" * 1000,
    "curl -s https://api.linear.app/graphql -d @body.json"]
# Values Python prints before it looks for the key: only Python judges those.
UNPRINTED = [call("Bash", value) for value in ({"command": ["security", "local.meridian.linear"]}, {"command": 5},
                                               ["linear-ask"], {"command": {"a": "linear-share"}}, True)]


def python_verdict(event, marked, question):
    """What streams.hook does with its gates' answer, in one word. `question` None: the lookup fails."""
    def lookup(key):
        if question is None:
            raise RuntimeError
        return question
    kept, streams.question_stream = streams.question_stream, lookup  # patch.object is slow for 100,000 calls.
    try:
        held = streams.question_gate("t", event, marked)
        if held is not None and held.output is not None:
            return "refuse"
        held = held if held is not None else manager.key_access(event)
    except Exception:
        return "hold" if event["hook_event_name"] == "PreToolUse" else "python"
    finally:
        streams.question_stream = kept
    return "open" if held is None else "hold" if held.output is not None else "owner"


STRICT = {"open": 0, "owner": 1, "hold": 2, "refuse": 3}


class GateTests(unittest.TestCase):
    """The Rust function against the Python functions."""

    def compare(self, cases):
        """Judge (event, marked, question) cases on both sides; returns the verdicts both gave, counted."""
        text = "".join(json.dumps(dict(event=event, marked=marked, question=question)) + "\n"
                       for event, marked, question in cases)
        done = subprocess.run([str(GATES)], input=text, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        answers = done.stdout.split()
        self.assertEqual(len(answers), len(cases))
        looser, other, both = [], [], collections.Counter()
        for (event, marked, question), rust in zip(cases, answers):
            python = python_verdict(event, marked, question)
            if rust == python:
                both[python] += 1
            elif rust != "python" and STRICT[rust] < STRICT.get(python, 9):
                looser.append((python, rust, event))
            else:
                other.append((python, rust, event))
        self.assertEqual(looser[:20], [], f"{len(looser)} calls get more from Rust than from Python (python, rust, event)")
        self.assertEqual(other[:20], [], f"{len(other)} calls get another answer (python, rust, event)")
        return both

    def test_every_call_of_the_python_tests(self):
        events = [call(tool, value, name) for tool, value in TOOLS for name in GATED + ("PostToolUse", "Stop")]
        events += [bash(command, name) for command in COMMANDS for name in GATED + ("PostToolUse",)]
        events += [call(tool, {}) for tool in (None, 5, 0, ["Read"], {"Read": 1}, True)]
        events += [dict(session_id="sid", hook_event_name=name) for name in (None, 5, "", *GATED)]
        both = self.compare([(event, marked, question) for event in events
                             for marked, question in ((True, None), (False, True), (False, False), (False, None))])
        self.assertGreater(min(both[word] for word in STRICT), 20, both)

    def test_values_python_would_print_are_left_to_python(self):
        text = "".join(json.dumps(dict(event=event, marked=False, question=False)) + "\n" for event in UNPRINTED)
        done = subprocess.run([str(GATES)], input=text, capture_output=True, text=True)
        self.assertEqual(done.stdout.split(), ["python"] * len(UNPRINTED))

    def test_every_allowed_name_and_option(self):
        """Each entry of Python's lists alone, so that one missing or extra on the Rust side shows."""
        commands = []
        for program, subcommands in streams.READ_ONLY_COMMANDS.items():
            for sub in [None, "x", *sorted(subcommands or ())]:
                words = [program] + ([sub] if sub else [])
                commands += [" ".join(words), " ".join(words + ["*"]), " ".join(words + ["-n", "1p"])]
            for option in sorted({option for options in streams.DENIED_ARGUMENTS.values() for option in options}):
                for arg in [option[:end] for end in range(1, len(option) + 1)] + [option + "=x", option + "x"]:
                    commands += [f"{program} {arg} f", f"{program} log {arg} f", f"{program} show {arg}"]
        for option in (*streams.GIT_OPTIONS, "-C", "-c", "--git-dir=x", "--paginate", "-p"):
            commands += [f"git {option} log", f"git {option} x log", f"git {option}", f"git log {option}"]
        for operator in ("|", "||", "&&", ";", "&", "|&", ";;", "(", ")", "<(", "<<", "<<<", "<>", ">", ">>", "&>", "&>>",
                         ">|", ">&", "<", "<&", "&&&", ">>>", ";&"):
            for target in ("/dev/null", "1", "2", "3", "f", "ls", ""):
                commands += [f"ls {operator} {target}", f"ls{operator}{target}", f"ls 2{operator}{target} | wc -l",
                             f"{operator} {target}", f"ls '{operator}' {target}", f"ls \\{operator} {target}"]
        for first in ("", "1", "$", "/a/", "/a", "a", "12,", "/a\\/", "/a\\\\/", "//", "/[/"):
            for second in ("", ",", ",2", ",$", ",/b/", ",x", ",/w x/", ",/b\\/"):
                commands += [f"sed -n '{first}{second}{end}' f" for end in ("p", "q", "w", "pq", "", "p;p")]
        commands += [f'grep "a{end}" f' for end in ("\\\\", '\\"', "\\$", "\\`", "\\", "\\n", "\\\\\\\\")]
        for flag in ("-n", "--quiet", "--silent", "-E", "-r", "-i", "-e", "-f", "-s", "-ni", "--posix"):
            commands += [f"sed {flag} 1p f", f"sed 1p f {flag}"]
        tools = sorted(streams.READ_ONLY_TOOLS) + [tool.lower() for tool in sorted(streams.READ_ONLY_TOOLS)]
        tools += [f"mcp__s__{read}{rest}" for read in streams.MCP_READS for rest in ("", "x")]
        tools += [f"mcp__s__{read[:-1]}" for read in streams.MCP_READS]
        self.compare([(bash(command), True, None) for command in commands]
                     + [(call(tool, {}), True, None) for tool in tools])

    def test_generated_commands(self):
        seed = int(os.environ.get("MERIDIAN_SEED") or 20261224)
        commands = Commands(random.Random(seed))
        cases = [(bash(commands.next()), True, None) for _ in range(GENERATED)]
        asked = self.compare(cases)
        keys = self.compare([(bash(commands.next_key()), False, False) for _ in range(GENERATED // 4)])
        print(f"\n{GENERATED} generated question commands: {dict(asked)}; {GENERATED // 4} key commands: {dict(keys)}; "
              f"seed {seed}", file=sys.stderr)
        # Commands that one side of the comparison always refuses would prove nothing.
        self.assertGreater(min(asked["owner"], asked["refuse"]), GENERATED // 10)
        self.assertGreater(min(keys["open"], keys["hold"]), GENERATED // 40)

    def test_every_character_python_treats_specially(self):
        """Python's answer depends on Unicode tables that Rust has in another version: never the looser way."""
        letters = {c for name in ("local.meridian.linear", "linear-ask", "linear-share") for c in name}
        cases, spaces = [], 0
        for code in range(0x110000):
            char = chr(code)
            if 0xD800 <= code < 0xE000:
                continue
            if char.isalnum() or code < 256:
                cases.append((bash(f"echo ${char}"), True, None))
            if char.isspace() or code < 256:
                spaces += char.isspace()
                cases += [(bash(f"ls{char}f"), True, None), (bash(f"x linear-{char}ask"), False, False)]
            folded = {char.lower(), char.upper(), char.casefold(), char.lower()[0], char.upper()[0]}
            if code > 127 and folded & (letters | {c.upper() for c in letters}):
                for name in ("local.meridian.linear", "linear-ask", "linear-share"):
                    cases += [(bash("x " + name.replace(c, char)), False, False) for c in sorted(set(name))]
                cases += [(call("mcp__s__" + read.replace(c, char), {}), True, None)
                          for read in streams.MCP_READS for c in sorted(set(read))]
        self.assertGreater(spaces, 25)
        self.assertGreater(self.compare(cases)["refuse"], 100_000)

    def test_digits_outside_ascii_are_refused(self):
        # Python's \d takes them in a sed address, and sed does not. Rust is stricter here on purpose.
        event = bash("sed -n '\u0661p' f")
        self.assertEqual(python_verdict(event, True, None), "owner")
        done = subprocess.run([str(GATES)], input=json.dumps(dict(event=event, marked=True, question=None)) + "\n",
                              capture_output=True, text=True)
        self.assertEqual(done.stdout.split(), ["refuse"])


SUPPORT = "{home}/Library/Application Support"


class HomeTests(unittest.TestCase):
    """The folder decides which database the question gate reads: home::find against meridian_paths.data_root."""

    # What is in Application Support: Meridian and Muxteroid as a folder, a file or a link to the other or to itself.
    FOLDERS = {"none": {}, "current": {"Meridian": "folder"}, "old": {"Muxteroid": "folder"},
               "separate": {"Meridian": "folder", "Muxteroid": "folder"},
               "moved": {"Meridian": "folder", "Muxteroid": "Meridian"},
               "current links to old": {"Muxteroid": "folder", "Meridian": "Muxteroid"},
               "a move that was stopped": {"Muxteroid": "folder", "Meridian": "Meridian"},
               "old is a file": {"Meridian": "folder", "Muxteroid": "file"}}
    VALUES = [None, "", "chosen", "./chosen", "../work/chosen", "missing", "~", "~/chosen", "~nobody/x", "{work}/chosen",
              "{work}/chosen/", "{work}/link", "{work}/file", "{work}/missing", " ",
              *(f"{SUPPORT}/{name}{end}" for name in ("Meridian", "Muxteroid") for end in ("", "/", "/.", "/../Meridian")),
              f"{SUPPORT}//Meridian", "../home/Library/Application Support/Meridian",
              "../home/Library/Application Support/Muxteroid"]

    def compare(self, folders, current, old, home="{home}"):
        """One environment in fresh folders: Rust first, because Python creates and moves them. Returns Rust's answer."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            support, work = root / "home/Library/Application Support", root / "work"
            for folder in (support, work / "chosen", root / "home/chosen", work / "~/chosen"):  # The last has ~ as its name.
                folder.mkdir(parents=True)
            (work / "link").symlink_to("chosen")
            (work / "file").touch()
            for name, kind in self.FOLDERS[folders].items():
                if kind == "folder":
                    (support / name).mkdir()
                elif kind == "file":
                    (support / name).touch()
                else:
                    (support / name).symlink_to(kind)
            values = dict(HOME=home, MERIDIAN_HOME=current, MUXTEROID_HOME=old)
            values = {name: value.format(home=root / "home", work=work) for name, value in values.items() if value is not None}
            found = subprocess.run([str(HOME)], env=values, cwd=work, capture_output=True, check=True).stdout.decode()
            kept, here = dict(os.environ), os.getcwd()
            try:
                os.chdir(work)
                for name in ("MERIDIAN_HOME", "MUXTEROID_HOME"):
                    os.environ.pop(name, None)
                os.environ.update(values)
                expected = streams.meridian_paths.data_root()[0].absolute()
            except (ValueError, OSError, RuntimeError):
                expected = None  # The bridge ends with an error, so Rust must leave the event to it.
            finally:
                os.chdir(here)
                os.environ.clear()
                os.environ.update(kept)
            if found:
                self.assertIsNotNone(expected, found)
                self.assertTrue(os.path.samefile(found, expected), (found, str(expected)))
            return bool(found)

    def test_every_folder_is_pythons_or_left_to_python(self):
        found = collections.Counter()
        for folders in self.FOLDERS:
            pairs = [(value, None) for value in self.VALUES] + [("", value) for value in self.VALUES]
            pairs += [(None, value) for value in self.VALUES]
            pairs += [("{work}/chosen", "{work}/link"), ("missing", "{work}/chosen"), (f"{SUPPORT}/Meridian", "chosen"),
                      (f"{SUPPORT}/Muxteroid", "chosen"), ("~", "chosen")]
            for current, old in pairs:
                with self.subTest(folders=folders, MERIDIAN_HOME=current, MUXTEROID_HOME=old):
                    found[folders, self.compare(folders, current, old)] += 1
        # Always leaving it to Python would pass as well, so the ordinary cases must be answered here.
        for folders in self.FOLDERS:
            self.assertGreater(found[folders, True], 10, folders)
        for folders, current in (("current", None), ("current", ""), ("moved", None), ("current", f"{SUPPORT}/Meridian"),
                                 ("moved", f"{SUPPORT}/Muxteroid"), ("separate", f"{SUPPORT}/Muxteroid"),
                                 ("current", "chosen")):
            with self.subTest(folders=folders, MERIDIAN_HOME=current):
                self.assertTrue(self.compare(folders, current, None))

    def test_a_home_that_is_empty_or_relative_is_left_to_python(self):
        for home in ("", "relative"):
            with self.subTest(HOME=home):
                self.assertFalse(self.compare("current", None, None, home=home))


class Commands:
    """Shell commands near the border between allowed and denied."""
    WORDS = ["f", "a.py", "'a b'", '"a b"', "Sources/*.py", "HEAD~1", "'HEAD@{1}'", "-n", "-5", "-la", "--oneline", "--",
             "-name", "'*.py'", "'1,20p'", "'/a/,$p'", "'/a\\/,/w x/p'", "$=_", "1p", "s/a/b/w", "$HOME", "'$HOME'", "\\$X", '"$X"', '"a$"', "a?b", "[ab]",
             "{a,b}", "a{1}", "'{a,b}'", "\\{a,b", "x{a..b}", "''", '""', "é", "=", "-", "!", "#x", "~", "1", "2"]
    OPERATORS = ["|", "||", "&&", ";", "&", "|&", ">", ">>", "2>", "&>", ">&", "<", "<<", "(", ")", "\n", "\\\n", "\t",
                 "2>/dev/null", "2>&1", "</dev/null", "&>/dev/null", ">|"]
    PIECES = ["'", '"', "\\", "`", "$", "$(", "${", "{", "}", ",", "..", "*", "?", "[", " ", "\t", "\n", "\r", "\x0b", "\x0c",
              "\x1c", "\x7f", "\u00a0", "\u2028", ">", "<", "|", "&", ";", "(", ")", "-", "=", "~", "#", "!", "é"]

    def __init__(self, chance):
        self.chance = chance
        self.programs = sorted(streams.READ_ONLY_COMMANDS)
        self.options = sorted({option for options in streams.DENIED_ARGUMENTS.values() for option in options})

    def next(self):
        pick = self.chance.random()
        text = self.built() if pick < 0.5 else self.chance.choice(DENIED + ALLOWED + ALLOWED)
        if pick > 0.9:
            text += self.chance.choice([" | ", " && ", "; ", " "]) + self.chance.choice(DENIED + ALLOWED)
        for _ in range(self.chance.choice([0, 0, 1, 1, 2, 4])):
            text = self.mutated(text)
        return text

    def next_key(self):
        text = self.chance.choice(KEY_COMMANDS + ("x linear-ask", "x linear-share y", "local.meridian.linear"))
        for _ in range(self.chance.choice([1, 2, 4, 8])):
            text = self.mutated(text)
        return text

    def built(self):
        parts = []
        for _ in range(self.chance.choice([1, 1, 1, 2, 3])):
            program = self.chance.choice(self.programs + ["rm", "sort", "find", "rg", "git", "git", "sed", "tee"])
            words = [program]
            subcommands = streams.READ_ONLY_COMMANDS.get(program)
            if program == "git" and self.chance.random() < 0.3:
                words += self.chance.choice([["-C", "repo"], ["-C"], ["--no-pager"], ["-P"], ["-c", "a=b"], ["--git-dir=x"]])
            if subcommands and self.chance.random() < 0.9:
                words.append(self.chance.choice(sorted(subcommands) + ["commit"]))
            if program == "sed" and self.chance.random() < 0.8:
                words += [self.chance.choice(["-n", "-n", "-E", "-i", "--quiet"]), self.chance.choice(["1p", "'1,$p'", "/x/q", "1d"])]
            words += self.chance.choices(self.WORDS, k=self.chance.choice([0, 1, 1, 2, 3]))
            if self.chance.random() < 0.25:
                option = self.chance.choice(self.options)
                words.append(option[:self.chance.randint(1, len(option))] + self.chance.choice(["", "", "=x", "x"]))
            parts.append(" ".join(words))
        text = parts[0]
        for part in parts[1:]:
            text += " " + self.chance.choice(["|", "|", "&&", ";"] + self.OPERATORS) + " " + part
        return text + self.chance.choice(["", "", "", " 2>/dev/null", " 2>&1", " > f", " < f", " &"])

    def mutated(self, text):
        at = self.chance.randint(0, len(text))
        end = min(len(text), at + self.chance.randint(1, 6))
        kind = self.chance.randrange(6)
        if kind == 0:
            return text[:at] + self.chance.choice(self.PIECES) + text[at:]
        if kind == 1:
            return text[:at] + text[end:]
        if kind == 2:
            quote = self.chance.choice("'\"")
            return text[:at] + quote + text[at:end] + quote + text[end:]  # Quotes spliced into a word.
        if kind == 3:
            return text[:at] + "\\" + self.chance.choice(["", "\n"]) + text[at:]
        if kind == 4:
            return text[:at] + " " + self.chance.choice(self.OPERATORS + self.WORDS + self.options) + " " + text[at:]
        return text[:at] + text[at:end].swapcase() + text[end:]


class Core:
    """A stand-in for `meridian serve` that keeps what it is sent and behaves as `reply(message)` says."""

    def __init__(self, home, reply):
        self.reply, self.messages, self.open = reply, [], []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(home / "core.sock"))
        self.server.listen(64)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                peer, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.talk, args=(peer,), daemon=True).start()

    def talk(self, peer):
        self.open.append(peer)
        with contextlib.suppress(OSError, ValueError):
            lines = peer.makefile("rb")
            hello, message = lines.readline(), json.loads(lines.readline())
            self.messages.append((hello, message))
            answer = self.reply(message)
            if answer is None:
                return  # Silent: the connection stays open.
            peer.sendall(answer)
        with contextlib.suppress(OSError):
            peer.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.server.close()
        for peer in self.open:
            peer.close()


def done(output=None):
    return lambda message: HELLO + json.dumps(dict(done=output)).encode() + b"\n"


STUB = """import json, os, signal, sys, time
if os.path.exists(os.environ["HOME"] + "/wait"):
    number = int(open(os.environ["HOME"] + "/wait").read() or signal.SIGTERM)
    signal.signal(number, lambda *a: sys.exit("stopped"))
    open(os.environ["HOME"] + "/waiting", "w").close()
    time.sleep(60)
data = sys.stdin.buffer.read()
with open(os.environ["HOME"] + "/ran", "a") as log:
    log.write(json.dumps([os.getpid(), sys.argv[1:], data.decode("latin-1")]) + "\\n")
print(json.dumps({"stub": sys.argv[1:]}))
if "MERIDIAN_JUDGED" in os.environ:
    print('{"judged":true}')
sys.exit(0 if b"PreToolUse" in data else 3)
"""
WAIT = 1  # How long a hook waits for the core.


class ProgramCase(unittest.TestCase):
    """The built program, in a bundle and a home of its own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.user = self.root / "m", self.root / "u"
        self.home.mkdir(mode=0o700)
        self.user.mkdir()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.user), MERIDIAN_HOME=str(self.home))
        self.program = self.bundle("app", ROOT / "Sources")
        (self.root / "stub").mkdir()
        (self.root / "stub/streams.py").write_text(STUB)
        self.stubbed = self.bundle("stubbed", self.root / "stub")
        with patch.object(streams, "ROOT", self.home), contextlib.closing(streams.database()) as db, db:
            for key, stream in (("t-1", "t-1"), ("t-q", "question"), ("t-2", "question")):
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')", (key, stream))
                db.execute("INSERT INTO activity VALUES (?,'sid','Working','Busy',NULL)", (key,))
            streams.manager_store.mark_question(db, "question")

    def bundle(self, name, resources):
        helpers = self.root / name / "Helpers"
        helpers.mkdir(parents=True)
        shutil.copy2(PROGRAM, helpers / "meridian")
        (self.root / name / "Resources").symlink_to(resources)
        return helpers / "meridian"

    def owned(self):
        """The core takes the tables over, and ends."""
        core = subprocess.Popen([str(self.program), "serve"], env=self.env, stdin=subprocess.PIPE)
        self.until(lambda: self.status() == "Running\n")
        core.communicate(timeout=30)
        self.assertEqual(self.status(), "Not running\n")
        (self.home / "core.sock").unlink()

    def status(self, command="status"):
        return subprocess.run([str(self.program), command], env=self.env, capture_output=True, text=True).stdout

    def core(self, reply):
        core = Core(self.home, reply)
        self.addCleanup(core.close)
        return core

    def run_program(self, event, key="t-1", *mode, program=None):
        data = event if isinstance(event, bytes) else json.dumps(event).encode()
        return subprocess.run([str(program or self.program), "hook", key, "sid", *mode], input=data, env=self.env,
                              capture_output=True, timeout=60)

    def run_python(self, event, key="t-1", *mode, bridge=ROOT / "Sources/streams.py"):
        data = event if isinstance(event, bytes) else json.dumps(event).encode()
        return subprocess.run(["/usr/bin/python3", str(bridge), "hook", key, "sid", *mode],
                              input=data, env=self.env, capture_output=True, timeout=60)

    def stub_runs(self):
        path = self.user / "ran"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def until(self, condition):
        """Python may still be recording a held call when the hook has ended."""
        end = time.monotonic() + 30
        while not condition() and time.monotonic() < end:
            time.sleep(0.02)

    def spooled(self):
        folder = self.home / "spool"
        return sorted(folder.iterdir()) if folder.exists() else []

    def permission(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode()
        return json.loads(text)["hookSpecificOutput"].get("permissionDecision") if text.strip() else None


class ProgramTests(ProgramCase):
    # The same answers.

    def in_process(self, event, *mode):
        out = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(out):
            streams.hook("t-1", "sid", *mode)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_every_call_of_the_python_tests(self):
        cases = [(call(tool, value), mode) for tool, value in TOOLS for mode in ((), ("question",))]
        cases += [(bash(command), mode) for command in COMMANDS for mode in ((), ("question",))]
        other = [(bash(command, name, session_id="after-clear"), mode) for name in GATED + ("PostToolUse",)
                 for command in KEY_COMMANDS + ("make", "ls") for mode in ((), ("question",))]
        cases += other
        cases += [(bash(command, name), ()) for command in KEY_COMMANDS for name in GATED]
        chance = Commands(random.Random(7))
        cases += [(bash(chance.next()), ("question",)) for _ in range(150)]
        for event, _ in cases:
            event.setdefault("session_id", "sid")
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        with patch.object(streams, "ROOT", self.home), patch.object(manager, "review", return_value=manager.NOTHING):
            expected = [self.in_process(event, *mode) for event, mode in cases]
        core = self.core(done())
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda case: self.run_program(case[0], "t-1", *case[1]), cases))
        wrong = [(event, mode, answer, result.stdout) for (event, mode), answer, result in zip(cases, expected, results)
                 if result.returncode or [json.loads(line) for line in result.stdout.splitlines()] != answer]
        self.assertEqual(wrong[:10], [], f"{len(wrong)} of {len(cases)} answers differ")
        answers = collections.Counter(json.dumps(answer)[:80] for answer in expected)
        self.assertEqual(len(answers), 3, answers)  # Nothing, deny and ask.
        # A session other than the argument's: the gates answer as ever, and the core hears only of what they refused.
        self.assertEqual({event["session_id"] for event, _ in other}, {"after-clear"})
        self.assertEqual(len({json.dumps(answer)[:80] for case, answer in zip(cases, expected) if case in other}), 3)
        self.assertEqual({message["hook"]["event"]["session_id"] for _, message in core.messages if not message.get("refused")}, {"sid"})
        refused = [json.loads(result.stdout) for (_, mode), result in zip(cases, results) if mode and b'"deny"' in result.stdout]
        logged = [message["hook"]["decision"] for _, message in core.messages if message.get("refused")]
        self.assertEqual(sorted(map(json.dumps, logged)), sorted(json.dumps(dict(state=None, detail=None, output=output)) for output in refused))

    def test_both_programs_side_by_side(self):
        self.core(lambda message: HELLO + b'{"python":true}\n')
        half = b'{"session_id":"sid","hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"linear-ask \\ud800"}}'
        cases = [(bash("make"), "t-1"), (bash("make"), "t-q"), (bash("ls"), "t-2"), (bash("make"), "t-1", "question"),
                 (bash(KEY_COMMANDS[1]), "t-1"), (bash(KEY_COMMANDS[1], "PermissionRequest"), "t-1"), (half, "t-1"),
                 (UNPRINTED[0], "t-1"), (bash("make"), "unknown"),
                 (dict(session_id="sid", hook_event_name="SessionStart", source="startup"), "t-1"),
                 (dict(session_id="sid", hook_event_name="NoSuchEvent"), "t-1")]
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            python = list(pool.map(lambda case: self.run_python(*case), cases))
            rust = list(pool.map(lambda case: self.run_program(*case), cases))
        for case, expected, found in zip(cases, python, rust):
            with self.subTest(case=case):
                self.assertEqual((found.returncode, found.stdout.strip() and json.loads(found.stdout)),
                                 (expected.returncode, expected.stdout.strip() and json.loads(expected.stdout)))
        self.assertEqual([self.permission(result) for result in rust[:9]],
                         [None, "deny", None, "deny", "ask", None, "ask", "ask", None])

    # What the database says.

    def test_a_question_is_found_without_the_wal_files_and_leaves_them(self):
        self.core(done())
        files = [self.home / ("activity.sqlite" + suffix) for suffix in ("-wal", "-shm")]
        for file in files:
            file.unlink(missing_ok=True)
        for _ in range(2):
            self.assertEqual(self.permission(self.run_program(bash("make"), "t-q")), "deny")
            self.assertEqual(self.permission(self.run_program(bash("make"), "t-1")), None)
            self.assertEqual([file.exists() for file in files], [True, True])  # Read-only readers need them.
        with contextlib.closing(sqlite3.connect((self.home / "activity.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM activity").fetchone(), (3,))

    def test_a_terminal_that_moves_between_questions_stays_one(self):
        """It belongs to a question in every state of the database, so no call may see it outside of one."""
        self.core(done())
        stop = threading.Event()
        moves = []

        def move():
            with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite", isolation_level=None, timeout=30)) as db:
                names = ["question", "another"]
                while not stop.is_set():
                    names.reverse()
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE workstream_terminals SET stream=? WHERE id='t-q'", (names[0],))
                    db.execute("DELETE FROM manager_settings WHERE key=?", ("question:" + names[1],))
                    streams.manager_store.mark_question(db, names[0])
                    db.execute("COMMIT")
                    moves.append(names[0])
        writer = threading.Thread(target=move)
        writer.start()
        try:
            with concurrent.futures.ThreadPoolExecutor(3) as pool:
                answers = list(pool.map(lambda _: self.permission(self.run_program(bash("make"), "t-q")), range(300)))
        finally:
            stop.set()
            writer.join()
        self.assertEqual(collections.Counter(answers), {"deny": 300})
        self.assertGreater(len(moves), 300)

    def test_a_writer_does_not_delay_the_gate(self):
        self.core(done())
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite", isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE activity SET detail='x'")
            started = time.monotonic()
            self.assertEqual(self.permission(self.run_program(bash("make"), "t-q")), "deny")
            self.assertLess(time.monotonic() - started, 5)

    def test_a_broken_database_holds_a_call(self):
        self.core(done())
        (self.home / "activity.sqlite").write_bytes(b"not a database" * 100)
        for suffix in ("-wal", "-shm"):
            (self.home / ("activity.sqlite" + suffix)).unlink(missing_ok=True)
        self.assertEqual(self.permission(self.run_program(bash("ls"))), "ask")
        self.assertEqual(self.permission(self.run_program(bash("make"), "t-1", "question")), "deny")
        # The same event on the way to the Manager is Python's.
        self.run_program(bash("ls", "PermissionRequest"), program=self.stubbed)
        self.assertEqual(len(self.stub_runs()), 1)

    def test_a_missing_database_is_pythons(self):
        for file in self.home.glob("activity.sqlite*"):
            file.unlink()
        self.assertEqual(self.permission(self.run_program(bash(KEY_COMMANDS[0]))), "ask")
        self.assertTrue((self.home / "activity.sqlite").exists())

    # The core.

    def test_the_core_answers(self):
        output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "caf\u00e9"}}
        core = self.core(done(output))
        event = dict(session_id="sid", hook_event_name="UserPromptSubmit", prompt="private", cwd="/private",
                     transcript_path="/t.jsonl")
        result = self.run_program(event, program=self.stubbed)
        self.assertEqual((result.returncode, json.loads(result.stdout)), (0, output))
        (hello, message), = core.messages
        self.assertEqual(hello, HELLO)
        self.assertRegex(message["id"], r"^\d{10}\.\d{6}-\d+$")
        line = message["hook"]
        self.assertLess(abs(line.pop("time") - time.time()), 60)
        self.assertEqual(line, dict(version=streams.event_log.VERSION, provider="claude", terminal="t-1", session="sid", event=dict(
            session_id="sid", hook_event_name="UserPromptSubmit", transcript_path="/t.jsonl")))
        self.assertEqual((self.stub_runs(), self.spooled()), ([], []))

    def test_the_event_is_what_the_event_log_keeps(self):
        core = self.core(done())
        whole = dict({name: name for name in streams.event_log.CLAUDE}, session_id="sid", tool_response="x", prompt="x")
        events = [dict(whole, hook_event_name="Stop", last_assistant_message="x" * 100_000)]
        for value in ({"command": "x", "description": "Run it", "path": "/a/b.py", "other": 1}, {"file_path": "", "path": None},
                      {"description": ""}, "text", None, [], *({"file_path": path} for path in (
                          "b.py", "/a/b/", "/a/.", "..", "a/..", ".", "/", "//b", "a//b", ".env", "/caf\u00e9/\u00e9 x"))):
            events += [call("Read", value), call("Read", value, "PostToolUse")]
        for event in events:
            self.assertEqual(self.run_program(event).returncode, 0)
        sent = [message["hook"]["event"] for _, message in core.messages]
        for event, found in zip(events, sent):
            self.assertEqual(found, streams.event_log.told(event, streams.event_log.CLAUDE))
        self.assertEqual((len(sent), len(sent[0]["last_assistant_message"])), (len(events), 100_000))

    def test_no_command_or_content_leaves_the_hook(self):
        secret = "hunter2-secret"
        inputs = [("Bash", {"command": f"TOKEN={secret} make", "description": "Build"}),
                  ("Bash", {"command": f"security -s local.meridian.linear {secret}"}), ("Bash", secret),
                  ("Write", {"file_path": f"/{secret}/a.py", "content": secret}),
                  ("Edit", {"file_path": "/x/a.py", "old_string": secret, "new_string": secret}),
                  ("mcp__x__send", {"body": {"text": secret}})]
        core = self.core(done())
        for tool, value in inputs:
            for name in ("PreToolUse", "PermissionRequest", "PostToolUse"):
                self.run_program(call(tool, value, name, tool_response=secret, prompt=secret), program=self.stubbed)
        self.assertEqual(len(core.messages), len(inputs) * 3)
        self.assertNotIn(secret, json.dumps([message for _, message in core.messages]))
        core.close()
        (self.home / "core.sock").unlink()
        self.owned()
        self.core(lambda message: None)
        for tool, value in inputs:
            self.run_program(call(tool, value, "SubagentStop", agent_id="a", prompt=secret), program=self.stubbed)
        self.assertEqual(len(self.spooled()), len(inputs))
        self.assertNotIn(secret, "".join(file.read_text() for file in self.spooled()))
        self.assertEqual(self.stub_runs(), [])

    def test_python_answers_when_the_core_says_so(self):
        self.core(lambda message: HELLO + b'{"python":true}\n')
        event = json.dumps(dict(session_id="sid", hook_event_name="PostToolUse", tool_response="x" * 300_000)).encode()
        process = subprocess.Popen([str(self.stubbed), "hook", "t-1", "sid", "mode"], env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        output, _ = process.communicate(event, timeout=60)
        (pid, arguments, stdin), = self.stub_runs()
        # The same process: Claude's signals, its parent and the exit status are Python's.
        self.assertEqual((pid, process.returncode), (process.pid, 3))
        self.assertEqual((arguments, stdin.encode("latin-1")), (["hook", "t-1", "sid", "mode"], event))
        self.assertEqual(json.loads(output), {"stub": arguments})

    def test_the_shadow_leaves_every_event_to_python(self):
        shadow = subprocess.Popen([str(self.program), "serve", "--shadow"], env=self.env, stdin=subprocess.PIPE)
        self.addCleanup(shadow.communicate, timeout=30)  # Closes its stdin, which ends it.
        self.until(lambda: self.status("shadow-status").startswith("Running: yes"))
        # What a core settles alone is nothing that a shadow may take.
        for name in ("Notification", "PreToolUse", "PostToolUse", "Stop"):
            result = self.run_program(call("Read", {}, name), program=self.stubbed)
            self.assertEqual(json.loads(result.stdout), {"stub": ["hook", "t-1", "sid"]})
        self.assertEqual((len(self.stub_runs()), self.spooled()), (4, []))

    def test_a_stopped_hook_stops_python(self):
        (self.user / "wait").touch()
        process = subprocess.Popen([str(self.stubbed), "hook", "t-1", "sid"], env=self.env, stdin=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        process.stdin.write(json.dumps(dict(session_id="sid", hook_event_name="Stop")).encode())
        process.stdin.close()
        self.until((self.user / "waiting").exists)
        process.terminate()
        self.assertEqual((process.wait(30), process.stderr.read().strip()), (1, b"stopped"))
        process.stderr.close()

    def test_a_stopped_call_stops_python(self):
        """For a tool call this process waits for Python, so the signal has to be passed on."""
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=number.name):
                (self.user / "wait").write_text(str(int(number)))
                (self.user / "waiting").unlink(missing_ok=True)
                process = subprocess.Popen([str(self.stubbed), "hook", "t-1", "sid"], env=self.env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                process.stdin.write(json.dumps(bash("make")).encode())
                process.stdin.close()
                self.until((self.user / "waiting").exists)
                process.send_signal(number)
                self.assertEqual((process.wait(30), process.stderr.read().strip(), process.stdout.read()), (1, b"stopped", b""))
                process.stdout.close()
                process.stderr.close()

    FAILURES = {"silent": lambda message: None, "closed": lambda message: b"", "hello only": lambda message: HELLO,
                "half a line": lambda message: HELLO + b'{"done":', "no line end": lambda message: HELLO + b'{"done":null}',
                "another version": lambda message: b'{"hello":2}\n{"done":null}\n',
                "no hello": lambda message: b'{"done":null}\n{"done":null}\n',
                "another answer": lambda message: HELLO + b'{"done":"yes"}\n'}

    NOTIFICATION = dict(session_id="sid", hook_event_name="Notification", message="Permission requested.")

    def test_a_core_that_does_not_answer(self):
        self.owned()
        notification = self.NOTIFICATION
        for name, reply in self.FAILURES.items():
            with self.subTest(core=name):
                core = Core(self.home, reply)
                before = len(self.stub_runs()), len(self.spooled())
                started = time.monotonic()
                kept = self.run_program(notification, program=self.stubbed)
                seconds = time.monotonic() - started
                self.assertEqual((kept.returncode, kept.stdout), (0, b""))
                self.assertEqual((len(self.stub_runs()), len(self.spooled())), (before[0], before[1] + 1))
                self.assertEqual(json.loads(self.spooled()[-1].read_text()), core.messages[0][1])
                answered = self.run_program(bash("make"), program=self.stubbed)
                self.assertEqual((answered.returncode, json.loads(answered.stdout)), (0, {"stub": ["hook", "t-1", "sid"]}))
                self.assertEqual(len(self.stub_runs()), before[0] + 1)
                logged = json.loads(self.spooled()[-1].read_text())  # Its event, for the log alone.
                self.assertEqual(logged, dict(core.messages[1][1], python=True))
                started = time.monotonic()
                held = self.run_program(bash(KEY_COMMANDS[0]), program=self.stubbed)
                self.assertLess(time.monotonic() - started, 5)  # 1 s for the core, on a busy Mac.
                self.assertEqual(self.permission(held), "ask")
                self.assertEqual((len(self.stub_runs()), len(self.spooled())), (before[0] + 1, before[1] + 3))
                self.assertEqual(json.loads(self.spooled()[-1].read_text())["hook"]["decision"]["output"], json.loads(held.stdout))
                core.close()
                (self.home / "core.sock").unlink()
                if name == "silent":
                    self.assertGreater(seconds, 0.9 * WAIT)
                self.assertLess(seconds, 10)
        for file in self.spooled():
            self.assertEqual(file.name, json.loads(file.read_text())["id"] + ".json")
            self.assertEqual((file.stat().st_mode & 0o777, file.parent.stat().st_mode & 0o777), (0o600, 0o700))

    def test_a_silent_core_that_owns_nothing_leaves_every_event_to_python(self):
        """The spool would be read by nobody."""
        self.core(lambda message: None)
        self.run_program(self.NOTIFICATION, program=self.stubbed)
        self.assertEqual(self.permission(self.run_program(bash(KEY_COMMANDS[0]), program=self.stubbed)), "ask")
        self.until(lambda: len(self.stub_runs()) == 2)
        self.assertEqual((len(self.stub_runs()), self.spooled()), (2, []))

    def test_the_wait_for_the_core_is_one_second_for_the_whole_hook(self):
        """Python is told what is left of it, and under which id the core knows the event."""
        told = self.root / "told"
        told.mkdir()
        (told / "streams.py").write_text("import os, sys\nsys.stdin.read()\nprint(os.environ['MERIDIAN_HOOK'], file=sys.stderr)\n")
        program = self.bundle("telling", told)
        for reply, low, high in ((lambda message: None, 0, 0), (lambda message: HELLO + b'{"python":true}\n', 0.01, WAIT)):
            core = Core(self.home, reply)
            for name in ("PreToolUse", "Stop"):
                name, began, left = self.run_program(call("Read", {}, name), program=program).stderr.split()
                message = core.messages[-1][1]
                self.assertEqual((name.decode(), float(began)), (message["id"], message["hook"]["time"]))
                self.assertTrue(low <= float(left) <= high, left)
            core.close()
            (self.home / "core.sock").unlink()

    def test_while_no_core_runs_the_hook_stands_in_for_it(self):
        self.owned()
        with contextlib.closing(socket.socket(socket.AF_UNIX)) as left_behind:
            left_behind.bind(str(self.home / "core.sock"))
        for name in ("SubagentStart", "SubagentStop", "Notification"):
            result = self.run_program(dict(self.NOTIFICATION, hook_event_name=name, **{} if name == "Notification" else {"agent_id": "a"}),
                                      program=self.stubbed)
            self.assertEqual((result.returncode, result.stdout), (0, b""))
        self.assertEqual((self.stub_runs(), self.spooled()), ([], []))
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite")) as db:
            self.assertEqual(db.execute("SELECT state FROM agents").fetchall(), [("Finished",)])
            self.assertEqual(db.execute("SELECT state,detail FROM activity WHERE id='t-1'").fetchone(),
                             ("Needs you", "Permission requested."))
            self.assertEqual(db.execute("SELECT count(*) FROM core_applied").fetchone(), (3,))

    def test_a_hook_killed_while_it_builds_the_context_has_stored_its_event(self):
        """Claude gives a prompt's hook up after about 30 s. The real program, core and bridge, whose context never ends:
        the event and its row are there by then, once, and stay so with what comes later."""
        slow = self.root / "slow"
        slow.mkdir()
        (slow / "streams.py").write_text(f"""import os, sys, time
sys.path.insert(0, {str(ROOT / "Sources")!r})
import streams
def context(*_):
    open(os.environ["HOME"] + "/building", "w").close()
    time.sleep(60)
streams.agent_context = context
streams.main(*sys.argv[1:])
""")
        program = self.bundle("slow-app", slow)
        self.owned()
        db = sqlite3.connect(self.home / "activity.sqlite", timeout=10, isolation_level=None)
        self.addCleanup(db.close)
        # Every write of the terminal's state, also one that changes nothing.
        db.execute("CREATE TABLE written (state)")
        db.execute("CREATE TRIGGER count_writes AFTER UPDATE ON activity BEGIN INSERT INTO written VALUES (new.state); END")
        event = dict(session_id="sid", hook_event_name="UserPromptSubmit", prompt="Go on.")
        read = lambda query: db.execute(query).fetchall()
        for command, running, number in itertools.product(([str(program)], ["/usr/bin/python3", str(slow / "streams.py")]),
                                                          (True, False), (signal.SIGKILL, signal.SIGTERM)):
            with self.subTest(command=Path(command[0]).name, core=running, signal=number.name):
                db.execute("UPDATE activity SET state='Ready',detail='Ready.' WHERE id='t-1'")
                db.execute("DELETE FROM written")
                db.execute("DELETE FROM core_applied")
                shutil.rmtree(self.home / "events", ignore_errors=True)
                (self.user / "building").unlink(missing_ok=True)

                def serve():
                    core = subprocess.Popen([str(self.program), "serve"], env=self.env, stdin=subprocess.PIPE)
                    self.addCleanup(lambda: core.poll() is None and core.communicate(timeout=30))
                    self.until(lambda: self.status() == "Running\n")
                    return core
                core = serve() if running else None
                hook = subprocess.Popen([*command, "hook", "t-1", "sid"], env=self.env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                hook.stdin.write(json.dumps(event).encode())
                hook.stdin.close()
                self.until((self.user / "building").exists)
                self.assertTrue((self.user / "building").exists())
                hook.send_signal(number)
                self.assertNotEqual(hook.wait(30), 0)
                hook.stdout.close()
                hook.stderr.close()
                told = "SELECT count(*) FROM core_applied WHERE whole=2"
                shown = "SELECT state,detail FROM activity WHERE id='t-1'"
                self.assertEqual(read(shown), [("Working", "Claude is working on your request.")])
                self.assertEqual((read(told), read("SELECT state FROM written")), ([(1,)], [("Working",)]))
                self.run_program(dict(self.NOTIFICATION, notification_type="permission_prompt"))
                if core:
                    core.communicate(timeout=30)
                serve().communicate(timeout=30)  # The next core finds nothing to do again.
                self.assertEqual(read(shown), [("Needs you", "Permission requested.")])
                self.assertEqual((read(told), read("SELECT state FROM written")), ([(1,)], [("Working",), ("Needs you",)]))
                # Both events are in the log, once, with the rows around them. A hook that is stopped says so itself.
                killed, notified = [json.loads(line) for file in (self.home / "events").iterdir() for line in file.read_text().splitlines()]
                self.assertEqual(killed["event"], dict(session_id="sid", hook_event_name="UserPromptSubmit"))
                self.assertEqual([killed[side]["activity"][1:3] for side in ("before", "after")],
                                 [["Ready", "Ready."], ["Working", "Claude is working on your request."]])
                self.assertEqual(killed["failed"], "Killed" if number == signal.SIGKILL else "RuntimeError")
                self.assertEqual((notified["event"]["hook_event_name"], "failed" in notified), ("Notification", False))
                self.assertEqual(self.spooled(), [])

    def test_without_a_core_python_answers_every_other_event(self):
        names = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PermissionDenied", "PostToolUse",
                 "PostToolUseFailure", "Stop", "NoSuchEvent"]
        for owned in (False, True):  # Whoever owns the tables.
            if owned:
                self.owned()
            for name in names:
                self.run_program(call("Read", {}, name), program=self.stubbed)
        self.assertEqual([json.loads(run[2])["hook_event_name"] for run in self.stub_runs()], names * 2)
        self.assertEqual(self.spooled(), [])

    def test_python_never_answers_the_events_of_the_spool(self):
        """`owner::settles`, checked against the bridge. A StopFailure is not one: it is a checkpoint too."""
        events = [dict(session_id="sid", hook_event_name=name, message="m", error_details="e", agent_type="x",
                       **({"agent_id": "a"} if name.startswith("Subagent") else {}))
                  for name in ("Notification", "SubagentStart", "SubagentStop")]
        events += [dict(session_id="sid", hook_event_name="Interrupt", reason=reason) for reason in ("permission_denied", "stop")]
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            for event, result in zip(events, pool.map(self.run_python, events)):
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""), event)

    def test_pythons_other_rules_hold_without_an_answer_from_the_core(self):
        """With the real bridge: a sub-workstream's merge is refused, and an approval is used up by a failed call."""
        used = bash("make dist", "PostToolUseFailure")
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite")) as db, db:
            db.execute("INSERT INTO substream_links (stream,parent,epic,terminal,title) VALUES ('t-1','p','epic','p','Part')")
            for key in ("t-1", "unknown"):
                streams.manager_store.approve(db, key, "Bash", used["tool_input"])
        for name in ("silent", "none"):
            with self.subTest(core=name):
                core = Core(self.home, lambda message: None) if name == "silent" else None
                self.assertEqual(self.permission(self.run_program(bash("gh pr merge 5"))), "deny")
                self.assertEqual(self.permission(self.run_program(bash("gh pr view 5"))), None)
                self.run_program(used, {"silent": "t-1", "none": "unknown"}[name])
                if core:
                    core.close()
                    (self.home / "core.sock").unlink()
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite")) as db:
            self.assertEqual(db.execute("SELECT terminal FROM manager_approvals").fetchall(), [])

    def test_a_full_spool_leaves_the_event_to_python(self):
        self.owned()
        self.core(lambda message: None)
        (self.home / "spool").mkdir(exist_ok=True)
        for number in range(10_000):
            (self.home / f"spool/{number}.json").touch()
        self.run_program(dict(session_id="sid", hook_event_name="Notification"), program=self.stubbed)
        self.assertEqual((len(self.spooled()), len(self.stub_runs())), (10_000, 1))

    # The gates and the core.

    def test_a_held_call_is_the_owners_whatever_the_core_says(self):
        allow = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}
        core = self.core(done(allow))
        result = self.run_program(bash(KEY_COMMANDS[0]), program=self.stubbed)
        self.assertEqual(self.permission(result), "ask")
        self.assertEqual(core.messages[0][1]["hook"]["decision"], dict(
            state="Needs you", detail="Approve or reject the agent's command that uses Meridian's Linear key.",
            output=json.loads(result.stdout)))
        # A question's read and a prompt for the key go to the owner's own settings; nobody approves them here.
        for event, key in ((bash("ls"), "t-q"), (bash(KEY_COMMANDS[0], "PermissionRequest"), "t-1")):
            self.assertEqual(self.run_program(event, key, program=self.stubbed).stdout, b"")
            self.assertEqual(core.messages[-1][1]["hook"]["decision"], dict(state=None, detail=None, output=None))
        # An ordinary call takes the core's answer.
        self.assertEqual(self.permission(self.run_program(bash("make"), program=self.stubbed)), "allow")
        self.assertNotIn("decision", core.messages[-1][1]["hook"])

    def test_context_from_the_core_reaches_a_question(self):
        context = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "A rule."}}
        self.core(done(context))
        self.assertEqual(json.loads(self.run_program(bash("ls"), "t-q").stdout), context)

    def test_a_refused_call_and_another_session_end_here(self):
        core = self.core(done())
        self.assertEqual(self.permission(self.run_program(bash("make"), "t-q", program=self.stubbed)), "deny")
        for command, expected in ((KEY_COMMANDS[0], "ask"), ("make", None)):
            event = dict(bash(command), session_id="after-clear")
            self.assertEqual(self.permission(self.run_program(event, program=self.stubbed)), expected)
        # Only the refusal is told, for the log.
        self.assertEqual([message.get("refused") for _, message in core.messages], [True])
        self.assertEqual((self.stub_runs(), self.spooled()), ([], []))

    def test_a_held_call_is_recorded_without_a_core(self):
        self.assertEqual(self.permission(self.run_program(bash(KEY_COMMANDS[0]))), "ask")
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite")) as db:
            def state():
                return db.execute("SELECT state FROM activity WHERE id='t-1'").fetchone()
            self.until(lambda: state() == ("Needs you",))
            self.assertEqual(state(), ("Needs you",))

    def test_without_python_a_tool_call_waits_for_the_owner(self):
        (self.root / "empty").mkdir()
        program = self.bundle("bare", self.root / "empty")
        for data in (bash("make"), b"not json", b"[]", b"", b'{"hook_event_name":"PreToolUse","a":"\\ud800"}'):
            self.assertEqual(self.permission(self.run_program(data, program=program)), "ask")
        self.assertEqual(self.run_program(call("Read", {}, "Stop"), program=program).returncode, 1)
        # Where the core owns the tables, what the event alone says is kept.
        self.owned()
        self.assertEqual(self.run_program(call("Read", {}, "Stop", last_assistant_message="Done."), program=program).returncode, 0)
        self.assertEqual([json.loads(file.read_text())["hook"]["event"]["hook_event_name"] for file in self.spooled()], ["Stop"])

    def test_a_python_that_fails_leaves_a_tool_call_to_the_owner(self):
        self.core(lambda message: HELLO + b'{"python":true}\n')
        judged = """print('{"judged":true}')\n"""
        allow = 'print(\'{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow"}}\', flush=True)\n'
        for name, code, expected in (("fails", allow + "raise SystemExit(1)", "ask"), ("is killed", allow + "os.kill(os.getpid(), 9)", "ask"),
                                     ("cannot be read", allow + "print('{')", "ask"), ("no import", "import nothing", "ask"),
                                     ("answers", allow + judged, "allow"), ("has nothing to say", judged, None),
                                     # Nobody has said that the call was judged, so its silence is no consent.
                                     ("says nothing", "", "ask"), ("ends before its end", allow, "ask"),
                                     ("goes on after its end", judged + allow, "ask"), ("is empty", None, "ask")):
            with self.subTest(python=name):
                folder = self.root / name
                folder.mkdir()
                (folder / "streams.py").write_text("" if code is None else "import os, sys\nsys.stdin.read()\n" + code)
                program = self.bundle(name + " app", folder)
                self.assertEqual(self.permission(self.run_program(bash("make"), program=program)), expected)

    def test_a_binary_that_is_gone_or_broken_holds_the_tool_call(self):
        """The command of settings(), run as Claude Code runs it, while the app is replaced under a running session.
        Only status 2 stops a call; what the shell ends with for a missing program lets it pass."""
        with patch.object(streams, "helper_dir", return_value=self.program.parent):
            hooks = json.loads(streams.settings("t-1", "sid"))["hooks"]

        def run(name):
            command, = hooks[name][0]["hooks"]
            return subprocess.run(["/bin/sh", "-c", command["command"]], input=json.dumps(call("Bash", dict(command="ls"), name)).encode(),
                                  env=self.env, capture_output=True, timeout=60)
        self.assertIn(str(self.program), hooks["PreToolUse"][0]["hooks"][0]["command"])
        self.assertEqual(run("PreToolUse").returncode, 0)
        whole = self.program.read_bytes()

        def broken(content, mode=0o755):
            self.program.unlink()
            if content is not None:
                self.program.write_bytes(content)
                self.program.chmod(mode)
        for state, change in (("missing", lambda: broken(None)), ("half", lambda: (self.program.touch(), broken(whole[:len(whole) // 2]))),
                              ("not executable", lambda: broken(whole, 0o644)), ("empty", lambda: broken(b"")),
                              ("crashes", lambda: broken(b"#!/bin/sh\nkill -9 $$\n"))):
            with self.subTest(binary=state):
                change()
                held = run("PreToolUse")
                self.assertEqual(held.returncode, 2)
                self.assertIn(b"Meridian could not check this tool call", held.stderr)
                # For these a 2 would refuse the owner's prompt, and keep the agent from ending its turn.
                self.assertNotIn(2, [run(name).returncode for name in ("UserPromptSubmit", "Stop")])

    def test_a_guard_that_fails_leaves_the_call_to_the_owner(self):
        """With the real bridge. Without its tables nobody can say whether this merge is a sub-workstream's."""
        self.assertNotIn(b"judged", self.run_python(bash("gh pr merge 5")).stdout)  # Only `meridian hook` asks for it.
        self.assertEqual(self.permission(self.run_program(bash("gh pr merge 5"))), None)
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite")) as db, db:
            db.execute("DROP TABLE substream_links")
        self.assertEqual(self.permission(self.run_program(bash("gh pr merge 5"))), "ask")
        self.assertEqual(self.permission(self.run_python(bash("gh pr merge 5"))), "ask")

    def test_the_data_folder_is_pythons(self):
        """Without MERIDIAN_HOME, and with the folder an earlier version left."""
        self.env.pop("MERIDIAN_HOME")
        support = self.user / "Library/Application Support"
        support.mkdir(parents=True)
        self.home.rename(support / "Muxteroid")
        self.home = support / "Meridian"
        self.assertEqual(self.permission(self.run_program(bash("make"), "t-q")), "deny")  # Python moves the folder.
        self.assertTrue(self.home.is_dir() and (support / "Muxteroid").is_symlink())
        self.assertEqual(self.permission(self.run_program(bash("make"), "t-q", program=self.stubbed)), "deny")
        self.env["MERIDIAN_HOME"] = str(support / "Muxteroid")
        self.assertEqual(self.permission(self.run_program(bash("make"), "t-q", program=self.stubbed)), "deny")
        # Only what Python has to note of them, since the tables are its own.
        self.until(lambda: len(self.stub_runs()) == 2)
        self.assertEqual(len(self.stub_runs()), 2)


if __name__ == "__main__":
    unittest.main()
