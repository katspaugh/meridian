//! Replacing a running host with a binary: the program, the screen and the views stay.
mod common;
use common::*;
use meridian_host::screen::Screen;
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    process::Command,
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

fn replace(dir: &Dir, binary: Option<&str>) -> std::process::Output {
    let mut c = Command::new(HOST);
    c.arg("--replace").arg(dir.socket());
    if let Some(b) = binary {
        c.arg(b);
    }
    c.output().unwrap()
}

fn numbers(seen: &[u8]) -> Vec<u32> {
    // macOS terminals sometimes print \r\r\n.
    let text = String::from_utf8_lossy(seen);
    let mut out = Vec::new();
    for piece in text.split('\n') {
        let line = piece.trim_end_matches('\r');
        if let Some(n) = line.strip_prefix('n').and_then(|d| d.parse().ok())
            && piece.ends_with('\r')
        {
            out.push(n);
        }
    }
    out
}

#[test]
fn nothing_is_lost_while_it_prints() {
    let dir = Dir::new();
    start(
        &dir,
        "while [ ! -f go ]; do sleep 0.02; done; i=0; while [ $i -lt 40000 ]; do i=$((i+1)); echo n$i; done; echo FIN$((2+2)); exec cat",
    );
    let (host, program) = (dir.pid("host.pid"), dir.pid("program.pid"));
    let mut view = View::attach(&dir, 100, 30);
    view.pump(200);
    view.seen.clear();
    fs::write(dir.file("go"), b"").unwrap();
    // 20 replacements from another thread while the view reads.
    let lines = Arc::new(AtomicUsize::new(0));
    let (seen_lines, path) = (lines.clone(), dir.socket());
    let replacer = std::thread::spawn(move || {
        let mut done = Vec::new();
        for k in 0..20 {
            while seen_lines.load(Ordering::Relaxed) < (k + 1) * 1800 {
                std::thread::sleep(Duration::from_millis(1));
            }
            done.push(
                Command::new(HOST)
                    .arg("--replace")
                    .arg(&path)
                    .output()
                    .unwrap(),
            );
        }
        done
    });
    let end = std::time::Instant::now() + Duration::from_secs(120);
    while !view.has("FIN4") {
        assert!(
            std::time::Instant::now() < end,
            "timed out; got {:?}",
            tail(&view.seen)
        );
        assert!(view.pump(5), "the view lost its connection");
        lines.store(
            view.seen.iter().filter(|&&b| b == b'\n').count(),
            Ordering::Relaxed,
        );
    }
    let results = replacer.join().unwrap();
    for r in &results {
        assert!(
            r.status.success(),
            "a replacement failed: {}",
            String::from_utf8_lossy(&r.stderr)
        );
    }
    let got = numbers(&view.seen);
    let expected: Vec<u32> = (1..=40000).collect();
    if got != expected {
        let missing: Vec<_> = expected
            .iter()
            .filter(|n| !got.contains(n))
            .take(5)
            .collect();
        panic!("{} lines, first missing {missing:?}", got.len());
    }
    assert!(
        alive(host) && alive(program),
        "the host or the program changed"
    );
    let ppid = Command::new("/bin/ps")
        .args(["-o", "ppid=", "-p", &program.to_string()])
        .output()
        .unwrap();
    assert_eq!(
        String::from_utf8_lossy(&ppid.stdout).trim(),
        host.to_string(),
        "the program has another parent"
    );
}

#[test]
fn the_views_stay_connected() {
    let dir = Dir::new();
    start(&dir, "exec /bin/sh -i");
    let host = dir.pid("host.pid");
    let mut view = View::attach(&dir, 90, 25);
    view.until("$ ", 5);
    let out = replace(&dir, None);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    view.type_text(b"echo still-$((3+4))\r");
    view.until("still-7", 5);
    let mut late = View::attach(&dir, 90, 25);
    late.until("still-7", 5);
    let mut hello = View::connect(&dir);
    hello.send(&packet(16, 0, &[]));
    hello.until("meridian-host 1\n", 5);
    assert!(alive(host));
    let name = Command::new("/bin/ps")
        .args(["-o", "comm=", "-p", &host.to_string()])
        .output()
        .unwrap();
    assert!(
        String::from_utf8_lossy(&name.stdout)
            .trim()
            .ends_with("meridian-host")
    );
}

/// What a new view of the terminal shows: text, styles, modes and cursor.
fn fresh_view(dir: &Dir) -> (String, Vec<u8>) {
    let mut view = View::attach(dir, 100, 30);
    view.until("marker-9", 5);
    view.pump(300);
    let mut screen = Screen::new(100, 30).unwrap();
    screen.write(&view.seen);
    (screen.text().unwrap(), screen.fingerprint().unwrap())
}

#[test]
fn an_unreadable_snapshot_falls_back_to_the_redraw() {
    let dir = Dir::new();
    start(
        &dir,
        "printf '\\033[1;32mgreen\\033[0m plain \\033[38;2;1;2;3mrgb\\033[0m\\n'; printf '\\033[?2004h\\033[?1000h\\033[?1006h'; i=0; while [ $i -lt 300 ]; do i=$((i+1)); echo line $i; done; echo marker-$((4+5)); exec cat",
    );
    let before = fresh_view(&dir);
    // A binary that damages the saved screen before it takes over.
    let wrapper = dir.file("damaging-host");
    fs::write(
        &wrapper,
        format!(
            "#!/bin/sh\nif [ \"$1\" = --resume ]; then size=$(wc -c < \"$2\"); printf 'damaged-damaged-damaged-damaged' | dd of=\"$2\" bs=1 seek=$((size - 200)) conv=notrunc 2>/dev/null; fi\nexec '{HOST}' \"$@\"\n"
        ),
    )
    .unwrap();
    fs::set_permissions(&wrapper, fs::Permissions::from_mode(0o755)).unwrap();
    let out = replace(&dir, Some(wrapper.to_str().unwrap()));
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let after = fresh_view(&dir);
    assert_eq!(before.0, after.0, "the text changed");
    assert_eq!(
        String::from_utf8_lossy(&before.1),
        String::from_utf8_lossy(&after.1),
        "styles or modes changed"
    );
}

#[test]
fn a_binary_that_does_not_start_leaves_the_old_host_running() {
    let dir = Dir::new();
    start(&dir, "exec /bin/sh -i");
    let host = dir.pid("host.pid");
    let mut view = View::attach(&dir, 80, 24);
    view.until("$ ", 5);
    let failing = dir.file("failing");
    fs::write(&failing, "#!/bin/sh\nexit 1\n").unwrap();
    fs::set_permissions(&failing, fs::Permissions::from_mode(0o755)).unwrap();
    let other = dir.file("other");
    fs::write(&other, "#!/bin/sh\necho something-else 9\n").unwrap();
    fs::set_permissions(&other, fs::Permissions::from_mode(0o755)).unwrap();
    let plain = dir.file("not-executable");
    fs::write(&plain, "not a program").unwrap();
    for binary in [
        "/no/such/binary",
        failing.to_str().unwrap(),
        other.to_str().unwrap(),
        plain.to_str().unwrap(),
    ] {
        let out = replace(&dir, Some(binary));
        assert_eq!(out.status.code(), Some(1), "{binary} was accepted");
        assert!(!out.stderr.is_empty());
    }
    // The host itself refuses a binary it cannot start, also when asked directly.
    let mut asker = View::connect(&dir);
    for chunk in b"/no/such/binary".chunks(8) {
        asker.send(&packet(17, chunk.len() as u8, chunk));
    }
    asker.send(&packet(18, 0, &[]));
    asker.until("replace failed", 5);
    assert!(alive(host));
    view.type_text(b"echo alive-$((1+1))\r");
    view.until("alive-2", 5);
    assert!(
        !dir.file("s.state").exists(),
        "a saved state was left behind"
    );
}
