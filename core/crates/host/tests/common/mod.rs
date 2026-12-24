//! Helpers for tests that run real hosts. Each test has its own folder under /tmp, and kills only the processes it
//! recorded, by pid: real dtach sessions run on the same Mac.
#![allow(dead_code)]
use std::{
    ffi::CString,
    fs,
    io::{Read, Write},
    os::unix::net::UnixStream,
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};

pub const HOST: &str = env!("CARGO_BIN_EXE_meridian-host");

/// The dtach to compare with: $DTACH, or the one on PATH.
pub fn dtach() -> Option<String> {
    if let Ok(path) = std::env::var("DTACH") {
        return Some(path);
    }
    let found = Command::new("/usr/bin/which").arg("dtach").output().ok()?;
    let path = String::from_utf8(found.stdout).ok()?.trim().to_owned();
    (!path.is_empty()).then_some(path)
}

pub struct Dir {
    pub path: PathBuf,
}

impl Dir {
    pub fn new() -> Dir {
        let template = CString::new("/tmp/mhost-XXXXXX").unwrap();
        let raw = template.into_raw();
        let made = unsafe { libc::mkdtemp(raw) };
        assert!(!made.is_null(), "mkdtemp");
        let path = PathBuf::from(unsafe { CString::from_raw(raw) }.into_string().unwrap());
        Dir { path }
    }

    pub fn socket(&self) -> PathBuf {
        self.path.join("s")
    }

    pub fn file(&self, name: &str) -> PathBuf {
        self.path.join(name)
    }

    pub fn read(&self, name: &str) -> String {
        fs::read_to_string(self.file(name)).unwrap_or_default()
    }

    /// The pid a program wrote with `echo $$ > NAME`.
    pub fn pid(&self, name: &str) -> i32 {
        wait_for(
            || self.read(name).trim().parse::<i32>().is_ok(),
            10,
            &format!("{name} written"),
        );
        self.read(name).trim().parse().unwrap()
    }
}

impl Drop for Dir {
    fn drop(&mut self) {
        for name in ["host.pid", "program.pid"] {
            if let Ok(pid) = self.read(name).trim().parse::<i32>() {
                unsafe { libc::kill(pid, libc::SIGKILL) };
            }
        }
        let _ = fs::remove_dir_all(&self.path);
    }
}

pub fn alive(pid: i32) -> bool {
    // A zombie is gone for our purpose: the host reaps its program, and tests do not reap the host.
    let out = Command::new("/bin/ps")
        .args(["-o", "stat=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    let stat = String::from_utf8_lossy(&out.stdout);
    !stat.trim().is_empty() && !stat.contains('Z')
}

pub fn wait_for(mut done: impl FnMut() -> bool, seconds: u64, what: &str) {
    let end = Instant::now() + Duration::from_secs(seconds);
    while !done() {
        assert!(Instant::now() < end, "timed out waiting for {what}");
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// Start a session in the background as the bridge does: `HOST -n SOCKET -r winch /bin/sh -c SCRIPT`. The script
/// runs after the pids of the host and the program are written to host.pid and program.pid.
pub fn start_with(host: &str, dir: &Dir, script: &str, env: &[(&str, &str)]) -> Output {
    let full = format!("echo $PPID > host.pid; echo $$ > program.pid; {script}");
    let mut command = Command::new(host);
    command
        .current_dir(&dir.path)
        .arg("-n")
        .arg(dir.socket())
        .args(["-r", "winch", "/bin/sh", "-c", &full]);
    command.env("PS1", "$ ").env("TERM", "xterm-256color");
    for (k, v) in env {
        command.env(k, v);
    }
    let out = command
        .stdin(Stdio::null())
        .output()
        .expect("start the host");
    if out.status.success() {
        dir.pid("program.pid");
    }
    out
}

pub fn start(dir: &Dir, script: &str) {
    let out = start_with(HOST, dir, script, &[]);
    assert!(
        out.status.success(),
        "start failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
}

pub fn packet(kind: u8, length: u8, payload: &[u8]) -> [u8; 10] {
    let mut p = [0u8; 10];
    p[0] = kind;
    p[1] = length;
    p[2..2 + payload.len()].copy_from_slice(payload);
    p
}

pub fn size_packet(kind: u8, cols: u16, rows: u16) -> [u8; 10] {
    let mut ws = [0u8; 8];
    ws[0..2].copy_from_slice(&rows.to_ne_bytes());
    ws[2..4].copy_from_slice(&cols.to_ne_bytes());
    packet(kind, if kind == 4 { 3 } else { 0 }, &ws)
}

/// A connection as the app's view makes it.
pub struct View {
    pub io: UnixStream,
    pub seen: Vec<u8>,
}

impl View {
    pub fn connect(dir: &Dir) -> View {
        let io = UnixStream::connect(dir.socket()).expect("connect");
        io.set_read_timeout(Some(Duration::from_millis(20)))
            .unwrap();
        View {
            io,
            seen: Vec::new(),
        }
    }

    /// Attach and say the size, as DtachConnection does with a meridian-host.
    pub fn attach(dir: &Dir, cols: u16, rows: u16) -> View {
        let mut v = View::connect(dir);
        v.send(&packet(1, 0, &[]));
        v.send(&size_packet(3, cols, rows));
        v
    }

    pub fn send(&mut self, bytes: &[u8]) {
        self.io.write_all(bytes).expect("send");
    }

    pub fn type_text(&mut self, text: &[u8]) {
        for chunk in text.chunks(8) {
            self.send(&packet(0, chunk.len() as u8, chunk));
        }
    }

    /// Read what arrives in the next `ms` milliseconds; false at the end of the stream.
    pub fn pump(&mut self, ms: u64) -> bool {
        let end = Instant::now() + Duration::from_millis(ms);
        let mut buffer = [0u8; 65536];
        loop {
            match self.io.read(&mut buffer) {
                Ok(0) => return false,
                Ok(n) => self.seen.extend_from_slice(&buffer[..n]),
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
                Err(_) => return false,
            }
            if Instant::now() >= end {
                return true;
            }
        }
    }

    pub fn has(&self, text: &str) -> bool {
        contains(&self.seen, text.as_bytes())
    }

    /// Read until `text` arrives; how long it took.
    pub fn until(&mut self, text: &str, seconds: u64) -> Duration {
        let started = Instant::now();
        while !self.has(text) {
            assert!(
                started.elapsed() < Duration::from_secs(seconds),
                "timed out waiting for {text:?}; got {:?}",
                tail(&self.seen)
            );
            if !self.pump(10) && !self.has(text) {
                panic!(
                    "the stream ended before {text:?}; got {:?}",
                    tail(&self.seen)
                );
            }
        }
        started.elapsed()
    }

    /// Read until the host closes the connection.
    pub fn until_closed(&mut self, seconds: u64) {
        let end = Instant::now() + Duration::from_secs(seconds);
        while self.pump(10) {
            assert!(Instant::now() < end, "the connection stayed open");
        }
    }
}

pub fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack.windows(needle.len()).any(|w| w == needle)
}

pub fn tail(bytes: &[u8]) -> String {
    String::from_utf8_lossy(&bytes[bytes.len().saturating_sub(300)..]).into_owned()
}

/// Resident memory of a process in megabytes.
pub fn rss_mb(pid: i32) -> f64 {
    let out = Command::new("/bin/ps")
        .args(["-o", "rss=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout)
        .trim()
        .parse::<f64>()
        .unwrap_or(0.0)
        / 1024.0
}

pub fn mode(path: &Path) -> u32 {
    use std::os::unix::fs::PermissionsExt;
    fs::symlink_metadata(path).unwrap().permissions().mode() & 0o7777
}
