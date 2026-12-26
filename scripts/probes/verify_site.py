#!/usr/bin/env python3
"""Verify the static Meridian marketing site in a real headless Chrome instance.

Serves site/ under a GitHub Pages-style subpath (/meridian/), drives real hit-tested
CDP mouse clicks and keyboard events (zero external Python dependencies), and verifies:
- Static PNG dimensions, icon SHA-256 parity with docs/images/icon.png, and OG image
  provenance by re-rendering scripts/probes/og-card.html via headless Chrome and
  comparing SHA-256 against committed site/assets/og-image.png
- Exact README donation URL parity (GitHub Sponsors + PayPal) and repo file link existence
- Docs-anchored APFS copy-on-write + eligibility + link rewriting + ".env and .env.*" shared symlinks +
  exact fallback assertions verified against git show HEAD:docs/workstreams.md (32 negative inversions
  rejected), origin-fallback checks, and scoped standing-rules + review-handoff parity against
  git show HEAD:docs/bots.md (with negative hook-attribution & every-handoff regression self-tests)
- Document title and Open Graph / Twitter metadata assertions (slogan, subtitle, OG image URL)
- Static site/index.html source check + live initial DOM check for #wf-detail (kicker, selected review
  node, title, desc, note, 4 metrics, Example data pill) + persistent "Example data" badge, complete
  expected description, note, and all 4/4 exact metric rows across real clicks on ALL 11/11 Workflow nodes,
  plus settled (>160ms) pointer vs keyboard Tab+Enter focus-visible checks on normal (implement) and
  retro/badge (rules) nodes, verifying the inner "2 proposed" badge stays purple and un-ringed before
  selection, on pointer selection, and on keyboard focus
- Back-to-top #top navigation from a scrolled position for both header and footer brand links
- Reduced-motion-at-load behavior (terminal opacity, SVG SMIL pause, hidden dots, scroll-behavior)
- Frame-to-frame SVG motion movement and zero stray (0,0) pulse dots across all six animated sections
- Tablet nav behavior at 768px, 820px, 920px, 921px, and 960px
- All 6/6 Bot spotlight tabs (switching back to manager + direct ArrowRight -> Scout), all 6/6 Workflow Loop
  tabs (switching back to worktrees + ArrowRight), 4/4 Agents + 6/6 Bento hover transitions & clipping checks,
  all 8/8 FAQ items, sticky anchor scroll, full CTA install command visibility, and DOM-enumerated clipboard
  readback (with unique pre-click sentinel seeding) on all 3/3 copy buttons + stubbed CTA copy failure handling
- Mobile 390x844 portrait (per-section non-clipping, horizontal workflow scroll+click, non-overlapping source-build
  Copy button, drawer auto-close on Install/brand/1024px resize) + 844x390 landscape drawer scrolling/reachability
- Optional --check-external flag performing live HTTP HEAD checks on all external hrefs + raw install.sh URL
- End-of-run scan across all HTTP, Network.loadingFailed, and JS/console events, with temp profile cleanup
"""
import argparse
import base64
import hashlib
import http.server
import json
import os
import posixpath
import re
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
SUBPATH = "/meridian"


def make_subpath_handler(site_dir: Path):
    """Serve site_dir mounted at /meridian/ to match GitHub Pages project URLs."""
    base = site_dir.resolve()

    class SubpathHandler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path: str) -> str:
            parsed = urllib.parse.urlsplit(path).path
            if parsed == SUBPATH or parsed == SUBPATH + "/":
                rel = "index.html"
            elif parsed.startswith(SUBPATH + "/"):
                rel = parsed[len(SUBPATH) + 1:]
            else:
                return str(base / "__nonexistent_outside_subpath__")
            clean = posixpath.normpath(urllib.parse.unquote(rel)).lstrip("/")
            if clean.startswith(".."):
                return str(base / "__nonexistent_traversal__")
            return str(base / clean)

        def log_message(self, format, *args):
            pass

    return SubpathHandler


def start_server(site_dir: Path):
    httpd = socketserver.TCPServer(("127.0.0.1", 0), make_subpath_handler(site_dir))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def png_dimensions(path: Path):
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise AssertionError(f"{path} is not a valid PNG")
    return struct.unpack("!II", data[16:24])


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_og_provenance(repo_root: Path, committed_og: Path) -> str:
    """Re-render scripts/probes/og-card.html and verify SHA-256 matches site/assets/og-image.png."""
    template = repo_root / "scripts" / "probes" / "og-card.html"
    assert template.is_file(), f"Missing reproducible OG template: {template}"
    tmp_dir = Path(tempfile.mkdtemp(prefix="meridian-og-check-"))
    try:
        rendered = tmp_dir / "og-rendered.png"
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--window-size=1200,630",
                f"--screenshot={rendered}",
                template.resolve().as_uri(),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert png_dimensions(rendered) == (1200, 630), f"Rendered OG dimensions mismatch: {png_dimensions(rendered)}"
        expected_sha = sha256_file(committed_og)
        actual_sha = sha256_file(rendered)
        assert actual_sha == expected_sha, (
            f"Committed og-image.png ({expected_sha[:12]}) does not match render of og-card.html ({actual_sha[:12]})"
        )
        return actual_sha
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


class CDPClient:
    """Minimal RFC 6455 WebSocket client for local Chrome DevTools Protocol."""

    def __init__(self, ws_url: str):
        assert ws_url.startswith("ws://")
        rest = ws_url[len("ws://"):]
        host_port, path = rest.split("/", 1)
        host, port_s = host_port.split(":")
        self.sock = socket.create_connection((host, int(port_s)), timeout=15)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake closed")
            buf += chunk
        header, self.extra = buf.split(b"\r\n\r\n", 1)
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        if expected.encode() not in header:
            raise RuntimeError(f"Invalid WebSocket accept header: {header!r}")
        self.next_id = 1
        self.events = []

    def _read_exact(self, n: int) -> bytes:
        out = bytearray()
        if self.extra:
            take = min(n, len(self.extra))
            out.extend(self.extra[:take])
            self.extra = self.extra[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise RuntimeError("WebSocket closed mid-frame")
            out.extend(chunk)
        return bytes(out)

    def _send_text(self, text: str):
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            payload = self._read_exact(length)
            if opcode == 0x8:
                raise RuntimeError("WebSocket closed by Chrome")
            if opcode == 0x9:
                continue
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8")

    def call(self, method: str, params=None):
        req_id = self.next_id
        self.next_id += 1
        self._send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    def eval_js(self, expr: str):
        res = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def wait_ready(self, timeout: float = 10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.eval_js("document.readyState") == "complete":
                return
            time.sleep(0.1)
        raise AssertionError("Page did not reach readyState=complete")

    def click_selector(self, selector: str, scroll: bool = True):
        """Dispatch real hit-tested mouse press/release on selector's center."""
        scroll_js = "el.scrollIntoView({block: 'center', behavior: 'instant'});" if scroll else ""
        box = self.eval_js(f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return null;
            {scroll_js}
            const r = el.getBoundingClientRect();
            return {{ x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height }};
        }})()""")
        assert box and box["w"] > 0 and box["h"] > 0, f"Element not clickable: {selector} ({box})"
        x, y = box["x"], box["y"]
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        self.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        self.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})

    def press_key(self, key: str, code: str, key_code: int):
        self.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code, "windowsVirtualKeyCode": key_code})
        self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": key_code})

    def screenshot(self, path: Path):
        data = self.call("Page.captureScreenshot", {"format": "png"})["data"]
        path.write_bytes(base64.b64decode(data))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def verify_repo_links(site_html: str, repo_root: Path):
    """Verify every GitHub blob/raw link to katspaugh/meridian/main/* resolves to a real repo file."""
    repo_urls = re.findall(
        r'https://(?:github\.com/katspaugh/meridian/blob/main|raw\.githubusercontent\.com/katspaugh/meridian/main)/([^"\'\s<>#]+)',
        site_html,
    )
    checked = sorted(set(repo_urls))
    missing = [p for p in checked if not (repo_root / p).is_file()]
    assert not missing, f"Repo links in site/index.html missing from repo: {missing}"
    return checked


def extract_readme_support_urls(readme_text: str):
    sponsor = re.search(r"https://github\.com/sponsors/[^\s)]+", readme_text)
    paypal = re.search(r"https://www\.paypal\.com/donate/\?[^\s)]+", readme_text)
    assert sponsor and paypal, "Could not locate GitHub Sponsors or PayPal URL in README.md"
    return sponsor.group(0), paypal.group(0)


def load_reference_docs(repo_root: Path):
    """Load canonical APFS/eligibility/origin/scoped-rules facts directly from committed HEAD via git show."""
    ref_rev = subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"], text=True).strip()
    ws_doc = subprocess.check_output(
        ["git", "-C", str(repo_root), "show", "HEAD:docs/workstreams.md"],
        text=True,
    )
    bots_doc = subprocess.check_output(
        ["git", "-C", str(repo_root), "show", "HEAD:docs/bots.md"],
        text=True,
    )
    m_folders = re.search(
        r"Every `([^`]+)`, `([^`]+)`, `([^`]+)`, `([^`]+)` and `([^`]+)` folder becomes an APFS copy-on-write clone",
        ws_doc,
    )
    assert m_folders, f"Could not extract APFS folder list from {ref_rev}:docs/workstreams.md"
    apfs_folders = list(m_folders.groups())
    for required_doc_fact in (
        "containing folder exists in the new worktree and nothing is there yet",
        "Meridian keeps it as it is",
        "Links that lead into the checkout",
        "are changed to point at the same path in the worktree",
        "Every `.env` and `.env.*` file, also inside a cloned folder, is a symlink to the original checkout",
        "Without cloning, `node_modules` is linked.",
        "checkout is on another volume or not on APFS",
        "when its `node_modules` is itself a symlink",
        "when a clone would still lead into the checkout",
        "The other folders are left out then",
        "Meridian leaves out anything it cannot hide from Git",
        "Without an `origin` remote, it starts at the checkout’s current commit.",
        "If origin can’t be reached, the worktree starts from the last fetched default branch",
    ):
        assert required_doc_fact in ws_doc, f"Expected fact missing in {ref_rev}:docs/workstreams.md: {required_doc_fact}"
    for required_bots_fact in (
        "A standing rule applies **Always** unless you give it a scope.",
        "Agents read a rule that always applies when a session starts and with each prompt.",
        "For certain files or commands",
        "The agent reads the rule right after that tool call",
        "At handoff",
        "Meridian sends the handoff back once with the rule, and the review starts from the agent's next handoff.",
        "Codex has no hooks for this, so Codex sessions start with every rule, and each scoped one says when it applies. Reviewers also read every rule that way.",
    ):
        assert required_bots_fact in bots_doc, f"Expected fact missing in {ref_rev}:docs/bots.md: {required_bots_fact}"
    return ref_rev, apfs_folders, {
        "always_prompt": "when a session starts and with each prompt" in bots_doc,
        "after_tool_call": "right after that tool call" in bots_doc,
        "handoff_before_review": "sends the handoff back once with the rule, and the review starts from the agent's next handoff" in bots_doc,
        "codex_and_reviewers_upfront": "Codex sessions start with every rule" in bots_doc and "Reviewers also read every rule that way" in bots_doc,
    }


def verify_initial_static_wf_detail(site_html: str):
    """Verify initial static #wf-detail HTML and selected node directly in site/index.html before JS runs."""
    selected = re.findall(
        r'class="[^"]*\bwf-node\b[^"]*\bis-selected\b[^"]*"[^>]*data-wf-node="([^"]+)"',
        site_html,
    )
    assert selected == ["review"], f"Static HTML selected wf-node mismatch: {selected}"

    def extract_id(elem_id: str) -> str:
        m = re.search(rf'id="{re.escape(elem_id)}"[^>]*>(.*?)</[^>]+>', site_html, re.S)
        assert m, f"Missing static HTML element #{elem_id}"
        return re.sub(r"\s+", " ", m.group(1)).strip()

    assert extract_id("wf-detail-kicker") == "REVIEW NODE"
    assert extract_id("wf-detail-title") == "Dual Independent Review"
    assert extract_id("wf-detail-desc") == (
        "Runs on completed implementation handoffs (after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff). "
        "Fable (Claude) and Codex each receive the captured diff (up to 2 MB), verification evidence, "
        "and up to four screenshots in fresh high-effort sessions."
    )
    assert extract_id("wf-detail-note") == (
        "Both reviewers receive shared Reviewer instructions plus your project’s approved standing rules."
    )
    m_pill = re.search(r'class="wf-example-pill"[^>]*>(.*?)</span>', site_html, re.S)
    assert m_pill and m_pill.group(1).strip() == "Example data", "Missing static HTML Example data pill"
    m_metrics = re.search(r'id="wf-detail-metrics"[^>]*>(.*?)</div>\s*<div class="wf-detail-note"', site_html, re.S)
    assert m_metrics, "Missing static HTML #wf-detail-metrics"
    pairs = re.findall(r'<div><span>(.*?)</span><strong>(.*?)</strong></div>', m_metrics.group(1))
    assert pairs == [
        ("Reviews (example 30d)", "18"),
        ("Passed first review", "14 of 18"),
        ("Changes requested", "4"),
        ("Reviewers only comment", "You merge"),
    ], f"Static HTML #wf-detail-metrics mismatch: {pairs}"


def check_external_links(site_html: str):
    """Run live HTTP HEAD checks on all external href links and the install.sh script URL in site/index.html."""
    urls = set(re.findall(r'href="(https://[^"]+)"', site_html))
    install_urls = re.findall(r'https://raw\.githubusercontent\.com/[^\s<"\'|]+', site_html)
    urls.update(install_urls)
    results = []
    for u in sorted(urls):
        proc = subprocess.run(
            ["curl", "-sSLI", "--max-time", "15", "-o", "/dev/null", "-w", "%{http_code} %{url_effective}", u],
            capture_output=True,
            text=True,
            check=True,
        )
        parts = proc.stdout.strip().split(" ", 1)
        code = int(parts[0])
        effective = parts[1] if len(parts) > 1 else u
        assert 200 <= code < 400, f"External link failed ({code}): {u} -> {effective}"
        results.append((code, effective, u))
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path, default=None)
    parser.add_argument("--check-external", action="store_true", help="Run live HTTP HEAD checks on external hrefs")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow running against an uncommitted working tree")
    args = parser.parse_args()
    skipped_checks = []

    repo_root = Path(__file__).resolve().parents[2]
    site_dir = repo_root / "site"
    index_path = site_dir / "index.html"
    if not index_path.is_file():
        sys.exit(f"Missing {index_path}")

    # Static asset, icon SHA-256, OG render provenance & README parity checks
    icon_dims = png_dimensions(site_dir / "assets" / "icon.png")
    og_dims = png_dimensions(site_dir / "assets" / "og-image.png")
    assert icon_dims == (128, 128), f"Unexpected icon.png dimensions: {icon_dims}"
    assert og_dims == (1200, 630), f"Unexpected og-image.png dimensions: {og_dims}"
    icon_sha = sha256_file(site_dir / "assets" / "icon.png")
    docs_icon_sha = sha256_file(repo_root / "docs" / "images" / "icon.png")
    assert icon_sha == docs_icon_sha, \
        f"site/assets/icon.png ({icon_sha}) does not match docs/images/icon.png ({docs_icon_sha})"
    og_sha = verify_og_provenance(repo_root, site_dir / "assets" / "og-image.png")

    site_html = index_path.read_text(encoding="utf-8")
    verify_initial_static_wf_detail(site_html)
    repo_links = verify_repo_links(site_html, repo_root)
    readme_sponsor, readme_paypal = extract_readme_support_urls((repo_root / "README.md").read_text(encoding="utf-8"))
    doc_ref_rev, doc_apfs_folders, doc_bots_semantics = load_reference_docs(repo_root)
    assert all(doc_bots_semantics.values()), f"Reference bots doc missing semantics: {doc_bots_semantics}"
    git_head = subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()
    git_porcelain = subprocess.check_output(["git", "-C", str(repo_root), "status", "--porcelain"], text=True).strip()
    git_clean = git_porcelain == ""
    if not args.allow_dirty:
        assert git_clean, f"Working tree is dirty (pass --allow-dirty for local dev):\n{git_porcelain}"

    httpd, http_port = start_server(site_dir)
    cdp_port = free_port()
    user_data = tempfile.mkdtemp(prefix="meridian-site-probe-")
    chrome = subprocess.Popen(
        [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={user_data}",
            "--window-size=1440,900",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    client = None
    try:
        ws_url = None
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=1) as resp:
                    targets = json.loads(resp.read().decode())
                for target in targets:
                    if target.get("type") == "page" and "webSocketDebuggerUrl" in target:
                        ws_url = target["webSocketDebuggerUrl"]
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            sys.exit("Chrome DevTools endpoint did not come up")

        client = CDPClient(ws_url)
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Network.enable")
        client.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 2, "mobile": False
        })

        origin = f"http://127.0.0.1:{http_port}"
        client.call("Browser.grantPermissions", {
            "origin": origin,
            "permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"],
        })
        url = f"{origin}{SUBPATH}/index.html"

        # 1. Verify reduced-motion AT LOAD (before normal navigation)
        client.call("Emulation.setEmulatedMedia", {
            "features": [{"name": "prefers-reduced-motion", "value": "reduce"}]
        })
        client.call("Page.navigate", {"url": url})
        client.wait_ready()
        time.sleep(0.25)

        rm_load = client.eval_js("""(() => {
            const opacities = Array.from(document.querySelectorAll('.t-line')).map(el => getComputedStyle(el).opacity);
            const scrollBehavior = getComputedStyle(document.documentElement).scrollBehavior;
            const visibleDots = Array.from(document.querySelectorAll('.wf-pulse, .conduit-dot'))
              .filter(el => getComputedStyle(el).display !== 'none').length;
            const svgs = Array.from(document.querySelectorAll('#workflow-stage svg, #workstreams svg, #reviewers svg, #substreams svg, #factory svg, #loop svg'));
            const pausedCount = svgs.filter(svg => typeof svg.animationsPaused === 'function' && svg.animationsPaused()).length;
            return { opacities, scrollBehavior, visibleDots, totalSvgs: svgs.length, pausedCount };
        })()""")
        assert rm_load["opacities"] == ["1", "1", "1", "1", "1"], f"Reduced-motion-at-load hid terminal lines: {rm_load}"
        assert rm_load["scrollBehavior"] == "auto", f"Smooth scroll not disabled under reduced motion: {rm_load}"
        assert rm_load["visibleDots"] == 0, f"SVG pulse dots still visible under reduced motion: {rm_load}"
        assert rm_load["totalSvgs"] > 0 and rm_load["pausedCount"] == rm_load["totalSvgs"], f"SVG SMIL not paused at load under reduced motion: {rm_load}"

        # 2. Switch to normal motion and reload cleanly
        client.call("Emulation.setEmulatedMedia", {
            "features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]
        })
        client.call("Page.reload", {"ignoreCache": True})
        client.wait_ready()
        time.sleep(0.3)

        # Verify zero stray (0,0) corner dots AND real frame-to-frame movement across ALL 6 animated sections
        corner_dots = []
        total_dots_checked = 0
        svg_motion_counts = {}
        for sec_sel in ("#workflow-stage", "#workstreams", "#reviewers", "#substreams", "#factory", "#loop"):
            client.eval_js(f"document.querySelector({json.dumps(sec_sel)}).scrollIntoView({{block: 'center', behavior: 'instant'}})")
            time.sleep(0.15)
            snap0 = client.eval_js(f"""(() => {{
                const bad = [];
                const positions = [];
                const dots = document.querySelectorAll({json.dumps(sec_sel + ' .wf-pulse, ' + sec_sel + ' .conduit-dot')});
                dots.forEach((dot, idx) => {{
                  const svg = dot.closest('svg');
                  const sr = svg.getBoundingClientRect();
                  const dr = dot.getBoundingClientRect();
                  if (dr.width > 0) {{
                    positions.push({{ idx, x: dr.left + dr.width / 2, y: dr.top + dr.height / 2 }});
                    if (Math.abs(dr.left - sr.left) < 10 && Math.abs(dr.top - sr.top) < 10) {{
                      bad.push({{ sec: {json.dumps(sec_sel)}, idx, dx: dr.left - sr.left, dy: dr.top - sr.top }});
                    }}
                  }}
                }});
                return {{ total: dots.length, positions, bad }};
            }})()""")
            time.sleep(0.25)
            snap1 = client.eval_js(f"""(() => {{
                const positions = [];
                const dots = document.querySelectorAll({json.dumps(sec_sel + ' .wf-pulse, ' + sec_sel + ' .conduit-dot')});
                dots.forEach((dot, idx) => {{
                  const dr = dot.getBoundingClientRect();
                  if (dr.width > 0) {{
                    positions.push({{ idx, x: dr.left + dr.width / 2, y: dr.top + dr.height / 2 }});
                  }}
                }});
                return positions;
            }})()""")
            pos0 = {p["idx"]: (p["x"], p["y"]) for p in snap0["positions"]}
            pos1 = {p["idx"]: (p["x"], p["y"]) for p in snap1}
            moved = 0
            for idx, (x0, y0) in pos0.items():
                if idx in pos1:
                    x1, y1 = pos1[idx]
                    if ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 > 1.0:
                        moved += 1
            visible = len(pos0)
            assert visible > 0 and moved == visible, (
                f"SVG dots did not animate in {sec_sel}: moved={moved}/{visible}"
            )
            svg_motion_counts[sec_sel] = f"{moved}/{visible}"
            total_dots_checked += visible
            corner_dots.extend(snap0["bad"])
        assert total_dots_checked > 0 and not corner_dots, f"Stray SVG dots sitting at (0,0) corner: {corner_dots}"
        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.15)

        # Verify images and subpath resolution
        img_check = client.eval_js("""
            Array.from(document.querySelectorAll('img')).map(img => ({
              src: img.getAttribute('src'),
              resolved: img.src,
              complete: img.complete,
              naturalWidth: img.naturalWidth
            }))
        """)
        broken_imgs = [i for i in img_check if not i["complete"] or i["naturalWidth"] == 0]
        assert not broken_imgs, f"Broken images: {broken_imgs}"
        assert all(i["resolved"].startswith(f"{origin}{SUBPATH}/") for i in img_check), f"Image not under subpath: {img_check}"

        # Verify canvas draws visible pixels and animates across frames
        canvas_frame1 = client.eval_js("""(() => {
            const c = document.getElementById('meridian-canvas');
            const ctx = c.getContext('2d');
            const d = ctx.getImageData(0, 0, c.width, c.height).data;
            let nonZero = 0, checksum = 0;
            for (let i = 3; i < d.length; i += 4) {
              if (d[i] > 0) { nonZero++; checksum = (checksum + d[i] * ((i >> 2) % 17 + 1)) % 1000000007; }
            }
            return { w: c.width, h: c.height, nonZero, checksum };
        })()""")
        time.sleep(0.35)
        canvas_frame2 = client.eval_js("""(() => {
            const c = document.getElementById('meridian-canvas');
            const ctx = c.getContext('2d');
            const d = ctx.getImageData(0, 0, c.width, c.height).data;
            let checksum = 0;
            for (let i = 3; i < d.length; i += 4) {
              if (d[i] > 0) checksum = (checksum + d[i] * ((i >> 2) % 17 + 1)) % 1000000007;
            }
            return checksum;
        })()""")
        assert canvas_frame1["nonZero"] > 200, f"Canvas rendered too few pixels: {canvas_frame1}"
        assert canvas_frame1["checksum"] != canvas_frame2, "Canvas did not animate between frames"

        # Verify desktop layout, exact README donation URLs, author credit, per-section APFS fallback copy, example-data label, CTA cmd non-truncation
        desktop_layout = client.eval_js("""(() => {
            const pill = document.querySelector('.conduit-pill').getBoundingClientRect();
            const left = document.querySelector('.m-window-main').getBoundingClientRect();
            const right = document.querySelector('.m-daemon-card').getBoundingClientRect();
            const ctaCode = document.getElementById('cta-install-cmd');
            const sponsorHrefs = Array.from(document.querySelectorAll('a[href*="github.com/sponsors"]')).map(a => a.href);
            const paypalHrefs = Array.from(document.querySelectorAll('a[href*="paypal.com/donate"]')).map(a => a.href);
            const wfTopbar = document.querySelector('.wf-topbar').textContent;
            const wfCaption = document.querySelector('#workflow-stage .stage-caption').textContent;
            const wfPill = document.querySelector('#wf-detail .wf-example-pill');
            const wfPillRect = wfPill ? wfPill.getBoundingClientRect() : null;
            const apfsTexts = {
              workstreamsCaption: document.querySelector('#workstreams .stage-caption').textContent.trim(),
              loopWorktrees: Array.from(document.querySelectorAll('#loop-panel-worktrees p, #loop-panel-worktrees li')).map(el => el.textContent.trim()).join('\\n'),
              bentoApfs: document.querySelector('#features .bento-card:nth-of-type(2) p').textContent.trim(),
            };
            const meta = (sel) => document.querySelector(sel)?.getAttribute('content') || null;
            return {
              scrollWidth: document.documentElement.scrollWidth,
              clientWidth: document.documentElement.clientWidth,
              title: document.title,
              metadata: {
                description: meta('meta[name="description"]'),
                ogTitle: meta('meta[property="og:title"]'),
                ogDescription: meta('meta[property="og:description"]'),
                ogImage: meta('meta[property="og:image"]'),
                twitterCard: meta('meta[name="twitter:card"]'),
                twitterTitle: meta('meta[name="twitter:title"]'),
                twitterDescription: meta('meta[name="twitter:description"]'),
                twitterImage: meta('meta[name="twitter:image"]'),
              },
              factoryRulesText: document.querySelector('.factory-outcomes .f-card:last-of-type .f-card-body').textContent.trim(),
              reviewTexts: {
                reviewersSub: document.querySelector('#reviewers .section-sub').textContent.trim(),
                loopReviewCopy: document.querySelector('#loop-panel-review p').textContent.trim(),
              },
              reviewHeadingsAndLeads: {
                heroSub: document.querySelector('.hero-sub').textContent.trim().replace(/\\s+/g, ' '),
                reviewersHeading: document.querySelector('#reviewers .section-title').textContent.trim(),
                factorySub: document.querySelector('#factory .section-sub').textContent.trim().replace(/\\s+/g, ' '),
                loopReviewHeading: document.querySelector('#loop-panel-review h3').textContent.trim(),
              },
              initialWfDetail: {
                selectedKey: document.querySelector('.wf-node.is-selected')?.dataset.wfNode || null,
                selectedCount: document.querySelectorAll('.wf-node.is-selected').length,
                kicker: document.getElementById('wf-detail-kicker').textContent.trim(),
                title: document.getElementById('wf-detail-title').textContent.trim(),
                desc: document.getElementById('wf-detail-desc').textContent.trim(),
                note: document.getElementById('wf-detail-note').textContent.trim(),
                metrics: Array.from(document.querySelectorAll('#wf-detail-metrics > div')).map(row => ([
                  row.querySelector('span')?.textContent.trim(),
                  row.querySelector('strong')?.textContent.trim()
                ])),
              },
              h1: document.querySelector('h1').textContent.trim().replace(/\\s+/g, ' '),
              heroSub: document.querySelector('.hero-sub').textContent.trim().replace(/\\s+/g, ' '),
              stageTabCount: document.querySelectorAll('.stage-tab').length,
              sectionIds: ['workflow-stage', 'workstreams', 'reviewers', 'substreams'].map(id => Boolean(document.getElementById(id))),
              hasTopId: document.getElementById('top') !== null,
              wfExampleLabeled: /example/i.test(wfTopbar) && /example data/i.test(wfCaption) && Boolean(wfPill && /example data/i.test(wfPill.textContent) && wfPillRect.width > 0 && wfPillRect.height > 0),
              apfsTexts,
              authorLink: document.querySelector('a[href="https://ivan.berlin"]')?.textContent.trim() || null,
              sponsorHrefs,
              paypalHrefs,
              ctaBtnCount: document.querySelectorAll('.cta-box .btn').length,
              supportBtnCount: document.querySelectorAll('.support-strip .btn').length,
              ctaCmdTruncated: ctaCode.scrollWidth > ctaCode.clientWidth + 1,
              pillOverlapsLeft: pill.left < left.right,
              pillOverlapsRight: pill.right > right.left
            };
        })()""")

        folders_comma_pat = ", ".join(re.escape(f) for f in doc_apfs_folders)
        folders_and_pat = ", ".join(re.escape(f) for f in doc_apfs_folders[:-1]) + ", and " + re.escape(doc_apfs_folders[-1])

        def assert_complete_apfs_copy(label: str, text: str):
            norm = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines() if line.strip())
            required_clauses = (
                (
                    "APFS condition anchored at sentence boundary bound to docs-extracted ignored folders, copy-on-write clone, link rewriting, eligibility guards, and independent .env shared symlinks",
                    rf"(?:^|[\n.;]\s*)(?:In Git repos on APFS|On APFS),\s+(?:Git-)?ignored\s+(?:dependency and build folders(?:\s*\({folders_comma_pat}\))?|{folders_and_pat})\s+are copy-on-write cloned \(rewriting internal links into the worktree where possible\)\s+when the containing folder exists in the worktree and nothing is there yet \(preserving populated destinations and skipping anything Git would show\),\s+while \.env and \.env\.\* files stay shared symlinks",
                ),
                (
                    "no-cloning lead-in anchored at clause boundary bound to exact triggers and node_modules symlink + omitted-folders outcome",
                    r"(?:^|[\n.;]\s*)(?:Without cloning|when cloning isn[’']t possible)\s+\(non-APFS, another volume, symlinked node_modules, or when a clone would still lead into the checkout\),\s+node_modules falls back to a shared symlink and other build folders are omitted",
                ),
            )
            missing = [name for name, pat in required_clauses if not re.search(pat, norm)]
            assert not missing, f"Incomplete APFS condition/outcome copy in {label}: missing {missing}\n  text={norm}"

        def assert_apfs_rejects_inversions(label: str, text: str) -> int:
            norm = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines() if line.strip())
            mutations = (
                ("inverted_not_on_apfs", re.sub(r"(?:In Git repos on APFS|On APFS),", "Not on APFS,", norm, count=1)),
                ("inverted_non_apfs", re.sub(r"(?:In Git repos on APFS|On APFS),", "On non-APFS,", norm, count=1)),
                ("missing_ignored_subject", re.sub(r"(?:Git-)?ignored\s+", "", norm, count=1)),
                ("missing_link_rewrite", norm.replace(" (rewriting internal links into the worktree where possible)", "")),
                ("missing_eligibility_guard", norm.replace(" when the containing folder exists in the worktree and nothing is there yet (preserving populated destinations and skipping anything Git would show)", "")),
                ("env_copied", norm.replace(".env and .env.* files stay shared symlinks", ".env and .env.* files are copied")),
                ("inverted_no_cloning_leadin", re.sub(r"(?:Without cloning|when cloning isn[’']t possible)", "With cloning", norm, count=1)),
                ("dropped_still_qualifier", norm.replace("when a clone would still lead into the checkout", "when a clone has links into the checkout")),
            )
            rejected = 0
            for mut_name, mutated in mutations:
                assert mutated != norm, f"Negative APFS mutation {mut_name} did not alter text in {label}"
                try:
                    assert_complete_apfs_copy(f"{label}:{mut_name}", mutated)
                except AssertionError:
                    rejected += 1
                else:
                    raise AssertionError(f"APFS assertion failed to reject {mut_name} on {label}")
            return rejected

        def assert_origin_fallback_copy(label: str, text: str):
            norm = re.sub(r"\s+", " ", text).strip()
            assert re.search(r"starting at the checkout[’']s current commit without an origin remote", norm), \
                f"Missing no-origin fallback in {label}: {norm}"
            assert re.search(r"last fetched default branch if origin can[’']t be reached", norm), \
                f"Missing unreachable-origin fallback in {label}: {norm}"

        def assert_scoped_rules_semantics(label: str, text: str):
            norm = re.sub(r"\s+", " ", text).strip()
            required_semantics = (
                (
                    "Always-on rules attributed to all agents (not hooks-only) at session start + each prompt",
                    r"(?<!with hooks )(?:Agents read Always-on standing rules|Always \(agents read them) at session start and with each prompt",
                ),
                (
                    "both deferred mechanisms (files/commands and handoff -> next handoff) bound to agents with hooks",
                    r"(?i)agents with hooks[^.;]*files?/commands? rules?[^.;]*after (?:a matching |the )tool call[^.;]*and (?:get )?handoff rules returned once so review starts from the next handoff",
                ),
                ("Codex and both reviewers read every rule upfront with scope noted", r"Codex and both reviewers read every rule upfront with its scope noted"),
            )
            missing = [name for name, pat in required_semantics if not re.search(pat, norm)]
            assert not missing, f"Inaccurate scoped standing-rules semantics in {label}: missing {missing}\n  text={norm}"

        def assert_scoped_rules_rejects_misattribution(label: str, text: str) -> int:
            norm = re.sub(r"\s+", " ", text).strip()
            mutations = (
                ("misattributed_handoff", re.sub(r",?\s+and (?:get )?handoff rules", "; all agents get handoff rules", norm, count=1)),
                ("hooks_only_always_on", re.sub(r"(?:Agents read Always-on|Always \(agents read them)", "Agents with hooks read Always-on", norm, count=1)),
            )
            rejected = 0
            for mut_name, mutated in mutations:
                assert mutated != norm, f"Negative scoped-rules mutation {mut_name} did not alter {label}"
                try:
                    assert_scoped_rules_semantics(f"{label}:{mut_name}", mutated)
                except AssertionError:
                    rejected += 1
                else:
                    raise AssertionError(f"Scoped-rules assertion failed to reject {mut_name} on {label}")
            return rejected

        EVERY_HANDOFF_RE = re.compile(r"\bevery\s+(?:[a-z0-9-]+\s+){0,4}(?:handoff|diff)\b", re.I)

        def assert_qualified_review_handoff(label: str, text: str) -> int:
            norm = re.sub(r"\s+", " ", text).strip()
            assert re.search(r"after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff", norm), \
                f"Review description missing explicit next-handoff sequence in {label}: {norm}"
            hits = len(EVERY_HANDOFF_RE.findall(norm))
            assert hits == 0, f"Unqualified 'every ... handoff/diff' claim remained in {label}: {norm}"
            return hits

        def assert_no_every_handoff(label: str, text: str) -> int:
            norm = re.sub(r"\s+", " ", text).strip()
            hits = len(EVERY_HANDOFF_RE.findall(norm))
            assert hits == 0, f"Unqualified 'every ... handoff/diff' claim remained in {label}: {norm}"
            return hits

        def assert_review_checks_reject_regressions() -> int:
            samples = (
                "Two independent reviewers on every completed handoff",
                "Runs on every completed implementation handoff.",
                "Fable and Codex inspect every completed diff",
                "Captures every finished implementation handoff",
            )
            rejected = 0
            for sample in samples:
                try:
                    assert_no_every_handoff("regression_sample", sample)
                except AssertionError:
                    rejected += 1
                else:
                    raise AssertionError(f"Review check failed to reject regression sample: {sample}")
            return rejected

        assert desktop_layout["scrollWidth"] <= desktop_layout["clientWidth"], f"Desktop overflow: {desktop_layout}"
        assert desktop_layout["stageTabCount"] == 0, f"Hero stage tabs should be removed: {desktop_layout}"
        assert all(desktop_layout["sectionIds"]), f"Missing unfolded showcase sections: {desktop_layout}"
        assert not desktop_layout["hasTopId"], "Sticky header should not carry id='top' (breaks #top scroll)"
        assert desktop_layout["h1"] == "Your personal agentic software factory.", f"Unexpected hero slogan: {desktop_layout['h1']}"
        assert "Run dozens of autonomous coding agents without the mental fatigue." in desktop_layout["heroSub"], \
            f"Missing hero subtitle lead: {desktop_layout['heroSub']}"
        expected_title = "Meridian — Your Personal Agentic Software Factory for macOS"
        expected_og_image = "https://katspaugh.github.io/meridian/assets/og-image.png"
        meta = desktop_layout["metadata"]
        assert desktop_layout["title"] == expected_title, f"Unexpected document.title: {desktop_layout['title']}"
        assert meta["ogTitle"] == expected_title and meta["twitterTitle"] == expected_title, f"OG/Twitter title mismatch: {meta}"
        assert "Your personal agentic software factory." in (meta["description"] or "") and "Run dozens of autonomous coding agents without the mental fatigue." in (meta["description"] or ""), \
            f"Meta description mismatch: {meta['description']}"
        assert "Run dozens of autonomous coding agents without the mental fatigue." in (meta["ogDescription"] or ""), \
            f"OG description mismatch: {meta['ogDescription']}"
        assert meta["twitterCard"] == "summary_large_image" and meta["twitterDescription"] == "Your personal agentic software factory. Run dozens of autonomous coding agents without the mental fatigue.", \
            f"Twitter metadata mismatch: {meta}"
        assert meta["ogImage"] == expected_og_image and meta["twitterImage"] == expected_og_image, \
            f"OG/Twitter image URL mismatch: {meta}"
        verified_rules_surfaces = []
        rules_negative_rejected = 0
        assert_scoped_rules_semantics("factoryRulesCard", desktop_layout["factoryRulesText"])
        rules_negative_rejected += assert_scoped_rules_rejects_misattribution("factoryRulesCard", desktop_layout["factoryRulesText"])
        verified_rules_surfaces.append("factoryRulesCard")
        verified_review_surfaces = []
        every_handoff_hits = 0
        for r_label, r_txt in desktop_layout["reviewTexts"].items():
            every_handoff_hits += assert_qualified_review_handoff(r_label, r_txt)
            verified_review_surfaces.append(r_label)
        verified_review_headings = []
        for h_label, h_txt in desktop_layout["reviewHeadingsAndLeads"].items():
            every_handoff_hits += assert_no_every_handoff(h_label, h_txt)
            verified_review_headings.append(h_label)
        review_regressions_rejected = assert_review_checks_reject_regressions()
        assert desktop_layout["initialWfDetail"] == {
            "selectedKey": "review",
            "selectedCount": 1,
            "kicker": "REVIEW NODE",
            "title": "Dual Independent Review",
            "desc": "Runs on completed implementation handoffs (after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff). Fable (Claude) and Codex each receive the captured diff (up to 2 MB), verification evidence, and up to four screenshots in fresh high-effort sessions.",
            "note": "Both reviewers receive shared Reviewer instructions plus your project’s approved standing rules.",
            "metrics": [
                ["Reviews (example 30d)", "18"],
                ["Passed first review", "14 of 18"],
                ["Changes requested", "4"],
                ["Reviewers only comment", "You merge"],
            ],
        }, f"Initial live #wf-detail state diverged from WF_NODES.review: {desktop_layout['initialWfDetail']}"
        assert desktop_layout["ctaBtnCount"] == 2 and desktop_layout["supportBtnCount"] == 2, \
            f"Expected 2 install CTA buttons and 2 separate support-strip buttons: {desktop_layout}"
        assert desktop_layout["wfExampleLabeled"], f"Workflow illustrative metrics not labeled as example data: {desktop_layout}"
        verified_apfs_sections = []
        verified_origin_sections = []
        apfs_negative_rejected = 0
        for label, txt in desktop_layout["apfsTexts"].items():
            assert_complete_apfs_copy(label, txt)
            apfs_negative_rejected += assert_apfs_rejects_inversions(label, txt)
            verified_apfs_sections.append(label)
        assert_origin_fallback_copy("loopWorktrees", desktop_layout["apfsTexts"]["loopWorktrees"])
        verified_origin_sections.append("loopWorktrees")
        assert desktop_layout["authorLink"] == "katspaugh", f"Missing katspaugh credit link: {desktop_layout}"
        assert len(desktop_layout["sponsorHrefs"]) == 2 and all(h == readme_sponsor for h in desktop_layout["sponsorHrefs"]), \
            f"Sponsor hrefs {desktop_layout['sponsorHrefs']} != README {readme_sponsor}"
        assert len(desktop_layout["paypalHrefs"]) == 2 and all(h == readme_paypal for h in desktop_layout["paypalHrefs"]), \
            f"PayPal hrefs {desktop_layout['paypalHrefs']} != README {readme_paypal}"
        assert not desktop_layout["ctaCmdTruncated"], "Footer install command is truncated at 1440px"
        assert not desktop_layout["pillOverlapsLeft"] and not desktop_layout["pillOverlapsRight"], f"host pill overlaps cards: {desktop_layout}"

        if args.screenshots:
            args.screenshots.mkdir(parents=True, exist_ok=True)
            client.screenshot(args.screenshots / "01-desktop-hero.png")

        # Verify non-vacuous sticky anchor jump
        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.15)
        assert client.eval_js("window.scrollY") == 0
        client.click_selector(".announce-pill")
        prev_y = -1
        for _ in range(30):
            time.sleep(0.08)
            cur_y = client.eval_js("window.scrollY")
            if cur_y > 0 and cur_y == prev_y:
                break
            prev_y = cur_y
        after_y = client.eval_js("window.scrollY")
        anchor_top = client.eval_js("document.getElementById('workflow-stage').getBoundingClientRect().top")
        assert after_y > 200 and 62 <= anchor_top <= 130, f"Anchor jump failed (after={after_y}, top={anchor_top})"

        # Verify Standing rules inner "2 proposed" badge styling BEFORE selecting rules (unselected state)
        unselected_rules_badge = client.eval_js("""(() => {
            const node = document.querySelector('[data-wf-node="rules"]');
            const badge = node.querySelector(':scope > rect:nth-of-type(2)');
            return {
              isSelected: node.classList.contains('is-selected'),
              fill: getComputedStyle(badge).fill,
              stroke: getComputedStyle(badge).stroke,
              filter: getComputedStyle(badge).filter
            };
        })()""")
        assert not unselected_rules_badge["isSelected"] and unselected_rules_badge == {
            "isSelected": False,
            "fill": "rgb(147, 51, 234)",
            "stroke": "none",
            "filter": "none",
        }, f"Unselected Standing rules badge style mismatch: {unselected_rules_badge}"

        # Verify REAL MOUSE CLICKS on ALL 11/11 Workflow nodes, checking DOM count parity,
        # COMPLETE expected description, note, and ALL 4/4 exact metric rows, persistent Example data badge,
        # unique selection, settled (>160ms) pointer strokes, and intact purple badge inside Standing rules
        all_wf_nodes = (
            (
                "intake",
                "New Workstream",
                "Start an independent task in a Git repo or local folder. In Git repos, Meridian creates a fresh meridian/<id> branch from origin’s latest default branch (starting at the checkout’s current commit without an origin remote, or the last fetched default branch if origin can’t be reached). On APFS, ignored dependency and build folders are copy-on-write cloned (rewriting internal links into the worktree where possible) when the containing folder exists in the worktree and nothing is there yet (preserving populated destinations and skipping anything Git would show), while .env and .env.* files stay shared symlinks. Without cloning (non-APFS, another volume, symlinked node_modules, or when a clone would still lead into the checkout), node_modules falls back to a shared symlink and other build folders are omitted. Non-Git folders are edited in place.",
                [
                    ["Workstreams (example 30d)", "11"],
                    ["Default branch fetch", "Automatic"],
                    ["Deps & build (APFS)", "Cloned / fallback"],
                    ["Agents supported", "4 CLIs + shell"],
                ],
                "Press + beside the terminal tabs when you want a second agent or plain shell sharing the exact same worktree.",
            ),
            (
                "scout",
                "Scout",
                "Polls linked GitHub PRs, notifications, and Linear issues. Routes actionable comments, replies, and merge conflicts directly to the matching workstream once its agent is idle.",
                [
                    ["Streams opened (example)", "3"],
                    ["Comments routed (example)", "4"],
                    ["Linear question poll", "~45 sec"],
                    ["Conflict handoffs", "Automatic"],
                ],
                "Can reopen a completed stream and restart an offline agent when new actionable feedback arrives.",
            ),
            (
                "buddy",
                "Review buddy",
                "Watches direct GitHub review requests addressed to you and opens an isolated Claude workstream at the PR head to draft inline review comments.",
                [
                    ["Direct requests (example 30d)", "3"],
                    ["Review mode", "Comment only"],
                    ["Project hooks from PR", "Skipped"],
                    ["Team requests", "Skipped"],
                ],
                "Review buddy never approves, requests changes, merges, or pushes — it prepares inline review feedback for you.",
            ),
            (
                "implement",
                "Implement",
                "Coding agents run inside embedded Ghostty terminals held by a Rust session host, with shared Beads subtasks. Large tasks can fan out into up to four parallel sub-workstreams.",
                [
                    ["Handoffs (example 30d)", "18"],
                    ["Claude / Codex (example)", "11 · 7"],
                    ["Quit resilience", "Session host"],
                    ["Task persistence", "Beads"],
                ],
                "Agents read Always-on standing rules at session start and with each prompt; agents with hooks receive file/command rules right after a matching tool call and get handoff rules returned once so review starts from the next handoff (Codex and both reviewers read every rule upfront with its scope noted).",
            ),
            (
                "review",
                "Dual Independent Review",
                "Runs on completed implementation handoffs (after any handoff-scoped standing rule returns the first handoff once so review starts from the next handoff). Fable (Claude) and Codex each receive the captured diff (up to 2 MB), verification evidence, and up to four screenshots in fresh high-effort sessions.",
                [
                    ["Reviews (example 30d)", "18"],
                    ["Passed first review", "14 of 18"],
                    ["Changes requested", "4"],
                    ["Reviewers only comment", "You merge"],
                ],
                "Both reviewers receive shared Reviewer instructions plus your project’s approved standing rules.",
            ),
            (
                "merged",
                "Merged Pull Requests",
                "Counts pull requests you authored and merged. Lead only surfaces a merge-ready card when CI is green, GitHub reports no conflicts, and nothing is left unpushed.",
                [
                    ["Merged (example 30d)", "14 PRs"],
                    ["Final merge authority", "Owner only"],
                    ["Clean merge signals", "Fed to Retro"],
                    ["Repo footprint", "Zero files"],
                ],
                "Clean merges that passed by round 2 also feed Retro so practices that worked well can become standing rules.",
            ),
            (
                "ask",
                "Ask a Question",
                "Start a read-only question about any repository or folder without creating a worktree branch or modifying files. Ideal for tracing bugs or planning changes before coding.",
                [
                    ["Questions (example 30d)", "5"],
                    ["Shortcut", "⌘⇧N"],
                    ["Default agent", "Claude / Codex"],
                    ["Branch created", "None"],
                ],
                "Choose the default agent for questions right from Workflow → Ask a question.",
            ),
            (
                "researcher",
                "Read-Only Researcher",
                "Inspects your codebase with read-only tools and your project’s approved standing rules. Answers stay saved so you can revisit them or launch a build straight from the answer.",
                [
                    ["Answered (example)", "5"],
                    ["Promoted to build (example)", "3"],
                    ["Repository writes", "None"],
                    ["Standing rules loaded", "Yes"],
                ],
                "Customize Researcher instructions or restore the built-in default anytime.",
            ),
            (
                "answered",
                "Answered Question",
                "When an answer identifies the fix, click Build this to open a full implementation workstream seeded with the Researcher’s findings and linked context.",
                [
                    ["Promoted (example 30d)", "3"],
                    ["Handoff action", "Build this"],
                    ["New worktree created", "On click"],
                    ["Tracked in Workflow", "Blue dashed arc"],
                ],
                "Questions that only needed an explanation stay archived cleanly without cluttering your branches.",
            ),
            (
                "retro",
                "Self-Improving Retro Loop",
                "Reads recent review findings, reviewer disagreements, blockers, and clean merges. When the same pattern shows up in at least two workstreams, Retro proposes a standing rule or instruction diff.",
                [
                    ["Schedule", "Weekly / Daily"],
                    ["Early trigger", "Repeat rework"],
                    ["Evidence threshold", "≥ 2 streams"],
                    ["Autonomous edits", "Never"],
                ],
                "Every proposal shows its rationale and linked reviews. Rejected proposals are never repeated.",
            ),
            (
                "rules",
                "Project Standing Rules",
                "Approved rules apply Always (agents read them at session start and with each prompt, alongside the Researcher) or only when scoped: agents with hooks read file/command rules right after a matching tool call and get handoff rules returned once so review starts from the next handoff; Codex and both reviewers read every rule upfront with its scope noted — turning repeated review catches into durable team habits.",
                [
                    ["Pending (example)", "2"],
                    ["Active rules (example)", "4"],
                    ["Stored in", "Meridian data"],
                    ["Written to Git repo", "Never"],
                ],
                "Review the full rule text or line diff, then click Save, Apply, or No. First-review pass rate tracks impact over time.",
            ),
        )
        dom_wf_count = client.eval_js("document.querySelectorAll('.wf-node').length")
        assert dom_wf_count == len(all_wf_nodes), f"DOM .wf-node count {dom_wf_count} != probe tuple {len(all_wf_nodes)}"

        pointer_implement = None
        pointer_rules = None
        for node_key, expected_title, expected_desc, expected_metrics, expected_note in all_wf_nodes:
            client.click_selector(f'[data-wf-node="{node_key}"]')
            time.sleep(0.28 if node_key in ("implement", "rules") else 0.08)
            sel_state = client.eval_js(f"""(() => {{
                const node = document.querySelector('[data-wf-node="{node_key}"]');
                const box = node.querySelector(':scope > rect:first-of-type');
                const badge = node.querySelector(':scope > rect:nth-of-type(2)');
                const pill = document.querySelector('#wf-detail .wf-example-pill');
                const pr = pill ? pill.getBoundingClientRect() : null;
                const metrics = Array.from(document.querySelectorAll('#wf-detail-metrics > div')).map(row => ([
                  row.querySelector('span')?.textContent.trim(),
                  row.querySelector('strong')?.textContent.trim()
                ]));
                return {{
                  title: document.getElementById('wf-detail-title').textContent.trim(),
                  desc: document.getElementById('wf-detail-desc').textContent.trim(),
                  note: document.getElementById('wf-detail-note').textContent.trim(),
                  metrics,
                  examplePillText: pill ? pill.textContent.trim() : null,
                  examplePillVisible: Boolean(pr && pr.width > 0 && pr.height > 0),
                  selectedCount: document.querySelectorAll('.wf-node.is-selected').length,
                  selectedKey: document.querySelector('.wf-node.is-selected')?.dataset.wfNode,
                  focusVisible: node.matches(':focus-visible'),
                  outlineStyle: getComputedStyle(node).outlineStyle,
                  boxStroke: getComputedStyle(box).stroke,
                  boxStrokeWidth: getComputedStyle(box).strokeWidth,
                  badgeStyle: badge ? {{
                    fill: getComputedStyle(badge).fill,
                    stroke: getComputedStyle(badge).stroke,
                    filter: getComputedStyle(badge).filter
                  }} : null
                }};
            }})()""")
            assert sel_state["title"] == expected_title and sel_state["desc"] == expected_desc and sel_state["note"] == expected_note, \
                f"Workflow inspector title/desc/note mismatch for {node_key}: {sel_state}"
            assert sel_state["metrics"] == expected_metrics, \
                f"Workflow inspector 4/4 metrics mismatch for {node_key}: actual={sel_state['metrics']} expected={expected_metrics}"
            assert sel_state["selectedCount"] == 1 and sel_state["selectedKey"] == node_key, \
                f"Workflow unique selection failed for {node_key}: {sel_state}"
            assert sel_state["examplePillText"] == "Example data" and sel_state["examplePillVisible"], \
                f"Persistent Example data badge missing after selecting {node_key}: {sel_state}"
            assert sel_state["outlineStyle"] == "none" and not sel_state["focusVisible"], \
                f"Pointer click unexpectedly showed keyboard focus ring on {node_key}: {sel_state}"
            if node_key == "implement":
                assert sel_state["boxStroke"] == "rgb(56, 189, 248)" and sel_state["boxStrokeWidth"] == "2px", \
                    f"Settled pointer-selected implement stroke mismatch: {sel_state}"
                assert_scoped_rules_semantics("workflowImplementNote", sel_state["note"])
                rules_negative_rejected += assert_scoped_rules_rejects_misattribution("workflowImplementNote", sel_state["note"])
                verified_rules_surfaces.append("workflowImplementNote")
                pointer_implement = (sel_state["boxStroke"], sel_state["boxStrokeWidth"])
            if node_key == "review":
                every_handoff_hits += assert_qualified_review_handoff("workflowReviewDesc", sel_state["desc"])
                verified_review_surfaces.append("workflowReviewDesc")
            if node_key == "rules":
                assert sel_state["boxStroke"] == "rgb(192, 132, 252)" and sel_state["boxStrokeWidth"] == "2px", \
                    f"Settled pointer-selected rules stroke mismatch: {sel_state}"
                assert sel_state["badgeStyle"] == {"fill": "rgb(147, 51, 234)", "stroke": "none", "filter": "none"}, \
                    f"Standing rules inner badge polluted by node styles on pointer click: {sel_state['badgeStyle']}"
                assert_scoped_rules_semantics("workflowRulesDesc", sel_state["desc"])
                rules_negative_rejected += assert_scoped_rules_rejects_misattribution("workflowRulesDesc", sel_state["desc"])
                verified_rules_surfaces.append("workflowRulesDesc")
                pointer_rules = (sel_state["boxStroke"], sel_state["boxStrokeWidth"])
            if node_key == "intake":
                assert_complete_apfs_copy("workflowIntakeNode", sel_state["desc"])
                apfs_negative_rejected += assert_apfs_rejects_inversions("workflowIntakeNode", sel_state["desc"])
                verified_apfs_sections.append("workflowIntakeNode")
                assert_origin_fallback_copy("workflowIntakeNode", sel_state["desc"])
                verified_origin_sections.append("workflowIntakeNode")
                assert "edited in place" in sel_state["desc"], f"Missing non-Git qualification in intake node: {sel_state['desc']}"

        # Verify settled (>160ms) keyboard Tab + Enter focus-visible treatment on BOTH:
        # 1) retro node with inner badge (rules), verifying outer cream ring and intact purple inner badge
        # 2) normal node (implement), left active for 02-desktop-workflow.png
        client.click_selector('[data-wf-node="answered"]')
        time.sleep(0.08)
        client.press_key("Tab", "Tab", 9)
        time.sleep(0.08)
        client.press_key("Enter", "Enter", 13)
        time.sleep(0.28)
        kbd_rules = client.eval_js("""(() => {
            const node = document.querySelector('[data-wf-node="rules"]');
            const box = node.querySelector(':scope > rect:first-of-type');
            const badge = node.querySelector(':scope > rect:nth-of-type(2)');
            return {
              activeKey: document.activeElement?.dataset?.wfNode || null,
              isSelected: node.classList.contains('is-selected'),
              focusVisible: node.matches(':focus-visible'),
              outlineStyle: getComputedStyle(node).outlineStyle,
              boxStroke: getComputedStyle(box).stroke,
              boxStrokeWidth: getComputedStyle(box).strokeWidth,
              badgeStyle: {
                fill: getComputedStyle(badge).fill,
                stroke: getComputedStyle(badge).stroke,
                filter: getComputedStyle(badge).filter
              },
              title: document.getElementById('wf-detail-title').textContent.trim()
            };
        })()""")
        assert kbd_rules["activeKey"] == "rules" and kbd_rules["isSelected"] and kbd_rules["focusVisible"] and kbd_rules["title"] == "Project Standing Rules", \
            f"Keyboard Tab+Enter failed on retro node rules: {kbd_rules}"
        assert kbd_rules["outlineStyle"] == "none" and kbd_rules["boxStroke"] == "rgb(245, 239, 226)" and kbd_rules["boxStrokeWidth"] == "2.4px", \
            f"Settled keyboard focus-visible stroke mismatch on rules: {kbd_rules}"
        assert kbd_rules["badgeStyle"] == {"fill": "rgb(147, 51, 234)", "stroke": "none", "filter": "none"}, \
            f"Standing rules inner badge polluted by keyboard focus styles: {kbd_rules['badgeStyle']}"

        client.click_selector('[data-wf-node="buddy"]')
        time.sleep(0.08)
        client.press_key("Tab", "Tab", 9)
        time.sleep(0.08)
        client.press_key("Enter", "Enter", 13)
        time.sleep(0.28)
        kbd_state = client.eval_js("""(() => {
            const node = document.querySelector('[data-wf-node="implement"]');
            const box = node.querySelector(':scope > rect:first-of-type');
            const pill = document.querySelector('#wf-detail .wf-example-pill');
            const pr = pill ? pill.getBoundingClientRect() : null;
            return {
              activeKey: document.activeElement?.dataset?.wfNode || null,
              isSelected: node.classList.contains('is-selected'),
              focusVisible: node.matches(':focus-visible'),
              outlineStyle: getComputedStyle(node).outlineStyle,
              boxStroke: getComputedStyle(box).stroke,
              boxStrokeWidth: getComputedStyle(box).strokeWidth,
              title: document.getElementById('wf-detail-title').textContent.trim(),
              metrics: document.getElementById('wf-detail-metrics').textContent,
              examplePillVisible: Boolean(pill && pill.textContent.trim() === 'Example data' && pr && pr.width > 0 && pr.height > 0)
            };
        })()""")
        assert kbd_state["activeKey"] == "implement" and kbd_state["isSelected"] and kbd_state["focusVisible"], \
            f"Keyboard Tab+Enter did not select and focus-visible implement: {kbd_state}"
        assert kbd_state["outlineStyle"] == "none" and kbd_state["boxStroke"] == "rgb(245, 239, 226)" and kbd_state["boxStrokeWidth"] == "2.4px", \
            f"Settled keyboard focus-visible stroke mismatch on implement: {kbd_state}"
        assert kbd_state["title"] == "Implement" and "(example 30d)" in kbd_state["metrics"] and kbd_state["examplePillVisible"], \
            f"Workflow keyboard Enter inspector check failed: {kbd_state}"

        if args.screenshots:
            client.eval_js("document.getElementById('workflow-stage').scrollIntoView({block: 'center', behavior: 'instant'})")
            time.sleep(0.2)
            client.screenshot(args.screenshots / "02-desktop-workflow.png")
            client.eval_js("document.getElementById('workstreams').scrollIntoView({block: 'start', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "01b-desktop-workstreams.png")
            client.eval_js("document.getElementById('reviewers').scrollIntoView({block: 'start', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "03-desktop-reviewers.png")
            client.eval_js("document.getElementById('substreams').scrollIntoView({block: 'start', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "03b-desktop-substreams.png")

        # Verify ALL 6/6 Bot spotlight tabs (non-default first, switching back to default manager)
        # followed by ArrowRight directly from Lead -> Scout
        all_bots = (
            ("scout", "Scout", {"github", "linear"}),
            ("reviewer", "Reviewer", {"handoff"}),
            ("buddy", "Review buddy", {"github"}),
            ("retro", "Retro", {"handoff"}),
            ("custom", "Custom bots", {"github", "linear", "handoff"}),
            ("manager", "Lead", {"github", "linear", "handoff"}),
        )
        dom_bot_count = client.eval_js("document.querySelectorAll('.bot-pill').length")
        assert dom_bot_count == len(all_bots), f"DOM .bot-pill count {dom_bot_count} != {len(all_bots)}"
        factory_board_checks = {}
        for bot_key, expected_bot_title, expected_sources in all_bots:
            client.click_selector(f'.bot-pill[data-bot="{bot_key}"]')
            time.sleep(0.08)
            bot_state = client.eval_js("""(() => {
                const board = document.querySelector('#factory .factory-board');
                const br = board.getBoundingClientRect();
                const cards = Array.from(board.querySelectorAll('.f-card, .hub-card'));
                const clipped = cards.filter(el => {
                  const r = el.getBoundingClientRect();
                  return r.width === 0 || r.height === 0
                    || r.left < br.left - 1 || r.right > br.right + 1
                    || r.top < br.top - 1 || r.bottom > br.bottom + 1;
                }).length;
                const overflowEls = Array.from(board.querySelectorAll('.f-card, .hub-card, .f-card-body, .hub-desc')).filter(el => (
                  el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1
                )).length;
                return {
                  title: document.getElementById('bot-title').textContent.trim(),
                  desc: document.getElementById('bot-desc').textContent.trim(),
                  highlighted: Array.from(document.querySelectorAll('.f-card.is-highlighted')).map(el => el.dataset.source),
                  inspectedCards: cards.length,
                  clipped,
                  overflowEls
                };
            })()""")
            assert bot_state["title"] == expected_bot_title and set(bot_state["highlighted"]) == expected_sources, \
                f"Bot click failed for {bot_key}: {bot_state}"
            assert bot_state["inspectedCards"] == 7 and bot_state["clipped"] == 0 and bot_state["overflowEls"] == 0, \
                f"Desktop #factory board clipping/overflow on bot {bot_key}: {bot_state}"
            factory_board_checks[bot_key] = bot_state["inspectedCards"]
            if bot_key == "reviewer":
                every_handoff_hits += assert_qualified_review_handoff("reviewerBotDesc", bot_state["desc"])
                verified_review_surfaces.append("reviewerBotDesc")

        # Press ArrowRight directly from Lead (currently active & focused) -> Scout
        client.press_key("ArrowRight", "ArrowRight", 39)
        time.sleep(0.1)
        assert client.eval_js("document.getElementById('bot-title').textContent.trim()") == "Scout", \
            "Bot ArrowRight directly from Lead did not advance to Scout"
        if args.screenshots:
            client.eval_js("document.querySelector('#factory .factory-board').scrollIntoView({block: 'center', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "04-desktop-factory.png")

        # Verify ALL 6/6 Workflow Loop tabs (non-default first, switching back to default worktrees) + ArrowRight
        all_loops = ("review", "retro", "integrations", "dtach", "researcher", "worktrees")
        dom_loop_count = client.eval_js("document.querySelectorAll('.loop-tab').length")
        assert dom_loop_count == len(all_loops), f"DOM .loop-tab count {dom_loop_count} != {len(all_loops)}"
        for loop_key in all_loops:
            client.click_selector(f'.loop-tab[data-loop="{loop_key}"]')
            time.sleep(0.08)
            visible_panels = client.eval_js("""
                Array.from(document.querySelectorAll('[data-loop-panel]'))
                  .filter(el => !el.hidden)
                  .map(el => el.dataset.loopPanel)
            """)
            assert visible_panels == [loop_key], f"Loop tab {loop_key} visibility mismatch: {visible_panels}"
        client.press_key("ArrowRight", "ArrowRight", 39)
        time.sleep(0.08)
        assert client.eval_js("!document.getElementById('loop-panel-review').hidden"), "Loop tab ArrowRight failed"
        client.click_selector('.loop-tab[data-loop="retro"]')
        time.sleep(0.1)

        # Verify Agents (4/4) and Bento features (6/6) cards: dimensions, zero clipping, AND real CSS hover effects
        hover_verified = {"agents": 0, "bento": 0}
        agents_bento_meta = client.eval_js("""({
            agentNames: Array.from(document.querySelectorAll('#agents .agent-pill strong')).map(el => el.textContent.trim()),
            bentoTitles: Array.from(document.querySelectorAll('#features .bento-card h3')).map(el => el.textContent.trim())
        })""")
        assert agents_bento_meta["agentNames"] == ["Claude Code", "Codex CLI", "OpenCode 2", "Antigravity CLI"], \
            f"Agents names mismatch: {agents_bento_meta['agentNames']}"
        assert len(agents_bento_meta["bentoTitles"]) == 6 and all(agents_bento_meta["bentoTitles"]), \
            f"Bento card count/titles mismatch: {agents_bento_meta['bentoTitles']}"

        for group_key, selector, expected_transform in (
            ("agents", "#agents .agent-pill", "matrix(1, 0, 0, 1, 0, -1)"),
            ("bento", "#features .bento-card", "matrix(1, 0, 0, 1, 0, -2)"),
        ):
            count = client.eval_js(f"document.querySelectorAll({json.dumps(selector)}).length")
            for idx in range(count):
                client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
                base = client.eval_js(f"""(() => {{
                    const el = document.querySelectorAll({json.dumps(selector)})[{idx}];
                    el.scrollIntoView({{block: 'center', behavior: 'instant'}});
                    const r = el.getBoundingClientRect();
                    const cs = getComputedStyle(el);
                    return {{
                      x: r.left + r.width / 2, y: r.top + r.height / 2,
                      w: r.width, h: r.height, left: r.left, right: r.right,
                      vw: window.innerWidth,
                      borderColor: cs.borderTopColor, transform: cs.transform
                    }};
                }})()""")
                assert base["w"] > 0 and base["h"] > 0 and base["left"] >= -1 and base["right"] <= base["vw"] + 1, \
                    f"Card clipped or invisible in {group_key}[{idx}]: {base}"
                client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": base["x"], "y": base["y"]})
                time.sleep(0.24)
                hovered = client.eval_js(f"""(() => {{
                    const el = document.querySelectorAll({json.dumps(selector)})[{idx}];
                    const cs = getComputedStyle(el);
                    return {{
                      isHover: el.matches(':hover'),
                      borderColor: cs.borderTopColor,
                      transform: cs.transform
                    }};
                }})()""")
                assert hovered["isHover"] and hovered["transform"] == expected_transform and hovered["borderColor"] != base["borderColor"], \
                    f"Hover effect failed on {group_key}[{idx}]: base={base} hovered={hovered}"
                hover_verified[group_key] += 1
        client.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
        time.sleep(0.22)

        if args.screenshots:
            client.eval_js("document.getElementById('loop').scrollIntoView({block: 'start', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "05-desktop-loop.png")
            client.eval_js("document.getElementById('features').scrollIntoView({block: 'start', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "06-desktop-bento.png")
            client.eval_js("document.querySelector('footer').scrollIntoView({block: 'end', behavior: 'instant'})")
            time.sleep(0.25)
            client.screenshot(args.screenshots / "09-desktop-install-footer.png")

        # Enumerate ALL copy buttons from DOM, seed clipboard with unique sentinel before EVERY click,
        # and verify exact readback on each target plus stubbed CTA failure handling
        dom_copy_targets = client.eval_js(
            "Array.from(document.querySelectorAll('[data-copy-target]')).map(el => el.getAttribute('data-copy-target'))"
        )
        assert dom_copy_targets == ["hero-install-cmd", "cta-install-cmd", "source-build-cmd"], \
            f"Unexpected DOM copy targets: {dom_copy_targets}"
        verified_copy_targets = []
        for copy_target in dom_copy_targets:
            if copy_target == "source-build-cmd":
                client.click_selector(".source-details summary")
                time.sleep(0.12)
            sentinel = f"__meridian_probe_sentinel_{copy_target}__"
            seeded = client.eval_js(f"""(async () => {{
                await navigator.clipboard.writeText({json.dumps(sentinel)});
                return await navigator.clipboard.readText();
            }})()""")
            assert seeded == sentinel, f"Failed to seed clipboard sentinel for {copy_target}: {seeded!r}"
            client.click_selector(f'[data-copy-target="{copy_target}"]')
            time.sleep(0.2)
            copy_ok = client.eval_js(f"""(async () => {{
                const label = document.querySelector('[data-copy-target="{copy_target}"] .copy-label').textContent.trim();
                const expected = document.getElementById('{copy_target}').textContent.trim();
                const actual = await navigator.clipboard.readText();
                return {{ label, matched: actual === expected, leftSentinel: actual !== {json.dumps(sentinel)} }};
            }})()""")
            assert copy_ok["label"] == "Copied" and copy_ok["matched"] and copy_ok["leftSentinel"], \
                f"Clipboard copy readback failed for {copy_target}: {copy_ok}"
            verified_copy_targets.append(copy_target)
            if copy_target == "source-build-cmd":
                client.click_selector(".source-details summary")
                time.sleep(0.1)

        fail_label = client.eval_js("""(async () => {
            const origWrite = navigator.clipboard.writeText.bind(navigator.clipboard);
            const origExec = document.execCommand.bind(document);
            navigator.clipboard.writeText = () => Promise.reject(new Error('denied'));
            document.execCommand = () => false;
            try {
              const btn = document.querySelector('[data-copy-target="cta-install-cmd"]');
              btn.click();
              await new Promise(r => setTimeout(r, 80));
              return { label: btn.querySelector('.copy-label').textContent.trim(), hasFailedClass: btn.classList.contains('is-failed') };
            } finally {
              navigator.clipboard.writeText = origWrite;
              document.execCommand = origExec;
            }
        })()""")
        assert fail_label["label"] == "Failed" and fail_label["hasFailedClass"], f"Copy failure was not surfaced: {fail_label}"

        # Verify ALL 8/8 FAQ items toggle both ways via real mouse clicks
        dom_faq_count = client.eval_js("document.querySelectorAll('.faq-item').length")
        assert dom_faq_count == 8, f"Expected 8 FAQ items, found {dom_faq_count}"
        for idx in range(1, dom_faq_count + 1):
            sel = f".faq-item:nth-of-type({idx}) summary"
            was_open = client.eval_js(f"document.querySelectorAll('.faq-item')[{idx - 1}].open")
            client.click_selector(sel)
            time.sleep(0.06)
            assert client.eval_js(f"document.querySelectorAll('.faq-item')[{idx - 1}].open") == (not was_open), \
                f"FAQ item {idx} did not toggle from open={was_open}"
            client.click_selector(sel)
            time.sleep(0.06)
            assert client.eval_js(f"document.querySelectorAll('.faq-item')[{idx - 1}].open") == was_open, \
                f"FAQ item {idx} did not toggle back to open={was_open}"

        # Verify both "Meridian home" (#top) brand links return to scrollY == 0 from a scrolled position
        def wait_scroll_to_top(start_y: float):
            prev = start_y
            stable = 0
            for _ in range(50):
                time.sleep(0.08)
                cur = client.eval_js("window.scrollY")
                if cur == 0:
                    return 0
                if cur == prev:
                    stable += 1
                    if stable >= 6:
                        return cur
                else:
                    stable = 0
                    prev = cur
            return client.eval_js("window.scrollY")

        client.eval_js("document.querySelector('footer').scrollIntoView({block: 'end', behavior: 'instant'})")
        time.sleep(0.15)
        header_before_y = client.eval_js("window.scrollY")
        assert header_before_y > 1000, f"Expected deep scroll before header brand click, got {header_before_y}"
        client.click_selector(".nav .brand", scroll=False)
        header_after_y = wait_scroll_to_top(header_before_y)
        assert header_after_y == 0, f"Header brand #top click did not return to top (before={header_before_y}, after={header_after_y})"

        # The smooth scroll of the header click may still end after scrollY is 0, and then undoes a jump made too early.
        for _ in range(20):
            client.eval_js("document.querySelector('footer').scrollIntoView({block: 'end', behavior: 'instant'})")
            time.sleep(0.15)
            footer_before_y = client.eval_js("window.scrollY")
            if footer_before_y > 1000:
                break
        assert footer_before_y > 1000, f"Expected deep scroll before footer brand click, got {footer_before_y}"
        client.click_selector(".footer .brand", scroll=False)
        footer_after_y = wait_scroll_to_top(footer_before_y)
        assert footer_after_y == 0, f"Footer brand #top click did not return to top (before={footer_before_y}, after={footer_after_y})"

        # Verify Tablet widths (768px, 820px, 920px, 921px, 960px)
        tablet_widths = (768, 820, 920, 921, 960)
        for tw in tablet_widths:
            client.call("Emulation.setDeviceMetricsOverride", {
                "width": tw, "height": 900, "deviceScaleFactor": 2, "mobile": False
            })
            time.sleep(0.15)
            nav_check = client.eval_js("""(() => {
                const nav = document.querySelector('.nav');
                const actions = document.querySelector('.nav-actions').getBoundingClientRect();
                return {
                  docOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
                  navOverflow: nav.scrollWidth > nav.clientWidth + 1,
                  actionsRight: actions.right,
                  vw: window.innerWidth
                };
            })()""")
            assert not nav_check["docOverflow"] and not nav_check["navOverflow"] and nav_check["actionsRight"] <= nav_check["vw"] + 1, \
                f"Tablet nav overflow at {tw}px: {nav_check}"

        # Verify Mobile viewport (390x844): per-section clipping, horizontal workflow interaction,
        # expanded source-block copy clearance, and drawer closing on persistent brand/Install links & resize
        client.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True
        })
        time.sleep(0.25)
        inspected_mobile_counts = {}
        for sec_id in ("workflow-stage", "workstreams", "reviewers", "substreams", "factory"):
            client.eval_js(f"document.getElementById({json.dumps(sec_id)}).scrollIntoView({{block: 'start', behavior: 'instant'}})")
            time.sleep(0.1)
            clip_check = client.eval_js(f"""(() => {{
                const docOv = document.documentElement.scrollWidth > document.documentElement.clientWidth;
                const sec = document.getElementById({json.dumps(sec_id)});
                const box = sec.querySelector('.stage-viewport, .factory-board') || sec;
                const br = box.getBoundingClientRect();
                const items = Array.from(box.querySelectorAll('.wf-canvas-wrap, .wf-detail, .m-window, .f-card, .hub-card'))
                  .filter(el => el.getBoundingClientRect().width > 0);
                const clipped = items.filter(el => {{
                  const r = el.getBoundingClientRect();
                  return r.left < br.left - 1 || r.right > br.right + 1;
                }}).length;
                return {{ docOv, inspected: items.length, clipped }};
            }})()""")
            assert not clip_check["docOv"] and clip_check["inspected"] > 0 and clip_check["clipped"] == 0, \
                f"Mobile overflow/clipping in #{sec_id}: {clip_check}"
            inspected_mobile_counts[sec_id] = clip_check["inspected"]

        # Mobile Workflow horizontal scroll + click activation of offscreen Retro node
        client.eval_js("""(() => {
            document.getElementById('workflow-stage').scrollIntoView({block: 'start', behavior: 'instant'});
            const sc = document.querySelector('.wf-scroll');
            sc.scrollLeft = sc.scrollWidth;
        })()""")
        time.sleep(0.15)
        client.click_selector('[data-wf-node="retro"]', scroll=False)
        time.sleep(0.15)
        mobile_wf = client.eval_js("""(() => {
            const sc = document.querySelector('.wf-scroll').getBoundingClientRect();
            const retro = document.querySelector('[data-wf-node="retro"]').getBoundingClientRect();
            const svgW = document.querySelector('.wf-svg').getBoundingClientRect().width;
            return {
              svgW,
              retroVisible: retro.left >= sc.left - 2 && retro.right <= sc.right + 2,
              title: document.getElementById('wf-detail-title').textContent.trim()
            };
        })()""")
        assert mobile_wf["svgW"] >= 600 and mobile_wf["retroVisible"] and mobile_wf["title"] == "Self-Improving Retro Loop", \
            f"Mobile workflow horizontal interaction failed: {mobile_wf}"

        if args.screenshots:
            client.screenshot(args.screenshots / "07b-mobile-workflow.png")

        # Mobile expanded source-build block: verify Copy button never overlaps scrolled <pre>
        client.click_selector(".source-details summary")
        time.sleep(0.15)
        src_check = client.eval_js("""(() => {
            const pre = document.querySelector('.source-block pre');
            const btn = document.querySelector('.source-block .cmd-copy');
            pre.scrollLeft = pre.scrollWidth;
            const pr = pre.getBoundingClientRect();
            const br = btn.getBoundingClientRect();
            return { preRight: pr.right, btnLeft: br.left, overlaps: pr.right > br.left + 1 };
        })()""")
        assert not src_check["overlaps"], f"Source-block Copy button overlaps <pre> on mobile: {src_check}"

        # Mobile drawer closes when clicking persistent top-bar Install button and Brand link
        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.1)
        client.click_selector(".nav-toggle", scroll=False)
        time.sleep(0.1)
        assert client.eval_js("!document.getElementById('mobile-menu').hidden"), "Mobile drawer did not open"
        client.click_selector(".nav-actions .btn", scroll=False)
        time.sleep(0.15)
        assert client.eval_js("document.getElementById('mobile-menu').hidden && document.querySelector('.nav-toggle').getAttribute('aria-expanded') === 'false'"), \
            "Mobile drawer stayed open after clicking Install button"

        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.1)
        client.click_selector(".nav-toggle", scroll=False)
        time.sleep(0.1)
        assert client.eval_js("!document.getElementById('mobile-menu').hidden"), "Mobile drawer did not reopen"
        client.click_selector(".nav .brand", scroll=False)
        time.sleep(0.15)
        assert client.eval_js("document.getElementById('mobile-menu').hidden && document.querySelector('.nav-toggle').getAttribute('aria-expanded') === 'false'"), \
            "Mobile drawer stayed open after clicking brand link"

        if args.screenshots:
            client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
            time.sleep(0.15)
            client.screenshot(args.screenshots / "07-mobile-hero.png")

        # Verify Mobile LANDSCAPE (844x390): drawer constrains to viewport height, scrolls internally,
        # and makes the last link ("Install for macOS") reachable & clickable inside the 390px viewport
        client.call("Emulation.setDeviceMetricsOverride", {
            "width": 844, "height": 390, "deviceScaleFactor": 2, "mobile": True
        })
        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.15)
        client.click_selector(".nav-toggle", scroll=False)
        time.sleep(0.12)
        landscape_drawer = client.eval_js("""(() => {
            const menu = document.getElementById('mobile-menu');
            const mr = menu.getBoundingClientRect();
            const cs = getComputedStyle(menu);
            menu.scrollTop = menu.scrollHeight;
            const last = menu.querySelector('a:last-child');
            const lr = last.getBoundingClientRect();
            return {
              hidden: menu.hidden,
              overflowY: cs.overflowY,
              menuBottom: mr.bottom,
              scrollHeight: menu.scrollHeight,
              clientHeight: menu.clientHeight,
              scrollTop: menu.scrollTop,
              lastText: last.textContent.trim(),
              lastTop: lr.top,
              lastBottom: lr.bottom,
              vh: window.innerHeight
            };
        })()""")
        assert not landscape_drawer["hidden"] and landscape_drawer["overflowY"] == "auto", \
            f"Landscape drawer missing internal scroll: {landscape_drawer}"
        assert landscape_drawer["menuBottom"] <= landscape_drawer["vh"] + 1 and landscape_drawer["scrollHeight"] > landscape_drawer["clientHeight"], \
            f"Landscape drawer not constrained/scrollable at 844x390: {landscape_drawer}"
        assert landscape_drawer["lastText"] == "Install for macOS" and landscape_drawer["lastTop"] >= 60 and landscape_drawer["lastBottom"] <= landscape_drawer["vh"] + 1, \
            f"Last landscape drawer link unreachable inside 390px viewport: {landscape_drawer}"
        if args.screenshots:
            client.screenshot(args.screenshots / "08-mobile-landscape-drawer.png")
        client.click_selector("#mobile-menu a:last-child", scroll=False)
        time.sleep(0.15)
        assert client.eval_js("document.getElementById('mobile-menu').hidden && document.querySelector('.nav-toggle').getAttribute('aria-expanded') === 'false'"), \
            "Clicking last link in landscape mobile drawer did not close drawer"

        # Reopen drawer at portrait 390x844 and resize above 920px (1024px) to verify breakpoint auto-close
        client.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True
        })
        client.eval_js("window.scrollTo({top: 0, behavior: 'instant'})")
        time.sleep(0.1)
        client.click_selector(".nav-toggle", scroll=False)
        time.sleep(0.1)
        assert client.eval_js("!document.getElementById('mobile-menu').hidden")
        client.call("Emulation.setDeviceMetricsOverride", {
            "width": 1024, "height": 900, "deviceScaleFactor": 2, "mobile": False
        })
        time.sleep(0.2)
        drawer_reset = client.eval_js("""({
            hidden: document.getElementById('mobile-menu').hidden,
            expanded: document.querySelector('.nav-toggle').getAttribute('aria-expanded')
        })""")
        assert drawer_reset["hidden"] and drawer_reset["expanded"] == "false", f"Mobile drawer stayed open on desktop resize: {drawer_reset}"

        # Final scan across ALL events captured during the entire run
        http_errors = []
        loading_failures = []
        console_errors = []
        external_requests = []
        for ev in client.events:
            m = ev.get("method")
            p = ev.get("params", {})
            if m == "Network.responseReceived":
                r = p.get("response", {})
                r_url = r.get("url", "")
                if not r_url.startswith(origin) and not r_url.startswith("data:"):
                    external_requests.append(r_url)
                if r.get("status", 200) >= 400:
                    http_errors.append((r_url, r["status"]))
            elif m == "Network.loadingFailed":
                loading_failures.append(p)
            elif m == "Runtime.exceptionThrown":
                console_errors.append(p)
            elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                console_errors.append(p)

        assert not external_requests, f"Unexpected external runtime requests: {external_requests}"
        assert not http_errors, f"HTTP errors during run: {http_errors}"
        assert not loading_failures, f"Network.loadingFailed events: {loading_failures}"
        assert not console_errors, f"Console/JS errors during run: {console_errors}"

        external_link_results = []
        if args.check_external:
            external_link_results = check_external_links(site_html)
        else:
            skipped_checks.append("external_http_head_checks (pass --check-external to run)")

        print("PASS: Meridian site verified in headless Chrome")
        print(f"  Git HEAD: {git_head} (clean={git_clean})")
        print(f"  Served subpath: {SUBPATH}/index.html (external runtime requests={len(external_requests)})")
        print(f"  Hero slogan: {desktop_layout['h1']} | Subtitle lead: {desktop_layout['heroSub'].split('.')[0]}.")
        print(f"  Metadata & OG/Twitter tags (9/9): title='{desktop_layout['title']}', og:image/twitter:image={expected_og_image}")
        print(f"  Unfolded sections: #workflow-stage (hero), #workstreams, #reviewers, #substreams (stage tabs={desktop_layout['stageTabCount']})")
        print(f"  README donation parity: Sponsors (x{len(desktop_layout['sponsorHrefs'])}) == {readme_sponsor} | PayPal (x{len(desktop_layout['paypalHrefs'])}) == {readme_paypal}")
        print(f"  Static PNG assets: icon.png={icon_dims[0]}x{icon_dims[1]} (SHA-256={icon_sha} matches docs/images/icon.png), og-image.png={og_dims[0]}x{og_dims[1]} (SHA-256={og_sha[:16]} matches live render of og-card.html)")
        print(f"  Repo doc/install links verified on disk ({len(repo_links)}): {', '.join(repo_links)}")
        print(f"  Reduced motion at load: {len(rm_load['opacities'])}/5 terminal lines opacity=1, scrollBehavior={rm_load['scrollBehavior']}, visibleDots={rm_load['visibleDots']}, pausedSvgs={rm_load['pausedCount']}/{rm_load['totalSvgs']}")
        print(f"  Normal motion: frame-to-frame SVG dot movement verified across 6 sections ({svg_motion_counts}, corner_dots={len(corner_dots)}); canvas {canvas_frame1['nonZero']} active pixels animated")
        print(f"  Desktop 1440px: scrollWidth={desktop_layout['scrollWidth']}px/{desktop_layout['clientWidth']}px, host pill overlap={desktop_layout['pillOverlapsLeft'] or desktop_layout['pillOverlapsRight']}, CTA cmd truncated={desktop_layout['ctaCmdTruncated']}, sticky anchor scrollY={after_y:.0f}px top={anchor_top:.1f}px")
        print(f"  Back-to-top #top links: header brand {header_before_y:.0f}px -> {header_after_y:.0f}px, footer brand {footer_before_y:.0f}px -> {footer_after_y:.0f}px")
        print(f"  Tablet widths verified ({', '.join(f'{w}px' for w in tablet_widths)}): nav overflow=0, doc overflow=0")
        print(f"  Docs-anchored (git show HEAD:docs/ @ {doc_ref_rev}) APFS ({', '.join(doc_apfs_folders)}) + eligibility verified across {len(verified_apfs_sections)} sections ({', '.join(verified_apfs_sections)}; {apfs_negative_rejected}/{len(verified_apfs_sections) * 8} negative inversions rejected)")
        print(f"  Docs-anchored (git show HEAD:docs/ @ {doc_ref_rev}) origin fallbacks verified across {len(verified_origin_sections)} sections ({', '.join(verified_origin_sections)})")
        print(f"  Docs-anchored (git show HEAD:docs/ @ {doc_ref_rev}) scoped standing-rules semantics (Always-on for all agents; both deferred mechanisms bound to agents with hooks; Codex/reviewers upfront) verified across {len(verified_rules_surfaces)} surfaces ({', '.join(verified_rules_surfaces)}; {rules_negative_rejected}/{len(verified_rules_surfaces) * 2} misattribution cases rejected)")
        print(f"  Docs-anchored (git show HEAD:docs/ @ {doc_ref_rev}) review-handoff qualification (explicit next-handoff sequence) verified across {len(verified_review_surfaces)} descriptions ({', '.join(verified_review_surfaces)}) and {len(verified_review_headings)} headings/leads ({', '.join(verified_review_headings)}; {every_handoff_hits} unqualified 'every ... handoff/diff' hits, {review_regressions_rejected}/4 regression samples rejected)")
        print(f"  Desktop #factory board ({len(factory_board_checks)}/6 bots): inspected cards per bot={factory_board_checks} (0 clipped across both axes, 0 content overflow)")
        print(f"  Workflow nodes ({dom_wf_count}/{len(all_wf_nodes)}): static HTML source + initial live DOM Review state + real mouse clicks verified full description, note, all 4/4 metrics & persistent 'Example data' badge; settled strokes implement pointer={pointer_implement} vs Tab+Enter=({kbd_state['boxStroke']}, {kbd_state['boxStrokeWidth']}), rules pointer={pointer_rules} vs Tab+Enter=({kbd_rules['boxStroke']}, {kbd_rules['boxStrokeWidth']}); Standing rules badge fill={unselected_rules_badge['fill']} stroke={unselected_rules_badge['stroke']} across unselected/pointer/keyboard")
        print(f"  Interactive sections: {dom_bot_count}/{len(all_bots)} bot tabs (switch-back to manager + direct ArrowRight->Scout), {dom_loop_count}/{len(all_loops)} loop tabs (switch-back to worktrees + ArrowRight), {hover_verified['agents']}/4 agent + {hover_verified['bento']}/6 bento hover transitions & non-clipping, {dom_faq_count}/{dom_faq_count} FAQ items toggled, and {len(verified_copy_targets)}/{len(dom_copy_targets)} DOM copy buttons ({', '.join(verified_copy_targets)}) sentinel-seeded readback + CTA failure verified")
        print(f"  Mobile 390x844 & 844x390 landscape: inspected containers per section={inspected_mobile_counts} (0 clipped); workflow scrolled & clicked Retro (svgW={mobile_wf['svgW']:.0f}px); source-block Copy non-overlapping (preRight={src_check['preRight']:.1f} <= btnLeft={src_check['btnLeft']:.1f}); landscape drawer menuBottom={landscape_drawer['menuBottom']:.0f}px/390px scroll={landscape_drawer['scrollHeight']}px>{landscape_drawer['clientHeight']}px last link '{landscape_drawer['lastText']}' bottom={landscape_drawer['lastBottom']:.0f}px clicked; drawer closed on Install, brand, and 1024px resize")
        if external_link_results:
            print(f"  External link live HEAD checks ({len(external_link_results)}):")
            for code, effective, orig in external_link_results:
                print(f"    {code} {effective} <- {orig}")
        print(f"  End-of-run scan: HTTP errors={len(http_errors)} | Network.loadingFailed={len(loading_failures)} | JS/console errors={len(console_errors)} | Skipped ({len(skipped_checks)}): {', '.join(skipped_checks) if skipped_checks else 'none'}")
    finally:
        if client:
            client.close()
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
            chrome.wait(timeout=5)
        shutil.rmtree(user_data, ignore_errors=True)
        httpd.shutdown()


if __name__ == "__main__":
    main()
