"""Compare the scoped rules in Rust with the Python they came from, on made-up and on real rules.

    /usr/bin/python3 scripts/probes/rules_compare.py [--seed N] [--seconds N] [--rules FOLDER]
    /usr/bin/python3 scripts/probes/rules_compare.py --characters --seconds 100

The old module is read from Git, at the last commit that held its logic, and runs in this Python, which must be 3.9 as
in Meridian. Every case is asked of both: whether a pattern is refused and with which words, whether it is found in a
text, whether a glob or command pattern matches a tool call in a real folder with links, and how a rules file is read,
rendered and joined. `--rules` adds the rules files of a private copy; nothing of them is printed.
Exits with 1 at a difference and prints the first ones.
"""
import argparse
import collections
import json
import os
from pathlib import Path
import random
import re
import shutil
import sre_parse
import subprocess
import sys
import tempfile
import time
import types
import warnings

ROOT = Path(__file__).resolve().parents[2]
OLD = "8ebec21f01b852612ff4947292a61fc9579c0fa2"
sys.path.insert(0, str(ROOT / "Sources"))

# Letters with a special case, digits of other scripts, marks, spaces of every kind, half of a pair's neighbours, and
# characters that are newer than Python's Unicode.
ODD = ("éßẞſıİKµμΣσςΐΰᾳᾼǰŉﬁﬅﬆẛϐθϑ" "٣५৪²½Ⅷ㊿一" "\u0301\u0345\u200b\u200d\u20dd\ufe0f" "\x1c\x1f\x85\xa0\u2003\u2028\u3000\x0b\x0c"
       "\ud7ff\ue000\ufffd\uffff" "𐐀𐐨𑢠𝟘😀🇩🇪" "\U00010570\U0001df00\ua7c0\u0870")
WORDS = ("git push", "build.sh", "Sources/App.swift", "a", "ab", "aab", "foo_bar", "x1", "-n", "--force", "\n", " ", "12", "A", "Z")


def old_module():
    source = subprocess.run(["git", "-C", str(ROOT), "show", OLD + ":Sources/scoped_rules.py"], check=True,
                            capture_output=True, text=True).stdout
    module = types.ModuleType("old_scoped_rules")
    exec(compile(source, "old_scoped_rules.py", "exec"), module.__dict__)
    return module


def pattern(r, depth=0, groups=None):
    """A regular expression, right more often than not."""
    groups = groups if groups is not None else []
    parts = []
    for _ in range(r.randint(1, 4)):
        kind = r.random()
        if kind < .30:
            part = r.choice("ab" if r.small else "abcABZk1_ -/=" + ".^$" + ODD)
        elif kind < .38:
            part = r.choice(["a", "b", "ab", "aa"]) if r.small else re.escape(r.choice(WORDS))
        elif kind < .52:
            part = r.choice([r"\w", r"\W", r"\d", r"\D", r"\s", r"\S", r"\b", r"\B", r"\A", r"\Z", ".", "^", "$", r"\n", r"\x41",
                             r"\u00e9", r"\U0001F600", r"\101", r"\0", r"\.", r"\/", r"\-", r"\_", r"\ud800"])
        elif kind < .68:
            items = r.choice(["a", "b", "ab"]) if r.small else "".join(r.choice(["a", "b-d", "A-Z", "0-9", r"\w", r"\s", r"\D", r"\]", "^", "-", "&&", "[", "é", "ß",
                                      "α-ω", "\u0100-\u0180", "𐐀-𐐧", "𐐀", r"\b", r"\x61", ".", "/", r"\101"] + list(ODD))
                            for _ in range(r.randint(1, 3)))
            part = "[" + r.choice(["", "", "^", "]", "^]"]) + items + "]"
        elif depth < 3:
            before = len(groups)
            choice = r.choice(["(", "(", "(?:", "(?=", "(?!", "(?<=", "(?<!", "(?i:", "(?-i:", "(?-x:", "(?s:", "(?m:", "(?a:", "(?x: ",
                               "(?P<n%d>" % r.randint(0, 9), "(?(1)" if groups else "(", "(?#"])
            inner = pattern(r, depth + 1, groups)
            if r.random() < .04:  # For the whole pattern, or refused where a group turned it off.
                inner = r.choice(["(?i)", "(?x)"]) + inner
            if choice == "(?#":
                inner = "note"
            elif r.random() < .4:
                inner += "|" + pattern(r, depth + 1, groups)
            part = choice + inner + ")"
            if choice == "(" or choice.startswith("(?P"):
                groups.append(choice)
        elif groups:
            part = r.choice([r"\1", r"\2", "(?P=n1)", "(?(2)a|b)"])
        else:
            part = "a"
        if r.random() < .3:
            part += r.choice(["*", "+", "?", "*?", "+?", "??", "{2}", "{1,2}", "{,2}", "{2,}", "{0,1}?", "{", "{,", "{}", "{x}"])
        parts.append(part)
    if groups and r.random() < .3:
        parts.append(r.choice([r"\1", r"\2", "(?(1)a|b)"]))
    text = "".join(parts)
    if depth == 0:
        if r.random() < .25:
            text = r.choice(["(?i)", "(?s)", "(?m)", "(?x)", "(?a)", "(?ai)", "(?im)", "(?u)"]) + text
        if r.random() < .08:  # Broken in one place.
            at = r.randrange(len(text) + 1)
            text = text[:at] + r.choice(["(", ")", "[", "]", "\\", "*", "{", "?", "(?", "(?P", "(?i)", "(?z)", r"\q", r"\8", "|"]) + text[at + 1:]
    return text


def text(r):
    if r.small:
        return "".join(r.choice("aaaabbbb\nA") for _ in range(r.randint(0, 9)))
    return "".join(r.choice([*WORDS, *"abcABZk1_ -/=", *ODD]) for _ in range(r.randint(0, 8)))


def glob(r, folder):
    if r.random() < .1:
        return str(folder / r.choice(["Sources/App.swift", "**", "linked/*"]))
    part = lambda: "".join(r.choice(["*", "**", "?", "Sources", "App", ".swift", "deep", "a", "[A-B]", "[!a]", "[]a]", "[", "]", "[]", "[!]",
                                     "{a,b}", "{swift,py}", "{", "}", ",", "\\", "é", "ß", ".", "~", "+", " ", "$", "(", "|", "^", "[\\w]", "\n"])
                           for _ in range(r.randint(1, 3)))
    known = ["Sources/*.swift", "Sources/**/*.swift", "*.swift", "Sources/", "*.{py,swift}", "[!A]pp.swift", "**", "deep/**", "./Sources/*"]
    return r.choice(known) if r.random() < .3 else "/".join(part() for _ in range(r.randint(1, 3)))


def name(r, folder):
    names = ["Sources/App.swift", "App.swift", "Sources/deep/A.swift", "../repo/Sources/App.swift", "linked/App.swift", "a", "é.swift", "ß",
             "Sources//App.swift", "./Sources/./App.swift", "Sources/deep/../App.swift", "~/x", "~", "~root/x", "~nobody-here/x", "a b.py",
             "Sources/loop/x", "/", "..", ".", "//tmp/x", "a\nb", "[]", "Sources/file-link"]
    found = r.choice(names) if r.random() < .8 else text(r)
    return r.choice(["", "", "", str(folder) + "/", str(folder.parent) + "/link/", "file://"]) + found


def command(r, folder):
    pieces = []
    for _ in range(r.randint(1, 5)):
        word = name(r, folder)
        quote = r.random()
        if quote < .2:
            word = "'" + word + "'"
        elif quote < .4:
            word = '"' + word.replace("a", r.choice(["a", '\\"', "\\a", "\\\\", "$HOME"])) + '"'
        elif quote < .5:
            word = word.replace(" ", "\\ ")
        elif quote < .56:
            word += r.choice(["'", '"', "\\", "`", "''", '""'])
        pieces.append(r.choice(["cat ", "cd ", "echo ", "printf ", "rm -f ", "X=1 ", "é=1 ", "--file=", "-o ", "> ", ">> ", "2>&1 ", "< ", "/bin/cat ", ""]) + word)
        pieces.append(r.choice([" ", " ", " && ", "; ", "\n", " | ", "|", "\t", " (", ") ", " & ", "\r", "\x0b", "\xa0", "#", ";;"]))
    return "".join(pieces)


def tool_input(r, folder):
    kind = r.random()
    if kind < .55:
        return {r.choice(["command", "CommandLine", "cmd", "Command"]): command(r, folder)}
    if kind < .85:
        key = r.choice(["file_path", "filePath", "AbsolutePath", "TargetFile", "path", "uri", "notebook_path", "content", "file name", "PATH", "ﬁle"])
        return {key: r.choice(["", " ", "\x1c"]) + name(r, folder)}
    if kind < .92:
        return {r.choice(["files", "paths", "edits"]): [r.choice([name(r, folder), dict(path=name(r, folder)), 1]) for _ in range(r.randint(0, 3))]}
    if kind < .97:
        return dict(patch="*** Begin Patch\n*** " + r.choice(["Update File: ", "Add File: ", "Move to: ", "Rename: ", "Delete File:"]) + name(r, folder) + "\n@@")
    return r.choice([None, "x", [], {}, 1, [dict(command="cat a")], dict(a=dict(b=[dict(path="a")])), dict(path=None)])


def rules_text(r):
    out = [r.choice(["", "By hand.\n", "\n\n", "## Standing rules\n", " ## Standing rule\n"])]
    for _ in range(r.randint(0, 4)):
        scope = r.choice([
            "", "", '<!-- meridian-scope: {"paths": ["*.py"], "phase": "tool"} -->\n\n', '<!-- meridian-scope: {"commands":["("]} -->\n',
            '<!-- meridian-scope: {"phase":"handoff"} -->  \n', '<!-- meridian-scope: {"commands": ["a --> b", "é"]} -->\t\n\n', "<!-- meridian-scope: [] -->\n",
            '<!-- meridian-scope: {"paths": [" a ", "a", ""], "phase": null} -->', '<!-- meridian-scope: {"phase":"always"} -->\n', "<!-- meridian-scope: {} -->\n",
            '<!-- meridian-scope: {"phase":"handoff","paths":["a"]} -->\n', '<!-- meridian-scope: {"phase": "later"} -->\n', " <!-- meridian-scope: {} -->\nx\n",
            '<!-- meridian-scope: {"paths": "a"} -->\n', '<!-- meridian-scope: {"commands": ["\\u00e9\\ud83d\\ude00"], "text": "no"} -->\n'])
        out.append(r.choice(["\n", ""]) + "## Standing rule" + r.choice(["", " ", "\t ", "s", "\x0b"]) + r.choice(["\n\n", "\n", ""]) + scope
                   + r.choice(["Do it.", "", " \x1c", "Line\n\n# Head\ntwo\x7f\x01", text(r)]) + r.choice(["\n", "\n\n", ""]))
    return "".join(out)


def rule(r, folder):
    paths = [glob(r, folder) for _ in range(r.randint(0, 3))]
    commands = [pattern(r) for _ in range(r.choice([0, 0, 1, 2]))]
    made = dict(text=r.choice(["Do it.", " x ", text(r)]), paths=paths, commands=commands)
    if r.random() < .3:
        made["phase"] = r.choice(["tool", "handoff", "always", "", None, 0, False, [], "x", 1])
    if r.random() < .05:
        made[r.choice(["paths", "commands", "text"])] = r.choice([None, "x", [1], ["a\nb"], ["a"] * 60, [str(n) for n in range(51)], ["é" * 500], ["é" * 501], {}])
    return made


def every_character():
    """Cases that cover each character Python knows: its kind, and what it equals when case is ignored."""
    every = [chr(n) for n in range(0x110000) if not 0xd800 <= n < 0xe000]
    matches = lambda pattern, text: ("matches", dict(rule=dict(text="x", commands=[pattern]), input=dict(cmd=text), folders=[]))
    for letter in "wds":
        for flag in ("", "(?a)"):
            has, rest = ("".join(re.findall(flag + "\\" + kind, "".join(every))) for kind in (letter, letter.upper()))
            yield matches(f"{flag}^\\{letter}+\\Z", "a1 "["wds".index(letter)] + has)
            yield matches(f"{flag}\\{letter}", "-" + rest)
    cased = [c for c in every if len({c, c.lower(), c.upper(), c.title(), c.casefold()}) > 1 or c in ODD]
    for c in cased:
        for form in (re.escape(c), "[" + re.escape(c) + "-" + re.escape(c) + "]"):
            found = re.findall("(?i)" + form, "".join(cased))
            yield matches(f"(?i)^(?:{form})+\\Z", "".join(found) or c)
            yield matches("(?i)" + form, "-" + "".join(x for x in cased if x not in found))


def answer(run):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return dict(answer=run())
    except (OverflowError, RuntimeError, sre_parse.Verbose):
        return dict(error=None)  # Refused with an error of Python's own that says little. Rust says what is wrong.
    except ValueError as error:
        words = str(error)
        # Python shows a group name that cannot be printed with escapes, and Rust as it is.
        return dict(error=words if "in group name" not in words or words.isprintable() else None)


def newer_agrees(case, found):
    """Python before 3.12 can keep a group from an attempt it gave up, and so find what the pattern does not say. A
    newer Python on this machine, if there is one, says whether a difference is that."""
    program = next(filter(None, (shutil.which(f"python3.{n}") for n in range(20, 11, -1))), None)
    commands, line = case.get("rule", {}).get("commands") if isinstance(case.get("rule"), dict) else None, case.get("input")
    if not program or not commands or "answer" not in found or not isinstance(line, dict) or "cmd" not in line:
        return False
    code = "import json, re, sys; p, t = json.load(sys.stdin); print(any(re.search(x, t) for x in p))"
    done = subprocess.run([program, "-I", "-W", "ignore", "-c", code], input=json.dumps([commands, line["cmd"]]),
                          capture_output=True, text=True)
    return done.stdout.strip() == str(found["answer"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=40)
    parser.add_argument("--rules", type=Path)
    parser.add_argument("--characters", action="store_true", help="compare every character instead; --seconds is a limit")
    options = parser.parse_args()
    assert sys.version_info[:2] == (3, 9), "Run it with /usr/bin/python3, Meridian's own."
    cargo = subprocess.run(["cargo", "build", "-q", "--release", "-j", "2", "-p", "meridian-rules", "--example", "compare"], cwd=ROOT / "core")
    assert cargo.returncode == 0
    program = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "core/target") / "release/examples/compare"
    old, r = old_module(), random.Random(options.seed)
    old.MATCH_SECONDS = 5  # Only patterns that run away are cut, on both sides.
    counts, matched, late, wrong, fixed = collections.Counter(), collections.Counter(), 0, [], []

    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve() / "Application Support/repo"
        (folder / "Sources/deep").mkdir(parents=True)
        (folder / ".git").mkdir()
        (folder / "Sources/App.swift").write_text("")
        (folder / "linked").symlink_to("Sources")
        (folder / "Sources/loop").symlink_to("loop")
        (folder / "Sources/file-link").symlink_to("../a")
        (folder.parent / "link").symlink_to(folder)
        real = [p.read_text(encoding="utf-8") for p in sorted(options.rules.glob("*.md"))] if options.rules else []
        real_rules = [x for t in real for x in old.parse(t)]
        calls = {
            "normalize": lambda i: old.normalize(i["rule"]),
            "join": lambda i: old.join(old.normalize(i["rule"])),
            "split": lambda i: old.split(i["section"]),
            "parse": lambda i: old.parse(i["text"]),
            "document": lambda i: old.document(i["text"], i["scoped"]),
            "matches": lambda i: old.matches(old.normalize(i["rule"]), i["input"], i["folders"]),
        }

        def case(number):
            # Half of the patterns and texts are of few letters, so that they often match and groups come into play.
            kind, r.small = number % 10, r.random() < .5
            if options.characters:
                return next(characters, None)
            if real and number < 4 * len(real):
                t = real[number // 4]
                return [("parse", dict(text=t)), ("document", dict(text=t, scoped=True)), ("document", dict(text=t, scoped=False)), ("split", dict(section=t))][number % 4]
            folders = [r.choice([str(folder), str(folder), str(folder / "Sources"), str(folder.parent / "link/Sources/deep"), temp, "/", str(folder) + "/"])]
            if kind < 5:  # A pattern against a text: the command line of a call.
                return "matches", dict(rule=dict(text="x", commands=[pattern(r)]), input=dict(cmd=text(r) or "a"), folders=folders)
            if kind < 8:
                made = r.choice(real_rules) if real_rules and r.random() < .3 else dict(text="x", paths=[glob(r, folder)])
                return "matches", dict(rule=made, input=tool_input(r, folder), folders=folders)
            if kind == 8:
                return r.choice(["normalize", "join"]), dict(rule=r.choice([rule(r, folder), rule(r, folder), text(r), 1, None, []]))
            return r.choice([("parse", dict(text=rules_text(r))), ("document", dict(text=rules_text(r), scoped=r.random() < .5)),
                             ("split", dict(section=rules_text(r)[-60:]))])

        characters = every_character()
        number, end = 0, time.monotonic() + options.seconds
        while time.monotonic() < end:
            batch = [c for c in (case(n) for n in range(number, number + 1000)) if c]
            if not batch:
                break
            number += len(batch)
            given = "".join(json.dumps(dict(command=c, input=i)) + "\n" for c, i in batch)
            done = subprocess.run([str(program)], input=given, capture_output=True, text=True)
            assert done.returncode == 0, done.stderr[-2000:]
            for (name_, given), line in zip(batch, done.stdout.split("\n")):
                start = time.monotonic()
                expected, found = answer(lambda: calls[name_](given)), json.loads(line)
                if time.monotonic() - start > .4:
                    late += 1  # It ran away in one of them: the time decides, not the pattern.
                    continue
                counts[name_] += 1
                matched[name_, str(expected.get("answer")) if name_ == "matches" else "answered" if "answer" in expected else "refused"] += 1
                fault = "ASCII and UNICODE flags are incompatible"  # Python told this one without the pattern.
                if expected == dict(error=fault) and str(found.get("error")).endswith(f": {fault}."):
                    continue
                if expected != found and not (expected == dict(error=None) and "error" in found):
                    (fixed if name_ == "matches" and newer_agrees(given, found) else wrong).append((expected, found, name_, given))
    print(f"seed {options.seed}: {sum(counts.values())} cases, {late} left out as too slow in Python, {len(wrong)} differences")
    print("  " + ", ".join(f"{k[0]} {k[1]} {v}" for k, v in sorted(matched.items())))
    for *_, given in fixed:
        print("  AN ERROR OF PYTHON 3.9, which newer Python does not make: " + json.dumps([given["rule"]["commands"], given["input"]]))
    for item in wrong[:12]:
        print("  DIFFERENT " + json.dumps(item, ensure_ascii=True)[:900])
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
