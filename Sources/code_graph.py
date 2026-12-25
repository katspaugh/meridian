"""Content-addressed local Tree-sitter code graph indexer and query CLI.

All index state lives under MERIDIAN_HOME/code-graphs/ — nothing is ever written
into a user's repository or worktree, and activity.sqlite is never touched.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import contextlib
import errno
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse

import meridian_paths

EXTENSIONS = {
    ".swift": "swift",
    ".py": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
}

# A name in one language never refers to a definition in another, except within one of these groups.
FAMILIES = (("typescript", "tsx", "javascript"),)

SKIP_DIRS = frozenset({
    ".git", "node_modules", ".build", ".venv", "venv", "target", "Pods",
    "dist", "build", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache",
})

MAX_FILE_BYTES = 1_000_000
MAX_DTS_BYTES = 256_000
DEFAULT_OUTPUT_BUDGET = 8_000
AMBIGUOUS_LIMIT = 5
REVIEW_AMBIGUOUS_LIMIT = 3
CONTEXT_CHARS = 120
SYNC_THROTTLE_SECONDS = 1.5
PARSE_BATCH = 200
PARSE_BATCH_BYTES = 16_000_000
OUT_OF_MEMORY = 3  # The exit status of meridian-ts.
WARM_STALE_SECONDS = 600
GC_MIN_BLOBS = 10_000
SCHEMA = 2  # Raise it when the tables change. An index of another version is thrown away and built again.
GC_MAX_AGE_SECONDS = 7 * 86400

# What a review needs of a workstream's metadata, for the checkout and its starting revision.
REVIEW_META = ("repository", "sourceFolder", "folder", "worktreeRoot", "worktreeBase", "worktreeBaseRef", "worktreeBranch",
               "epicBranch")
DIFF_HEADER = re.compile(r"^diff --git a/(.+?) b/(.+)$")
# User settings such as an external diff tool, colors or other path prefixes must not change what is parsed here.
DIFF_OPTIONS = ("--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "--unified=0")
HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TOKEN_SPLIT = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]+|\d+")


def language_for(rel_path: str) -> str | None:
    lower = rel_path.lower()
    if lower.endswith(".min.js") or lower.endswith(".min.mjs"):
        return None
    suffix = Path(lower).suffix
    return EXTENSIONS.get(suffix)


def family_of(lang: str) -> tuple[str, ...]:
    return next((family for family in FAMILIES if lang in family), (lang,))


def split_tokens(*texts: str) -> str:
    seen = []
    seen_set = set()
    for text in texts:
        if not text:
            continue
        for chunk in re.split(r"[^A-Za-z0-9]+", text):
            if not chunk:
                continue
            low = chunk.lower()
            if low not in seen_set:
                seen.append(low)
                seen_set.add(low)
            for part in TOKEN_SPLIT.findall(chunk):
                p = part.lower()
                if p and p not in seen_set:
                    seen.append(p)
                    seen_set.add(p)
    return " ".join(seen)


def find_helper() -> str | None:
    override = os.environ.get("MERIDIAN_TS_BIN")
    if override and os.access(override, os.X_OK):
        return override
    here = Path(__file__).resolve()
    bundled = here.parent.parent / "Helpers" / "meridian-ts"
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    found = shutil.which("meridian-ts")
    if found:
        return found
    arch = platform.machine()
    cached = here.parent.parent / "build" / "helpers" / arch / "meridian-ts"
    if cached.is_file() and os.access(cached, os.X_OK):
        return str(cached)
    return None


@functools.lru_cache(maxsize=None)
def extractor_id(helper: str) -> str:
    """Names the parser build. It is part of each parsed file's key, so entries of another build are never reused."""
    proc = subprocess.run([helper, "--version"], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
    if proc.returncode:
        raise RuntimeError(f"meridian-ts --version exited {proc.returncode}")
    return hashlib.sha256(proc.stdout).hexdigest()[:12]


def resolve_root(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    override = os.environ.get("MERIDIAN_HOME") or os.environ.get("MUXTEROID_HOME")
    if override:
        base = Path(override).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        return base
    return meridian_paths.data_root()[0]


def graph_dir(root: Path | None = None) -> Path:
    base = resolve_root(root)
    directory = base / "code-graphs"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def _run_git(folder: Path, *args: str, timeout: float = 15.0, data: bytes = b"") -> subprocess.CompletedProcess:
    # A partial clone would otherwise download what it lacks.
    return subprocess.run(["git", "--no-optional-locks", "-C", str(folder), *args], capture_output=True, timeout=timeout,
                          input=data, env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))


def _git(folder: Path, *args: str, timeout: float = 15.0, binary: bool = False):
    """The output of a Git command, or None if it failed."""
    try:
        proc = _run_git(folder, *args, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout if binary else proc.stdout.decode("utf-8", errors="replace")


def _need_git(folder: Path, *args: str, data: bytes = b"") -> bytes:
    """For commands whose failure must not pass for an empty answer: the index would then miss or mix up files."""
    proc = _run_git(folder, *args, timeout=60.0, data=data)
    if proc.returncode:
        raise RuntimeError(f"git {args[0]} failed: " + (proc.stderr.decode(errors="replace").strip()[-300:] or f"status {proc.returncode}"))
    return proc.stdout


def git_roots(folder: Path) -> tuple[Path, Path]:
    """(checkout root, shared repository root) of a folder, or the folder itself outside Git.

    Reads only the .git entries, so a status refresh runs no Git command. A linked worktree shares its main
    checkout's root, so every way of naming a repository leads to the same database."""
    for top in (folder, *folder.parents):
        marker = top / ".git"
        if marker.is_dir():
            return top, top
        if marker.is_file():
            text = marker.read_text(encoding="utf-8", errors="replace").strip()
            if not text.startswith("gitdir:"):
                break
            common = Path(os.path.realpath(top / text[len("gitdir:"):].strip()))
            if (common / "commondir").is_file():
                common = Path(os.path.realpath(common / (common / "commondir").read_text(encoding="utf-8").strip()))
            return top, common.parent if common.name == ".git" else top
    return folder, folder


def _chosen(meta_or_folder, names) -> str:
    if not isinstance(meta_or_folder, dict):
        return str(meta_or_folder)
    chosen = next((meta_or_folder[name] for name in names if meta_or_folder.get(name)), None)
    if not chosen:
        raise ValueError("Missing folder in workstream metadata.")
    return str(chosen)


BASE = ("repository", "sourceFolder", "folder")
TREE = ("worktreeRoot", "folder")


def repo_base(meta_or_folder) -> Path:
    return git_roots(Path(os.path.realpath(_chosen(meta_or_folder, BASE))))[1]


def tree_root(meta_or_folder) -> Path:
    return git_roots(Path(os.path.realpath(_chosen(meta_or_folder, TREE))))[0]


def repo_id(base_path: Path) -> str:
    return hashlib.sha256(os.path.realpath(str(base_path)).encode("utf-8")).hexdigest()[:16]


_ids = {}  # folder: (its .git entry, what the folder and that entry looked like, the IDs)


def _look(folder: str, marker: str):
    """What changes when a folder comes or goes, or belongs to another checkout. None in place of what is missing."""
    seen = []
    for path in (folder, marker):
        try:
            found = os.stat(path)
            seen.append((found.st_ino, found.st_mtime_ns))
        except OSError:
            seen.append(None)
    return seen


def checkout_ids(folder: str) -> tuple[str, str]:
    """The IDs of a folder's (checkout root, shared repository root).

    Remembered while the folder looks the same: watch asks for every workstream whenever anything changes, and
    resolving hundreds of folders took over half of that build."""
    known = _ids.get(folder)
    if known and _look(folder, known[0]) == known[1]:
        return known[2]
    top, base = git_roots(Path(os.path.realpath(folder)))
    ids, marker = (repo_id(top), repo_id(base)), str(top / ".git")
    look = _look(folder, marker)
    if look[0] is None or look[1]:
        _ids[folder] = marker, look, ids
    else:  # Outside Git, nothing here would show that a folder above became a repository.
        _ids.pop(folder, None)
    return ids


def meta_path(root: Path, meta_or_folder) -> Path:
    """The status file of one checkout. Checkouts of a repository share its database, but not their files or counts."""
    base, tree = checkout_ids(_chosen(meta_or_folder, BASE))[1], checkout_ids(_chosen(meta_or_folder, TREE))[0]
    return Path(root) / "code-graphs" / f"{base}-{tree}.meta.json"


def db_path(root: Path, rid: str) -> Path:
    return Path(root) / "code-graphs" / f"{rid}.sqlite"


def lock_path(root: Path, rid: str) -> Path:
    return Path(root) / "code-graphs" / f"{rid}.lock"


def _write_meta(target: Path, payload: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".meta-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, separators=(",", ":"))
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _indexing() -> dict:
    return {"state": "indexing", "files": 0, "symbols": 0, "edges": 0, "languages": {}, "updatedAt": time.time()}


def cached_status(root: Path, meta: dict) -> dict | None:
    """Zero-SQLite, zero-Git O(1) status read for streams() refreshes."""
    try:
        data = json.loads(meta_path(root, meta).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("state"), str):
            return None
        return data
    except (OSError, ValueError, TypeError):
        return None


def _flock(fh, kind: int, timeout: float) -> None:
    """Closing the file releases the lock."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fcntl.flock(fh, kind | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for code graph lock.")
            time.sleep(0.05)


@contextlib.contextmanager
def open_index(root: Path, rid: str, timeout: float = 15.0):
    """(database, whether it is the shared one), locked against other writers.

    A sandboxed agent, such as a Codex question, may write nowhere. It works on a copy in memory."""
    try:
        graph_dir(root)
        lock = lock_path(root, rid).open("a")
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
            raise
        lock = None
    if lock is None:
        yield _copy_in_memory(root, rid, timeout), False
        return
    with lock:
        _flock(lock, fcntl.LOCK_EX, timeout)
        yield open_db(root, rid), True


def _copy_in_memory(root: Path, rid: str, timeout: float) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    try:
        with lock_path(root, rid).open("rb") as lock:
            _flock(lock, fcntl.LOCK_SH, timeout)
            # "immutable" reads the main file only, so sqlite writes nothing. Each sync leaves everything in that file.
            source = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path(root, rid)))}?mode=ro&immutable=1", uri=True)
            with contextlib.closing(source):
                if _current(source):
                    source.backup(conn)
        _create_tables(conn)
    except (OSError, sqlite3.Error):  # No index yet, or an unreadable one: build it here.
        conn.close()
        conn = sqlite3.connect(":memory:")
        _create_tables(conn)
    return conn


def open_db(root: Path, rid: str) -> sqlite3.Connection:
    path = db_path(root, rid)
    existed = path.exists()
    conn = sqlite3.connect(str(path), timeout=5.0)
    if existed and not _current(conn):
        conn.close()
        for suffix in ("-wal", "-shm", ""):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        existed = False
        conn = sqlite3.connect(str(path), timeout=5.0)
    if not existed:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    _create_tables(conn)
    return conn


def _current(conn: sqlite3.Connection) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA


def _create_tables(conn: sqlite3.Connection) -> None:
    # blob_key is "extractor:language:Git blob ID": the same bytes parse differently in another language or build.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS blobs (
            blob_key TEXT PRIMARY KEY,
            lang TEXT NOT NULL,
            line_count INTEGER NOT NULL,
            parsed_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS blob_defs (
            id INTEGER PRIMARY KEY,
            blob_key TEXT NOT NULL,
            name TEXT NOT NULL,
            qualified_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            signature TEXT NOT NULL,
            doc TEXT NOT NULL,
            parent_name TEXT NOT NULL,
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_blob_defs_sha ON blob_defs(blob_key);
        CREATE INDEX IF NOT EXISTS idx_blob_defs_name ON blob_defs(name);
        CREATE INDEX IF NOT EXISTS idx_blob_defs_qname ON blob_defs(qualified_name);

        CREATE TABLE IF NOT EXISTS blob_refs (
            id INTEGER PRIMARY KEY,
            blob_key TEXT NOT NULL,
            from_qualified TEXT NOT NULL,
            target_name TEXT NOT NULL,
            receiver TEXT NOT NULL,
            kind TEXT NOT NULL,
            line INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_blob_refs_sha ON blob_refs(blob_key);
        CREATE INDEX IF NOT EXISTS idx_blob_refs_target ON blob_refs(target_name);

        CREATE VIRTUAL TABLE IF NOT EXISTS defs_fts USING fts5(
            name,
            qualified_name,
            tokens,
            signature,
            tokenize='unicode61'
        );

        CREATE TABLE IF NOT EXISTS tree_manifests (
            tree_key TEXT NOT NULL,
            path TEXT NOT NULL,
            blob_key TEXT NOT NULL,
            lang TEXT NOT NULL,
            PRIMARY KEY(tree_key, path)
        );
        CREATE INDEX IF NOT EXISTS idx_tree_manifests_sha ON tree_manifests(tree_key, blob_key);

        CREATE TABLE IF NOT EXISTS tree_meta (
            tree_key TEXT PRIMARY KEY,
            synced_at REAL NOT NULL,
            files INTEGER NOT NULL,
            symbols INTEGER NOT NULL,
            edges INTEGER NOT NULL,
            languages TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS stat_cache (
            folder TEXT NOT NULL,
            path TEXT NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            blob_id TEXT NOT NULL,
            PRIMARY KEY(folder, path)
        );
    """)
    conn.execute(f"PRAGMA user_version={SCHEMA}")


def _git_blob_hash(data: bytes) -> str:
    h = hashlib.sha1()
    h.update(f"blob {len(data)}\0".encode("ascii"))
    h.update(data)
    return h.hexdigest()


def _own_file(path: Path) -> bool:
    """A regular file reached through no symbolic link. A repository may hold links to anything on this Mac, so
    following one would index files from outside it. `path` starts at a checkout root, which is already resolved."""
    return path.is_file() and os.path.realpath(path) == str(path)


def _size_limit(rel_path: str) -> int:
    return MAX_DTS_BYTES if rel_path.lower().endswith(".d.ts") else MAX_FILE_BYTES


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _read_disk_file(abs_path: Path, rel_path: str) -> tuple[os.stat_result, bytes] | None:
    try:
        if not _own_file(abs_path):
            return None
        st = abs_path.stat()  # Before the read, so an edit during it shows in the next comparison.
        if st.st_size > _size_limit(rel_path):
            return None
        data = abs_path.read_bytes()
    except OSError:
        return None
    return None if _is_binary(data) else (st, data)


def _hash_disk_file(conn: sqlite3.Connection, folder_key: str, abs_path: Path, rel_path: str,
                    stat_updates: list) -> str | None:
    try:
        st = abs_path.stat() if _own_file(abs_path) else None
    except OSError:
        st = None
    if st is None:
        return None
    row = conn.execute(
        "SELECT mtime_ns, size, blob_id FROM stat_cache WHERE folder=? AND path=?",
        (folder_key, rel_path),
    ).fetchone()
    if row and row[0] == st.st_mtime_ns and row[1] == st.st_size:
        return row[2]
    read = _read_disk_file(abs_path, rel_path)
    if read is None:
        return None
    st, data = read
    sha = _git_blob_hash(data)
    stat_updates.append((folder_key, rel_path, st.st_mtime_ns, st.st_size, sha))
    return sha


def _collect_manifest(conn: sqlite3.Connection, folder: Path) -> tuple[dict[str, tuple[str, str]], set[str], list]:
    """({rel_path: (Git blob ID, lang)}, the paths whose content is not in Git, stat_updates)."""
    folder_key = str(folder)
    stat_updates: list = []
    manifest: dict[str, tuple[str, str]] = {}
    on_disk: set[str] = set()

    def add_disk_file(rel: str, lang: str) -> None:
        sha = _hash_disk_file(conn, folder_key, folder / rel, rel, stat_updates)
        if sha is None:
            manifest.pop(rel, None)
        else:
            manifest[rel] = (sha, lang)
            on_disk.add(rel)

    if (folder / ".git").exists():
        # Status 1 means that HEAD names no commit yet.
        born = _run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD").returncode != 1
        for entry in _need_git(folder, "ls-tree", "-r", "-z", "HEAD").split(b"\x00") if born else ():
            if b"\t" not in entry:
                continue
            header, raw_path = entry.split(b"\t", 1)
            parts = header.split(b" ")
            if len(parts) < 3 or parts[0] not in (b"100644", b"100755"):  # Not a symbolic link or submodule.
                continue
            rel = raw_path.decode("utf-8", errors="surrogateescape")
            lang = language_for(rel)
            if lang:
                manifest[rel] = (parts[2].decode("ascii"), lang)

        entries = _need_git(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all").split(b"\x00")
        idx = 0
        while idx < len(entries):
            item = entries[idx]
            idx += 1
            if len(item) < 4:
                continue
            xy = item[:2].decode("ascii", errors="replace")
            rel = item[3:].decode("utf-8", errors="surrogateescape")
            # Renames/copies emit an extra NUL-separated original path next.
            if ("R" in xy or "C" in xy) and idx < len(entries):
                if "R" in xy:
                    manifest.pop(entries[idx].decode("utf-8", errors="surrogateescape"), None)
                idx += 1
            lang = language_for(rel)
            if not lang or xy[1] == "D" or (xy[0] == "D" and not (folder / rel).exists()):
                manifest.pop(rel, None)
            else:
                add_disk_file(rel, lang)
        return manifest, on_disk, stat_updates

    # Non-Git directory walk.
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git")]
        base = Path(dirpath)
        for name in filenames:
            rel = (base / name).relative_to(folder).as_posix()
            lang = language_for(rel)
            if lang:
                add_disk_file(rel, lang)
    return manifest, on_disk, stat_updates


def _committed_contents(folder: Path, shas: list[str]):
    """Yield {blob ID: content} in batches of bounded size. The content is None for a file that is not indexed."""
    if not shas:
        return
    sizes = {}
    for line in _need_git(folder, "cat-file", "--batch-check", data="\n".join(shas).encode() + b"\n").decode().splitlines():
        parts = line.split(" ")
        if len(parts) == 3:  # Not "<ID> missing", as in a partial clone.
            sizes[parts[0]] = int(parts[2])
    yield {sha: None for sha, size in sizes.items() if size > MAX_FILE_BYTES}
    batch: list[str] = []
    room = PARSE_BATCH_BYTES
    wanted = [sha for sha, size in sizes.items() if size <= MAX_FILE_BYTES]
    for i, sha in enumerate(wanted):
        batch.append(sha)
        room -= sizes[sha]
        if i + 1 < len(wanted) and len(batch) < PARSE_BATCH and room > 0:
            continue
        out = _need_git(folder, "cat-file", "--batch", data="\n".join(batch).encode() + b"\n")
        contents: dict[str, bytes | None] = {}
        at = 0
        for sha in batch:
            start = out.index(b"\n", at) + 1
            data = out[start:start + sizes[sha]]
            contents[sha] = None if _is_binary(data) else data
            at = start + sizes[sha] + 1
        yield contents
        batch, room = [], PARSE_BATCH_BYTES


def _parse_missing(conn: sqlite3.Connection, folder: Path, helper: str, manifest: dict[str, tuple[str, str]],
                   on_disk: set[str], reparse: bool, now: float) -> None:
    """Parse what the database lacks, or everything. Only bytes that were just hashed, or that Git returned for their
    ID, are stored under a key: all worktrees share it, and a file may change at any moment."""
    extractor = extractor_id(helper)
    known = set() if reparse else {r[0] for r in conn.execute("SELECT blob_key FROM blobs")}

    def key_of(sha: str, lang: str) -> str:
        return f"{extractor}:{lang}:{sha}"

    def store(contents: list[tuple[str, str, bytes | None]]) -> None:
        langs = {key: lang for key, lang, _ in contents}
        parsed = {key: {"failed": True} for key, _, data in contents if data is None}
        parsed.update(parse_blobs([dict(id=key, lang=lang, content=data.decode("utf-8", errors="replace"))
                                   for key, lang, data in contents if data is not None], helper))
        # Each batch is committed, so an interrupted first index resumes there.
        with conn:
            _insert_parsed_blobs(conn, parsed, langs, now)
        known.update(langs)

    batch: list[tuple[str, str, bytes | None]] = []
    size = 0
    for rel in sorted(on_disk):
        sha, lang = manifest[rel]
        if key_of(sha, lang) not in known:
            read = _read_disk_file(folder / rel, rel)
            if read is None:
                del manifest[rel]
                continue
            sha = _git_blob_hash(read[1])
            manifest[rel] = (sha, lang)
            if key_of(sha, lang) not in known:
                batch.append((key_of(sha, lang), lang, read[1]))
                size += len(read[1])
                if len(batch) >= PARSE_BATCH or size >= PARSE_BATCH_BYTES:
                    store(batch)
                    batch, size = [], 0
    if batch:
        store(batch)

    wanted: dict[str, set[str]] = defaultdict(set)
    for rel, (sha, lang) in manifest.items():
        if rel not in on_disk and key_of(sha, lang) not in known:
            wanted[sha].add(lang)
    for contents in _committed_contents(folder, list(wanted)):
        store([(key_of(sha, lang), lang, data) for sha, data in contents.items() for lang in sorted(wanted[sha])])

    for rel, (sha, lang) in manifest.items():
        manifest[rel] = (key_of(sha, lang), lang)


def parse_blobs(items: list[dict], helper: str, timeout: float = 120.0) -> dict[str, dict]:
    """Run meridian-ts parse on a batch of {id, lang, content} items.

    A file the parser gives up on comes back as {"failed": True}. If the parser crashes or runs out of memory, the file
    it was reading is marked failed and the rest go on, so one file can never stop a repository from being indexed."""
    results: dict[str, dict] = {}
    while items:
        payload = "\n".join(json.dumps(item) for item in items) + "\n"
        proc = subprocess.run([helper, "parse"], input=payload.encode("ascii"), capture_output=True, timeout=timeout)
        # Names and signatures are cut by bytes, so drop broken characters.
        # Only \n ends a record: str.splitlines would also split at a U+2028 inside a string.
        records = proc.stdout.decode("utf-8", errors="ignore").split("\n")[:-1]
        for item, line in zip(items, records):
            row = json.loads(line)
            if row.get("ok"):
                results[item["id"]] = row
            elif str(row.get("error")).startswith("parse "):
                results[item["id"]] = {"failed": True}
        if proc.returncode == 0:
            break
        if not records and proc.returncode > 0 and proc.returncode != OUT_OF_MEMORY:
            raise RuntimeError(proc.stderr.decode(errors="replace").strip() or f"meridian-ts exited {proc.returncode}")
        if len(records) < len(items):
            results[items[len(records)]["id"]] = {"failed": True}
        items = items[len(records) + 1:]
    return results


def _delete_blobs(conn: sqlite3.Connection, keys: list[str]) -> None:
    rows = [(key,) for key in keys]
    conn.executemany("DELETE FROM defs_fts WHERE rowid IN (SELECT id FROM blob_defs WHERE blob_key=?)", rows)
    conn.executemany("DELETE FROM blob_defs WHERE blob_key=?", rows)
    conn.executemany("DELETE FROM blob_refs WHERE blob_key=?", rows)
    conn.executemany("DELETE FROM blobs WHERE blob_key=?", rows)


def _insert_parsed_blobs(conn: sqlite3.Connection, parsed: dict[str, dict], langs: dict[str, str], now: float) -> None:
    _delete_blobs(conn, list(parsed))
    for key, row in parsed.items():
        conn.execute(
            "INSERT INTO blobs(blob_key, lang, line_count, parsed_at) VALUES (?,?,?,?)",
            (key, langs[key], -1 if row.get("failed") else int(row.get("lines") or 0), now),
        )
        for d in row.get("defs") or ():
            name = d.get("name") or ""
            qname = d.get("qualified_name") or name
            sig = d.get("signature") or ""
            cur = conn.execute(
                """INSERT INTO blob_defs(blob_key, name, qualified_name, kind, signature, doc, parent_name, start_line, end_line)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    key, name, qname, d.get("kind") or "symbol", sig,
                    d.get("doc") or "", d.get("parent") or "",
                    int(d.get("start_line") or 1), int(d.get("end_line") or 1),
                ),
            )
            conn.execute(
                "INSERT INTO defs_fts(rowid, name, qualified_name, tokens, signature) VALUES (?,?,?,?,?)",
                (cur.lastrowid, name, qname, split_tokens(name, qname), sig),
            )
        ref_rows = [
            (
                key, r.get("from") or "", r.get("name") or "", r.get("receiver") or "",
                r.get("kind") or "references", int(r.get("line") or 1),
            )
            for r in (row.get("refs") or ())
            if r.get("name")
        ]
        if ref_rows:
            conn.executemany(
                "INSERT INTO blob_refs(blob_key, from_qualified, target_name, receiver, kind, line) VALUES (?,?,?,?,?,?)",
                ref_rows,
            )


def _maybe_gc(conn: sqlite3.Connection, now: float) -> None:
    total = conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
    if total <= GC_MIN_BLOBS:
        return
    active = conn.execute("SELECT COUNT(DISTINCT blob_key) FROM tree_manifests").fetchone()[0]
    if total <= 2 * active:
        return
    cutoff = now - GC_MAX_AGE_SECONDS
    stale = [
        r[0] for r in conn.execute(
            """SELECT blob_key FROM blobs
               WHERE parsed_at < ? AND blob_key NOT IN (SELECT DISTINCT blob_key FROM tree_manifests)""",
            (cutoff,),
        )
    ]
    _delete_blobs(conn, stale)


def _forget_deleted_trees(conn: sqlite3.Connection, root: Path, rid: str) -> None:
    """Drop what deleted worktrees leave behind; their files would otherwise count as used forever."""
    for (tree,) in conn.execute("SELECT tree_key FROM tree_meta").fetchall():
        if os.path.isdir(tree):
            continue
        conn.execute("DELETE FROM tree_manifests WHERE tree_key=?", (tree,))
        conn.execute("DELETE FROM tree_meta WHERE tree_key=?", (tree,))
        conn.execute("DELETE FROM stat_cache WHERE folder=?", (tree,))
        with contextlib.suppress(OSError):
            (Path(root) / "code-graphs" / f"{rid}-{repo_id(Path(tree))}.meta.json").unlink()


def sync_tree(root: Path, meta_or_folder, *, force: bool = False, reparse: bool = False,
              lock_timeout: float = 15.0) -> tuple[sqlite3.Connection, str, dict]:
    """Ensure the active worktree/folder manifest and missing blobs are indexed. `reparse` parses every file again."""
    base = repo_base(meta_or_folder)
    folder = tree_root(meta_or_folder)
    rid = repo_id(base)
    tree_key = str(folder)
    helper = find_helper()
    if not helper:
        raise RuntimeError("meridian-ts helper not found. Run scripts/helpers.sh or reinstall Meridian.")

    with open_index(root, rid, timeout=lock_timeout) as (conn, shared):
        now = time.time()
        if not force:
            tm = conn.execute(
                "SELECT synced_at, files, symbols, edges, languages FROM tree_meta WHERE tree_key=?",
                (tree_key,),
            ).fetchone()
            if tm and (now - tm[0]) < SYNC_THROTTLE_SECONDS:
                status = {
                    "state": "ready" if tm[1] else "empty",
                    "files": tm[1],
                    "symbols": tm[2],
                    "edges": tm[3],
                    "languages": json.loads(tm[4]),
                    "updatedAt": tm[0],
                }
                return conn, tree_key, status

        manifest, on_disk, stat_updates = _collect_manifest(conn, folder)
        _parse_missing(conn, folder, helper, manifest, on_disk, reparse, now)

        with conn:
            if stat_updates:
                conn.executemany(
                    "INSERT OR REPLACE INTO stat_cache(folder, path, mtime_ns, size, blob_id) VALUES (?,?,?,?,?)",
                    stat_updates,
                )

            old_manifest = {
                p: (s, l)
                for p, s, l in conn.execute("SELECT path, blob_key, lang FROM tree_manifests WHERE tree_key=?", (tree_key,))
            }
            removed = [p for p in old_manifest if p not in manifest]
            changed = [(tree_key, p, s, l) for p, (s, l) in manifest.items() if old_manifest.get(p) != (s, l)]
            if removed:
                conn.executemany("DELETE FROM tree_manifests WHERE tree_key=? AND path=?", [(tree_key, p) for p in removed])
            if changed:
                conn.executemany(
                    "INSERT OR REPLACE INTO tree_manifests(tree_key, path, blob_key, lang) VALUES (?,?,?,?)",
                    changed,
                )

            files_count = len(manifest)
            symbols_count = conn.execute(
                "SELECT COUNT(*) FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key WHERE m.tree_key=?",
                (tree_key,),
            ).fetchone()[0]
            edges_count = conn.execute(
                "SELECT COUNT(*) FROM tree_manifests m JOIN blob_refs r ON r.blob_key=m.blob_key WHERE m.tree_key=?",
                (tree_key,),
            ).fetchone()[0]
            lang_counts: dict[str, int] = defaultdict(int)
            for _, (_, lang) in manifest.items():
                lang_counts[lang] += 1
            lang_dict = dict(sorted(lang_counts.items()))

            conn.execute(
                "INSERT OR REPLACE INTO tree_meta(tree_key, synced_at, files, symbols, edges, languages) VALUES (?,?,?,?,?,?)",
                (tree_key, now, files_count, symbols_count, edges_count, json.dumps(lang_dict)),
            )
            _forget_deleted_trees(conn, root, rid)
            _maybe_gc(conn, now)

        status = {
            "state": "ready" if files_count > 0 else "empty",
            "files": files_count,
            "symbols": symbols_count,
            "edges": edges_count,
            "languages": lang_dict,
            "updatedAt": now,
        }
        if shared:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()  # For _copy_in_memory.
            _write_meta(meta_path(root, meta_or_folder), status)
        return conn, tree_key, status


def rebuild(root: Path, meta: dict) -> dict:
    """Parse every file of the workstream's checkout again."""
    if not cached_status(root, meta):
        graph_dir(root)
        _write_meta(meta_path(root, meta), _indexing())
    conn, _, status = sync_tree(root, meta, force=True, reparse=True)
    conn.close()
    return status


def ensure_warm(root: Path, meta: dict, bridge_path: Path | None = None) -> bool:
    """Start a detached background index warm-up if this checkout has no status yet."""
    if not find_helper():
        return False
    cached = cached_status(root, meta)
    # A warm-up that was killed, for example by a restart, leaves "indexing" behind. Start it again.
    if cached and not (cached["state"] == "indexing" and time.time() - (cached.get("updatedAt") or 0) > WARM_STALE_SECONDS):
        return False
    folder = tree_root(meta)
    if not folder.is_dir():
        return False
    graph_dir(root)
    _write_meta(meta_path(root, meta), _indexing())
    script = [str(bridge_path), "graph-warm"] if bridge_path else [str(Path(__file__).resolve()), "--warm"]
    subprocess.Popen([sys.executable, *script, str(folder), str(repo_base(meta))], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                     env=dict(os.environ, MERIDIAN_HOME=str(root)))
    return True


def run_warm(root: Path, folder: str, base_folder: str | None = None) -> None:
    with contextlib.suppress(OSError):
        os.nice(10)
    meta = {"folder": folder}
    if base_folder:
        meta["repository"] = base_folder
    try:
        conn, _, _ = sync_tree(root, meta, force=True, lock_timeout=30.0)
        conn.close()
    except Exception:
        if (cached_status(root, meta) or {}).get("state") == "indexing":
            meta_path(root, meta).unlink(missing_ok=True)


# --- Import resolution & precision-tiered edge resolution ---

def _manifest_map(conn: sqlite3.Connection, tree_key: str) -> dict[str, tuple[str, str]]:
    return {
        p: (s, l)
        for p, s, l in conn.execute("SELECT path, blob_key, lang FROM tree_manifests WHERE tree_key=?", (tree_key,))
    }


def _resolve_import_paths(caller_path: str, caller_lang: str, target_name: str, receiver: str,
                          all_paths: set[str], by_stem: dict[str, list[str]]) -> list[str]:
    matches: list[str] = []
    mod = receiver or target_name
    if not mod:
        return matches
    caller_dir = Path(caller_path).parent

    if caller_lang == "python":
        dots = len(mod) - len(mod.lstrip("."))
        stripped = mod.lstrip(".")
        rel_base = caller_dir
        for _ in range(max(0, dots - 1)):
            rel_base = rel_base.parent
        rel_parts = stripped.replace(".", "/") if stripped else ""
        candidates = []
        if dots > 0:
            if rel_parts:
                candidates += [(rel_base / f"{rel_parts}.py").as_posix(), (rel_base / rel_parts / "__init__.py").as_posix()]
            if target_name and target_name != "*":
                candidates += [(rel_base / f"{target_name}.py").as_posix(), (rel_base / target_name / "__init__.py").as_posix()]
        else:
            if rel_parts:
                candidates += [
                    f"{rel_parts}.py",
                    f"{rel_parts}/__init__.py",
                    (caller_dir / f"{rel_parts}.py").as_posix(),
                    (caller_dir / rel_parts / "__init__.py").as_posix(),
                ]
            if target_name and target_name != "*" and target_name != mod:
                combo = f"{rel_parts}/{target_name}" if rel_parts else target_name
                candidates += [f"{combo}.py", f"{combo}/__init__.py"]
        for c in candidates:
            norm = os.path.normpath(c)
            if norm in all_paths and norm not in matches:
                matches.append(norm)
        if not matches and stripped:
            last = stripped.split(".")[-1]
            for p in by_stem.get(last, ()):
                if p.endswith(".py") and p not in matches:
                    matches.append(p)
        return matches

    if caller_lang in ("typescript", "tsx", "javascript"):
        if mod.startswith("."):
            raw = os.path.normpath((caller_dir / mod).as_posix())
            base_no_ext = re.sub(r"\.(?:[cm]?js|[cm]?ts|jsx|tsx)$", "", raw)
            for cand in (
                raw,
                f"{base_no_ext}.ts", f"{base_no_ext}.tsx", f"{base_no_ext}.js", f"{base_no_ext}.jsx",
                f"{base_no_ext}.mts", f"{base_no_ext}.mjs",
                f"{base_no_ext}/index.ts", f"{base_no_ext}/index.tsx", f"{base_no_ext}/index.js", f"{base_no_ext}/index.jsx",
            ):
                if cand in all_paths and cand not in matches:
                    matches.append(cand)
        return matches

    if caller_lang == "rust":
        if "::" not in mod and receiver == target_name:
            for cand in ((caller_dir / f"{mod}.rs").as_posix(), (caller_dir / mod / "mod.rs").as_posix()):
                norm = os.path.normpath(cand)
                if norm in all_paths:
                    matches.append(norm)
        else:
            cleaned = re.sub(r"^(?:crate|super|self)::", "", mod)
            parts = [p for p in cleaned.split("::") if p and p != "*"]
            for cut in (len(parts), max(0, len(parts) - 1)):
                if cut == 0:
                    continue
                sub = "/".join(parts[:cut])
                for cand in (f"src/{sub}.rs", f"src/{sub}/mod.rs", f"{sub}.rs", f"{sub}/mod.rs"):
                    if cand in all_paths and cand not in matches:
                        matches.append(cand)
        return matches

    if caller_lang == "go":
        suffix = mod.rstrip("/")
        if suffix:
            tail = "/" + suffix.split("/")[-1] + "/"
            for p in all_paths:
                if p.endswith(".go") and (f"/{p}".find(tail) != -1 or Path(p).parent.as_posix().endswith(suffix)):
                    matches.append(p)
        return matches

    return matches


def _build_import_index(conn: sqlite3.Connection, tree_key: str, manifest: dict[str, tuple[str, str]]) -> dict[str, set[str]]:
    all_paths = set(manifest.keys())
    by_stem: dict[str, list[str]] = defaultdict(list)
    for p in all_paths:
        by_stem[Path(p).stem].append(p)
    imports_by_file: dict[str, set[str]] = defaultdict(set)
    rows = conn.execute(
        """SELECT m.path, m.lang, r.target_name, r.receiver
           FROM tree_manifests m JOIN blob_refs r ON r.blob_key=m.blob_key
           WHERE m.tree_key=? AND r.kind='imports'""",
        (tree_key,),
    ).fetchall()
    for path, lang, tname, recv in rows:
        for resolved in _resolve_import_paths(path, lang, tname, recv, all_paths, by_stem):
            if resolved != path:
                imports_by_file[path].add(resolved)
    return imports_by_file


def _swift_module_dir(path: str) -> str:
    parts = Path(path).parts
    return parts[0] if len(parts) > 1 else ""


def _classify_edge(caller_path: str, caller_lang: str, target_path: str, target_lang: str,
                   imported_files: set[str], total_name_matches: int, swift_same_mod_matches: int) -> str:
    if caller_path == target_path:
        return "exact_file"
    if target_path in imported_files:
        return "imported"
    if caller_lang == "swift" and target_lang == "swift" and _swift_module_dir(caller_path) == _swift_module_dir(target_path) and swift_same_mod_matches <= 2:
        return "imported"
    if total_name_matches == 1:
        return "unique"
    if total_name_matches <= AMBIGUOUS_LIMIT:
        return "ambiguous"
    return "high_collision"


def _find_defs(conn: sqlite3.Connection, tree_key: str, query: str) -> list[dict]:
    """Find definitions matching path:symbol, Qualified.Name, or exact/suffix name."""
    file_filter = None
    sym_query = query.strip()
    if ":" in sym_query and not sym_query.startswith(":"):
        maybe_path, maybe_sym = sym_query.rsplit(":", 1)
        if "/" in maybe_path or "." in maybe_path:
            file_filter = os.path.normpath(maybe_path)
            if file_filter.startswith(tree_key + "/"):
                file_filter = file_filter[len(tree_key) + 1:]
            sym_query = maybe_sym

    sql = """SELECT d.id, m.path, m.lang, d.name, d.qualified_name, d.kind, d.signature, d.doc, d.parent_name, d.start_line, d.end_line
             FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key
             WHERE m.tree_key=? AND (d.qualified_name=? OR d.name=?)"""
    params: list = [tree_key, sym_query, sym_query]
    if file_filter:
        sql += " AND (m.path=? OR m.path LIKE ?)"
        params += [file_filter, f"%/{file_filter}"]
    sql += " ORDER BY CASE WHEN d.qualified_name=? THEN 0 ELSE 1 END, m.path, d.start_line"
    params.append(sym_query)
    rows = conn.execute(sql, params).fetchall()
    return [
        dict(id=r[0], path=r[1], lang=r[2], name=r[3], qualified_name=r[4], kind=r[5],
             signature=r[6], doc=r[7], parent=r[8], start_line=r[9], end_line=r[10])
        for r in rows
    ]


def _repo_path(raw: str, folder, tree_key: str) -> str:
    """A path the caller named, relative to the checkout root. Relative paths start at the caller's folder, as in a
    shell, or at the root, as in this tool's own output. The root itself is an empty string."""
    root = Path(tree_key)
    for base in (Path(os.path.realpath(str(folder))), root):
        full = Path(os.path.normpath(base / raw))
        full = Path(os.path.realpath(full.parent)) / full.name
        if os.path.lexists(full) and (full == root or root in full.parents):
            rel = full.relative_to(root).as_posix()
            return "" if rel == "." else rel
    return os.path.normpath(raw).lstrip("/")


def _trim_budget(text: str, budget: int = DEFAULT_OUTPUT_BUDGET) -> str:
    if len(text.encode("utf-8")) <= budget:
        return text
    lines = text.splitlines()
    out = []
    size = 0
    note = "\n... (output truncated to budget)"
    limit = max(200, budget - len(note))
    for line in lines:
        add = len(line.encode("utf-8")) + 1
        if size + add > limit:
            break
        out.append(line)
        size += add
    return "\n".join(out) + note


# --- Public query functions ---

def query_status(root: Path, folder: str, as_json: bool = False) -> str:
    conn, _, status = sync_tree(root, folder)
    conn.close()
    if as_json:
        return json.dumps(status, indent=2)
    langs = ", ".join(f"{k}: {v}" for k, v in status["languages"].items()) or "none"
    return f"state: {status['state']}\nfiles: {status['files']}\nsymbols: {status['symbols']}\nedges: {status['edges']}\nlanguages: {langs}"


def query_map(root: Path, folder: str, subpath: str | None = None, limit: int = 30, as_json: bool = False) -> str:
    conn, tree_key, status = sync_tree(root, folder)
    try:
        manifest = _manifest_map(conn, tree_key)
        inside = _repo_path(subpath, folder, tree_key) if subpath else ""
        filtered = {p: v for p, v in manifest.items() if not inside or p == inside or p.startswith(inside + "/")}
        imports = _build_import_index(conn, tree_key, manifest)
        in_degree: dict[str, int] = defaultdict(int)
        for src, targets in imports.items():
            for tgt in targets:
                if tgt in filtered:
                    in_degree[tgt] += 1

        # Add symbol cross-file reference popularity.
        defs_by_name: dict[tuple, list[str]] = defaultdict(list)
        defs_by_file: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        for path, lang, name, qname, kind, start in conn.execute(
            """SELECT m.path, m.lang, d.name, d.qualified_name, d.kind, d.start_line
               FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key
               WHERE m.tree_key=? ORDER BY m.path, d.start_line""",
            (tree_key,),
        ):
            defs_by_name[family_of(lang), name].append(path)
            if path in filtered and kind in ("class", "struct", "interface", "protocol", "enum", "function"):
                defs_by_file[path].append((kind, qname, start))

        for path, lang, tname in conn.execute(
            """SELECT m.path, m.lang, r.target_name FROM tree_manifests m JOIN blob_refs r ON r.blob_key=m.blob_key
               WHERE m.tree_key=? AND r.kind IN ('calls','extends','implements')""",
            (tree_key,),
        ):
            targets = defs_by_name.get((family_of(lang), tname))
            if targets and len(targets) <= 3:
                for tp in targets:
                    if tp != path and tp in filtered:
                        in_degree[tp] += 1

        ranked = sorted(
            filtered.keys(),
            key=lambda p: (-in_degree.get(p, 0), -len(defs_by_file.get(p, ())), p),
        )[:limit]

        entries = []
        for p in ranked:
            top_syms = [q for _, q, _ in defs_by_file.get(p, ())[:5]]
            entries.append(dict(path=p, lang=filtered[p][1], inbound=in_degree.get(p, 0), symbols=top_syms))

        if as_json:
            return json.dumps(dict(status=status, files=entries), indent=2)
        langs = ", ".join(f"{k}: {v}" for k, v in status["languages"].items()) or "none"
        lines = [f"Repository map ({len(filtered)} files; {status['symbols']} symbols; {langs}):"]
        for item in entries:
            syms = ", ".join(item["symbols"]) if item["symbols"] else "(no top-level symbols)"
            lines.append(f"  {item['path']}  [in:{item['inbound']}]  {syms}")
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_search(root: Path, folder: str, query: str, kind: str | None = None, limit: int = 25, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        tokens = [t for t in re.split(r"[^A-Za-z0-9_]+", query.strip()) if t]
        if not tokens:
            return "[]" if as_json else "No query provided."
        fts_expr = " AND ".join(f'"{t.lower()}"*' for t in tokens)
        sql = """SELECT m.path, d.kind, d.qualified_name, d.start_line, d.end_line, d.signature
                 FROM defs_fts f
                 JOIN blob_defs d ON d.id=f.rowid
                 JOIN tree_manifests m ON m.blob_key=d.blob_key AND m.tree_key=?
                 WHERE defs_fts MATCH ?"""
        params: list = [tree_key, fts_expr]
        if kind:
            sql += " AND d.kind=?"
            params.append(kind)
        sql += " ORDER BY CASE WHEN lower(d.name)=lower(?) THEN 0 WHEN lower(d.qualified_name)=lower(?) THEN 1 ELSE 2 END, bm25(defs_fts), m.path, d.start_line LIMIT ?"
        params += [query.strip(), query.strip(), limit]
        rows = conn.execute(sql, params).fetchall()
        results = [
            dict(path=r[0], kind=r[1], qualified_name=r[2], start_line=r[3], end_line=r[4], signature=r[5])
            for r in rows
        ]
        # Also match file paths if query looks like a filename/path fragment.
        if len(results) < limit:
            like = f"%{query.strip()}%"
            for (path,) in conn.execute(
                "SELECT path FROM tree_manifests WHERE tree_key=? AND path LIKE ? ORDER BY path LIMIT ?",
                (tree_key, like, max(1, limit - len(results))),
            ):
                if not any(r["path"] == path and r["kind"] == "file" for r in results):
                    results.append(dict(path=path, kind="file", qualified_name=path, start_line=1, end_line=1, signature=""))
        if as_json:
            return json.dumps(results, indent=2)
        if not results:
            return f"No matches for {query!r}."
        lines = [
            f"{r['kind']:10} {r['qualified_name']}  {r['path']}:{r['start_line']}-{r['end_line']}  {r['signature']}".rstrip()
            for r in results
        ]
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_outline(root: Path, folder: str, rel_path: str, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        clean = _repo_path(rel_path, folder, tree_key)
        rows = conn.execute(
            """SELECT d.kind, d.qualified_name, d.start_line, d.end_line, d.signature, d.doc
               FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key
               WHERE m.tree_key=? AND m.path=? ORDER BY d.start_line, d.id""",
            (tree_key, clean),
        ).fetchall()
        items = [dict(kind=r[0], qualified_name=r[1], start_line=r[2], end_line=r[3], signature=r[4], doc=r[5]) for r in rows]
        if as_json:
            return json.dumps(items, indent=2)
        if not items:
            return f"No indexed symbols in {clean}."
        lines = [f"Outline of {clean} ({len(items)} symbols):"]
        for it in items:
            lines.append(f"  L{it['start_line']}-{it['end_line']} [{it['kind']}] {it['qualified_name']} — {it['signature']}")
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_symbol(root: Path, folder: str, query: str, snippet: bool = False, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        defs = _find_defs(conn, tree_key, query)
        folder_path = Path(tree_key)
        if snippet:
            for d in defs[:10]:
                fp = folder_path / d["path"]
                if _own_file(fp):
                    src_lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
                    s = max(0, d["start_line"] - 1)
                    e = min(len(src_lines), d["end_line"], s + 40)
                    d["snippet"] = "\n".join(f"{i + 1}: {src_lines[i]}" for i in range(s, e))
        if as_json:
            return json.dumps(defs, indent=2)
        if not defs:
            return f"Symbol not found: {query}"
        blocks = []
        for d in defs[:10]:
            head = f"[{d['kind']}] {d['qualified_name']}  ({d['path']}:{d['start_line']}-{d['end_line']})"
            part = [head, f"  {d['signature']}"]
            if d.get("doc"):
                part.append(f"  doc: {d['doc']}")
            if d.get("snippet"):
                part.append(d["snippet"])
            blocks.append("\n".join(part))
        return _trim_budget("\n\n".join(blocks))
    finally:
        conn.close()


def _incoming_edges(conn: sqlite3.Connection, tree_key: str, manifest: dict[str, tuple[str, str]],
                    imports: dict[str, set[str]], target_def: dict, include_all: bool = False) -> tuple[list[dict], int]:
    tname = target_def["name"]
    tpath = target_def["path"]
    tlang = target_def["lang"]
    family = family_of(tlang)
    same_family = f"m.lang IN ({','.join('?' * len(family))})"
    all_defs_for_name = conn.execute(
        f"""SELECT m.path, m.lang FROM tree_manifests m JOIN blob_defs d ON d.blob_key=m.blob_key
           WHERE m.tree_key=? AND d.name=? AND {same_family}""",
        (tree_key, tname, *family),
    ).fetchall()
    total_matches = len(all_defs_for_name)
    swift_mod = _swift_module_dir(tpath)
    swift_same_mod = sum(1 for p, l in all_defs_for_name if l == "swift" and _swift_module_dir(p) == swift_mod)

    rows = conn.execute(
        f"""SELECT m.path, m.lang, r.from_qualified, r.receiver, r.kind, r.line
           FROM tree_manifests m JOIN blob_refs r ON r.blob_key=m.blob_key
           WHERE m.tree_key=? AND r.target_name=? AND r.kind IN ('calls','extends','implements','references')
           AND {same_family} ORDER BY m.path, r.line""",
        (tree_key, tname, *family),
    ).fetchall()

    edges = []
    suppressed = 0
    parent_type = target_def.get("parent") or ""
    for cpath, clang, from_q, recv, rkind, line in rows:
        # Skip self-definition line.
        if cpath == tpath and target_def["start_line"] <= line <= target_def["end_line"] and from_q == target_def["qualified_name"]:
            continue
        prec = _classify_edge(cpath, clang, tpath, tlang, imports.get(cpath, set()), total_matches, swift_same_mod)
        # If receiver explicitly names the parent type/module, promote ambiguous to imported.
        if prec in ("ambiguous", "high_collision") and recv:
            recv_tail = recv.split(".")[-1].split("::")[-1]
            if parent_type and recv_tail == parent_type:
                prec = "imported"
            elif recv_tail == Path(tpath).stem:
                prec = "imported"
        if prec == "high_collision" and not include_all:
            suppressed += 1
            continue
        edges.append(dict(
            caller=from_q or Path(cpath).name,
            path=cpath,
            line=line,
            kind=rkind,
            receiver=recv,
            precision=prec,
            same_name=total_matches,
        ))
    return edges, suppressed


def query_callers(root: Path, folder: str, query: str, depth: int = 1, include_all: bool = False, as_json: bool = False) -> str:
    depth = max(1, min(3, depth))
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        defs = _find_defs(conn, tree_key, query)
        if not defs:
            return "[]" if as_json else f"Symbol not found: {query}"
        manifest = _manifest_map(conn, tree_key)
        imports = _build_import_index(conn, tree_key, manifest)

        visited = {(d["path"], d["qualified_name"]) for d in defs}
        frontier = list(defs)
        all_hops = []
        total_suppressed = 0
        for hop in range(1, depth + 1):
            next_frontier = []
            for tgt in frontier:
                edges, sup = _incoming_edges(conn, tree_key, manifest, imports, tgt, include_all=include_all)
                total_suppressed += sup
                for e in edges:
                    all_hops.append(dict(hop=hop, target=tgt["qualified_name"], **e))
                    if hop < depth and e["caller"]:
                        key = (e["path"], e["caller"])
                        if key not in visited:
                            visited.add(key)
                            next_defs = _find_defs(conn, tree_key, f"{e['path']}:{e['caller']}")
                            next_frontier.extend(next_defs)
            frontier = next_frontier
            if not frontier:
                break

        if as_json:
            return json.dumps(dict(symbol=query, callers=all_hops, suppressed=total_suppressed), indent=2)
        if not all_hops:
            note = f" ({total_suppressed} high-collision matches omitted; pass --all to expand)" if total_suppressed else ""
            return f"No callers found for {query}.{note}"
        lines = [f"Callers of {query} (depth={depth}):"]
        for item in all_hops:
            indent = "  " * item["hop"]
            lines.append(f"{indent}{item['caller']}  [{item['kind']}:{item['precision']}]  {item['path']}:{item['line']} -> {item['target']}")
        if total_suppressed:
            lines.append(f"  ({total_suppressed} high-collision matches omitted; pass --all to expand)")
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_callees(root: Path, folder: str, query: str, depth: int = 1, include_all: bool = False, as_json: bool = False) -> str:
    depth = max(1, min(3, depth))
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        defs = _find_defs(conn, tree_key, query)
        if not defs:
            return "[]" if as_json else f"Symbol not found: {query}"
        manifest = _manifest_map(conn, tree_key)
        imports = _build_import_index(conn, tree_key, manifest)

        visited = {(d["path"], d["qualified_name"]) for d in defs}
        frontier = list(defs)
        all_hops = []
        for hop in range(1, depth + 1):
            next_frontier = []
            for src in frontier:
                blob_key = manifest.get(src["path"], (None, None))[0]
                if not blob_key:
                    continue
                refs = conn.execute(
                    """SELECT target_name, receiver, kind, line FROM blob_refs
                       WHERE blob_key=? AND from_qualified=? AND kind IN ('calls','extends','implements','references')
                       ORDER BY line""",
                    (blob_key, src["qualified_name"]),
                ).fetchall()
                imp_set = imports.get(src["path"], set())
                for tname, recv, rkind, line in refs:
                    cand_defs = [d for d in _find_defs(conn, tree_key, tname) if d["lang"] in family_of(src["lang"])]
                    if not cand_defs:
                        continue
                    swift_mod = _swift_module_dir(src["path"])
                    swift_same = sum(1 for d in cand_defs if d["lang"] == "swift" and _swift_module_dir(d["path"]) == swift_mod)
                    chosen = []
                    for cd in cand_defs:
                        prec = _classify_edge(src["path"], src["lang"], cd["path"], cd["lang"], imp_set, len(cand_defs), swift_same)
                        if prec != "high_collision" or include_all:
                            chosen.append((cd, prec))
                    for cd, prec in chosen[:5]:
                        all_hops.append(dict(
                            hop=hop,
                            source=src["qualified_name"],
                            target=cd["qualified_name"],
                            path=cd["path"],
                            line=cd["start_line"],
                            call_line=line,
                            kind=rkind,
                            precision=prec,
                        ))
                        if hop < depth:
                            key = (cd["path"], cd["qualified_name"])
                            if key not in visited:
                                visited.add(key)
                                next_frontier.append(cd)
            frontier = next_frontier
            if not frontier:
                break

        if as_json:
            return json.dumps(dict(symbol=query, callees=all_hops), indent=2)
        if not all_hops:
            return f"No resolved callees found for {query}."
        lines = [f"Callees of {query} (depth={depth}):"]
        for item in all_hops:
            indent = "  " * item["hop"]
            lines.append(f"{indent}{item['source']} (L{item['call_line']}) -> {item['target']}  [{item['kind']}:{item['precision']}]  {item['path']}:{item['line']}")
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_imports(root: Path, folder: str, rel_path: str, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        clean = _repo_path(rel_path, folder, tree_key)
        manifest = _manifest_map(conn, tree_key)
        if clean not in manifest:
            return "[]" if as_json else f"File not in graph: {clean}"
        imports = _build_import_index(conn, tree_key, manifest)
        resolved = sorted(imports.get(clean, set()))
        raw = [
            dict(name=r[0], receiver=r[1], line=r[2])
            for r in conn.execute(
                "SELECT target_name, receiver, line FROM blob_refs WHERE blob_key=? AND kind='imports' ORDER BY line",
                (manifest[clean][0],),
            )
        ]
        if as_json:
            return json.dumps(dict(path=clean, resolved=resolved, raw=raw), indent=2)
        lines = [f"Imports of {clean}:"]
        if resolved:
            lines.append("  Local files:")
            lines.extend(f"    {p}" for p in resolved)
        if raw:
            lines.append("  Statements:")
            for r in raw:
                label = f"{r['receiver']}.{r['name']}" if r["receiver"] and r["receiver"] != r["name"] else r["name"]
                lines.append(f"    L{r['line']}: {label}")
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


def query_importers(root: Path, folder: str, rel_path: str, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        clean = _repo_path(rel_path, folder, tree_key)
        manifest = _manifest_map(conn, tree_key)
        imports = _build_import_index(conn, tree_key, manifest)
        importers = sorted(src for src, targets in imports.items() if clean in targets)
        if as_json:
            return json.dumps(dict(path=clean, importers=importers), indent=2)
        if not importers:
            return f"No local files import {clean}."
        lines = [f"Importers of {clean} ({len(importers)}):"]
        lines.extend(f"  {p}" for p in importers)
        return _trim_budget("\n".join(lines))
    finally:
        conn.close()


# --- Diff parsing and blast-radius analysis ---

def parse_diff_hunks(diff_text: str) -> dict[str, dict]:
    """Map changed file path -> {'from': old path, 'old': removed lines, 'new': added lines, 'shown': visible lines}.

    'old', 'new' and 'shown' are (start, end) ranges. Context lines count only as shown: a function that merely
    stands next to a change is not modified."""
    hunks: dict[str, dict] = {}
    current = None
    old_line = new_line = old_left = new_left = 0

    def add(ranges: list, line: int) -> None:
        if ranges and ranges[-1][1] == line - 1:
            ranges[-1] = (ranges[-1][0], line)
        else:
            ranges.append((line, line))

    for line in diff_text.split("\n"):
        if current is not None and (old_left > 0 or new_left > 0) and line[:1] != "\\":
            if line[:1] == "-":
                add(current["old"], old_line)
            elif line[:1] == "+":
                add(current["new"], new_line)
            if line[:1] != "+":
                old_line, old_left = old_line + 1, old_left - 1
            if line[:1] != "-":
                new_line, new_left = new_line + 1, new_left - 1
            continue
        if line.startswith("diff --git "):
            m = DIFF_HEADER.match(line)
            current = hunks.setdefault(m.group(2), {"from": m.group(2), "old": [], "new": [], "shown": []}) if m else None
            continue
        if current is None:
            continue
        if line.startswith("rename from "):
            current["from"] = line[len("rename from "):]
            continue
        hm = HUNK_HEADER.match(line)
        if hm:
            old_line, new_line = int(hm.group(1)), int(hm.group(3))
            old_left = int(hm.group(2)) if hm.group(2) is not None else 1
            new_left = int(hm.group(4)) if hm.group(4) is not None else 1
            if new_left > 0:
                current["shown"].append((new_line, new_line + new_left - 1))
    return hunks


def _commit(folder: Path, rev: str) -> str | None:
    """The full ID of a revision. Only this reaches later Git commands, so a revision can never act as an option."""
    out = (_git(folder, "rev-parse", "--verify", "--quiet", "--end-of-options", rev + "^{commit}") or "").strip()
    return out if re.fullmatch(r"[0-9a-f]{40,64}", out) else None


def _branch_start(folder: Path) -> str:
    """Where the current branch's own changes start: the same commit a review compares against, or HEAD."""
    import workstream_review  # It imports this module.
    branch = (_git(folder, "symbolic-ref", "--quiet", "--short", "HEAD") or "").strip()
    try:
        return workstream_review.start_revision({"worktreeBranch": branch}, folder)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "HEAD"


def _ranges_overlap(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(not (end < rs or start > re_) for rs, re_ in ranges)


def _source_line(folder: Path, rel_path: str, line: int, sources: dict[str, list[str]]) -> str:
    if rel_path not in sources:
        read = _read_disk_file(folder / rel_path, rel_path)
        sources[rel_path] = read[1].decode("utf-8", errors="replace").split("\n") if read else []
    lines = sources[rel_path]
    return lines[line - 1].strip()[:CONTEXT_CHARS] if 0 < line <= len(lines) else ""


def _compute_impact(conn: sqlite3.Connection, tree_key: str, folder: Path,
                    diff_text: str | None = None, paths: list[str] | None = None,
                    base_rev: str | None = None, max_ambiguous: int = AMBIGUOUS_LIMIT) -> dict:
    manifest = _manifest_map(conn, tree_key)
    imports = _build_import_index(conn, tree_key, manifest)
    hunks = parse_diff_hunks(diff_text) if diff_text else {}
    base_rev = _commit(folder, base_rev) if base_rev else None
    whole = [(1, 10**9)]

    if not hunks and paths:
        for named in paths:
            inside = [p for p in manifest if p == named or not named or p.startswith(named + "/")]
            for p in inside or [named]:  # A deleted file is no longer in the manifest.
                hunks[p] = {"from": p, "old": whole, "new": whole, "shown": whole}
    elif not hunks and not paths:
        raw = _git(folder, "-c", "core.quotePath=false", "diff", *DIFF_OPTIONS, base_rev, "--") if base_rev else None
        hunks = parse_diff_hunks(raw or "")
        # Include untracked supported files as new-file hunks.
        st = _git(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all", binary=True) or b""
        for item in st.split(b"\x00"):
            if item.startswith(b"?? "):
                rel = item[3:].decode("utf-8", errors="surrogateescape")
                if rel in manifest:
                    hunks.setdefault(rel, {"from": rel, "old": [], "new": whole, "shown": whole})

    changed_files = set(hunks.keys())
    modified_defs: list[dict] = []
    seen_defs: set[tuple[str, str]] = set()

    # 1) Symbols in current worktree overlapping new hunks.
    for rel, hr in hunks.items():
        if rel not in manifest or not hr["new"]:
            continue
        blob_key, lang = manifest[rel]
        rows = conn.execute(
            """SELECT id, name, qualified_name, kind, signature, doc, parent_name, start_line, end_line
               FROM blob_defs WHERE blob_key=? ORDER BY start_line""",
            (blob_key,),
        ).fetchall()
        for r in rows:
            if _ranges_overlap(r[7], r[8], hr["new"]):
                key = (rel, r[2])
                if key not in seen_defs:
                    seen_defs.add(key)
                    modified_defs.append(dict(
                        id=r[0], path=rel, lang=lang, name=r[1], qualified_name=r[2],
                        kind=r[3], signature=r[4], doc=r[5], parent=r[6], start_line=r[7], end_line=r[8],
                    ))

    # 2) Deleted/renamed symbols from base_rev overlapping old hunks.
    helper = find_helper()
    if base_rev and helper:
        base_items = []
        base_meta: dict[str, tuple[str, str]] = {}
        for rel, hr in hunks.items():
            lang = language_for(rel)
            if not lang or not hr["old"]:
                continue
            raw = _git(folder, "cat-file", "blob", f"{base_rev}:{hr['from']}", binary=True)
            if raw and len(raw) <= MAX_FILE_BYTES and not _is_binary(raw):
                bid = f"base:{rel}"
                base_items.append({"id": bid, "lang": lang, "content": raw.decode("utf-8", errors="replace")})
                base_meta[bid] = (rel, lang)
        if base_items:
            try:
                base_parsed = parse_blobs(base_items, helper, timeout=4.0)
            except Exception:
                base_parsed = {}
            for bid, row in base_parsed.items():
                rel, lang = base_meta[bid]
                old_ranges = hunks[rel]["old"]
                for d in row.get("defs") or ():
                    if _ranges_overlap(int(d["start_line"]), int(d["end_line"]), old_ranges):
                        qname = d.get("qualified_name") or d.get("name") or ""
                        key = (rel, qname)
                        if key in seen_defs:
                            continue
                        seen_defs.add(key)
                        # A symbol that only lost lines still exists: name its current place.
                        kept = next((k for k in _find_defs(conn, tree_key, qname)
                                     if k["path"] == rel and k["qualified_name"] == qname), None)
                        if kept:
                            modified_defs.append(kept)
                        else:
                            modified_defs.append(dict(
                                id=0, path=rel, lang=lang, name=d["name"], qualified_name=qname,
                                kind=d.get("kind") or "symbol", signature=d.get("signature") or "",
                                doc="", parent=d.get("parent") or "",
                                start_line=int(d["start_line"]), end_line=int(d["end_line"]),
                            ))

    # Resolve external callers & conformers outside changed files/hunks.
    impacted_symbols = []
    sources: dict[str, list[str]] = {}
    for mdef in modified_defs:
        edges, _ = _incoming_edges(conn, tree_key, manifest, imports, mdef, include_all=False)
        external = []
        for e in edges:
            if e["precision"] == "ambiguous" and e["same_name"] > max_ambiguous:
                continue
            # Exclude calls the diff already shows.
            if e["path"] in hunks and _ranges_overlap(e["line"], e["line"], hunks[e["path"]]["shown"]):
                continue
            if e["path"] == mdef["path"]:
                continue
            external.append(e)
        if external:
            impacted_symbols.append(dict(
                symbol=mdef["qualified_name"],
                kind=mdef["kind"],
                path=mdef["path"],
                line=mdef["start_line"],
                callers=[dict(e, context=_source_line(folder, e["path"], e["line"], sources)) for e in external[:15]],
            ))

    external_importers = {}
    for rel in sorted(changed_files):
        imps = sorted(src for src, targets in imports.items() if rel in targets and src not in changed_files)
        if imps:
            external_importers[rel] = imps[:15]

    return dict(
        changed_files=sorted(changed_files),
        modified_symbols=[f"{d['qualified_name']} ({d['path']}:{d['start_line']})" for d in modified_defs],
        impacted=impacted_symbols,
        external_importers=external_importers,
    )


def format_impact(data: dict, header: str = "Blast radius (untouched external references to modified symbols):",
                  max_bytes: int = DEFAULT_OUTPUT_BUDGET) -> str:
    if not data["impacted"] and not data["external_importers"]:
        return ""
    lines = [header]
    for item in data["impacted"]:
        lines.append(f"- {item['symbol']} ({item['path']}:{item['line']}):")
        for c in item["callers"]:
            lines.append(f"    {c['caller']} [{c['kind']}:{c['precision']}] {c['path']}:{c['line']}" + (f": {c['context']}" if c["context"] else ""))
    if data["external_importers"]:
        lines.append("- External files importing changed modules:")
        for mod, imps in data["external_importers"].items():
            lines.append(f"    {mod} <- {', '.join(imps)}")
    return _trim_budget("\n".join(lines), budget=max_bytes)


def query_impact(root: Path, folder: str, paths: list[str] | None = None,
                 base_rev: str | None = None, as_json: bool = False) -> str:
    conn, tree_key, _ = sync_tree(root, folder)
    try:
        tree = Path(tree_key)
        if base_rev and not _commit(tree, base_rev):
            raise ValueError(f"Unknown revision: {base_rev}")
        data = _compute_impact(conn, tree_key, tree, paths=[_repo_path(p, folder, tree_key) for p in paths or ()],
                               base_rev=base_rev or _branch_start(tree))
        if as_json:
            return json.dumps(data, indent=2)
        text = format_impact(data)
        if not text:
            if not data["changed_files"]:
                return "No modified files detected."
            return f"No untouched external callers or importers found for {len(data['changed_files'])} changed file(s)."
        return text
    finally:
        conn.close()


def review_impact(root: Path, meta: dict, diff_file: Path, *, timeout: float = 5.0, max_bytes: int = 6000) -> str | None:
    """Blast-radius summary for workstream_review.handoff, or None when there is nothing to add.

    Everything happens in a process group of its own, which is killed when the time is up: finding the base, the wait for
    the repository lock, Git, the parser and reading the diff all count. A review must not wait for a large repository's
    first index. Raises on timeout or failure."""
    deadline = time.monotonic() + timeout
    if not find_helper():
        return None
    request = dict(meta={k: meta[k] for k in REVIEW_META if meta.get(k)}, diff=str(diff_file), max_bytes=max_bytes)
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--review"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                            env=dict(os.environ, MERIDIAN_HOME=str(root)))
    try:
        out, err = proc.communicate(json.dumps(request).encode("ascii"), timeout=max(0, deadline - time.monotonic()))
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    if proc.returncode:
        raise RuntimeError(err.decode(errors="replace").strip()[-300:] or f"exited {proc.returncode}")
    return out.decode("utf-8") or None


def _review_worker(root: Path) -> None:
    import workstream_review  # It imports this module.
    request = json.loads(sys.stdin.buffer.read())
    meta = request["meta"]
    diff = Path(request["diff"]).read_bytes().decode("utf-8", errors="replace")
    if not any(language_for(p) for p in parse_diff_hunks(diff)):
        return
    base = meta.get("worktreeBase")
    if meta.get("worktreeRoot"):
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            base = workstream_review.start_revision(meta, tree_root(meta))
    conn, tree_key, _ = sync_tree(root, meta, force=True)
    try:
        data = _compute_impact(conn, tree_key, Path(tree_key), diff_text=diff, base_rev=base,
                               max_ambiguous=REVIEW_AMBIGUOUS_LIMIT)
    finally:
        conn.close()
    text = format_impact(
        data,
        header="AST-derived external callers, conformers, and importers outside this diff that reference modified symbols:",
        max_bytes=request["max_bytes"],
    )
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))


# --- CLI entrypoint ---

def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="meridian-graph", description="Query Meridian's local Tree-sitter code graph.")
    parser.add_argument("--repo", default=None, help="Repository or worktree folder (default: current directory)")
    parser.add_argument("--warm", nargs="+", help=argparse.SUPPRESS)
    parser.add_argument("--review", action="store_true", dest="as_review_worker", help=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="command")

    p_status = sub.add_parser("status", help="Show code graph status")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_map = sub.add_parser("map", help="Show repository or directory structural map")
    p_map.add_argument("subpath", nargs="?", default=None)
    p_map.add_argument("--limit", type=int, default=30)
    p_map.add_argument("--json", action="store_true", dest="as_json")

    p_search = sub.add_parser("search", help="Search symbols and files")
    p_search.add_argument("query")
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--limit", type=int, default=25)
    p_search.add_argument("--json", action="store_true", dest="as_json")

    p_outline = sub.add_parser("outline", help="List symbols defined in a file")
    p_outline.add_argument("path")
    p_outline.add_argument("--json", action="store_true", dest="as_json")

    p_symbol = sub.add_parser("symbol", help="Inspect symbol definition(s)")
    p_symbol.add_argument("query")
    p_symbol.add_argument("--snippet", action="store_true")
    p_symbol.add_argument("--json", action="store_true", dest="as_json")

    p_callers = sub.add_parser("callers", help="Show incoming callers/references")
    p_callers.add_argument("symbol")
    p_callers.add_argument("--depth", type=int, default=1)
    p_callers.add_argument("--all", action="store_true", dest="include_all")
    p_callers.add_argument("--json", action="store_true", dest="as_json")

    p_callees = sub.add_parser("callees", help="Show outgoing callees/references")
    p_callees.add_argument("symbol")
    p_callees.add_argument("--depth", type=int, default=1)
    p_callees.add_argument("--all", action="store_true", dest="include_all")
    p_callees.add_argument("--json", action="store_true", dest="as_json")

    p_imports = sub.add_parser("imports", help="Show imports of a file")
    p_imports.add_argument("path")
    p_imports.add_argument("--json", action="store_true", dest="as_json")

    p_importers = sub.add_parser("importers", help="Show files importing a file")
    p_importers.add_argument("path")
    p_importers.add_argument("--json", action="store_true", dest="as_json")

    p_impact = sub.add_parser("impact", help="Show external blast radius of modified files")
    p_impact.add_argument("paths", nargs="*")
    p_impact.add_argument("--base", default=None)
    p_impact.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    root = resolve_root()

    if args.warm:
        run_warm(root, args.warm[0], args.warm[1] if len(args.warm) > 1 else None)
        return 0

    if args.as_review_worker:
        _review_worker(root)
        return 0

    if not args.command:
        parser.print_help()
        return 0

    folder = os.path.realpath(args.repo or os.getcwd())
    try:
        if args.command == "status":
            out = query_status(root, folder, as_json=args.as_json)
        elif args.command == "map":
            out = query_map(root, folder, subpath=args.subpath, limit=args.limit, as_json=args.as_json)
        elif args.command == "search":
            out = query_search(root, folder, args.query, kind=args.kind, limit=args.limit, as_json=args.as_json)
        elif args.command == "outline":
            out = query_outline(root, folder, args.path, as_json=args.as_json)
        elif args.command == "symbol":
            out = query_symbol(root, folder, args.query, snippet=args.snippet, as_json=args.as_json)
        elif args.command == "callers":
            out = query_callers(root, folder, args.symbol, depth=args.depth, include_all=args.include_all, as_json=args.as_json)
        elif args.command == "callees":
            out = query_callees(root, folder, args.symbol, depth=args.depth, include_all=args.include_all, as_json=args.as_json)
        elif args.command == "imports":
            out = query_imports(root, folder, args.path, as_json=args.as_json)
        elif args.command == "importers":
            out = query_importers(root, folder, args.path, as_json=args.as_json)
        elif args.command == "impact":
            out = query_impact(root, folder, paths=args.paths or None, base_rev=args.base, as_json=args.as_json)
        else:
            parser.print_help()
            return 2
    except Exception as exc:
        print(f"meridian-graph: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
