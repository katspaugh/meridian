//! A real host with a real program, through its socket and its command line.
mod common;
use common::*;
use meridian_host::screen::Screen;
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

#[test]
fn a_late_view_sees_the_screen() {
    let dir = Dir::new();
    start(
        &dir,
        "i=0; while [ $i -lt 500 ]; do i=$((i+1)); echo row$i; done; echo END$((1+1)); exec cat",
    );
    wait_for(|| View::connect(&dir).io.peer_addr().is_ok(), 5, "socket");
    std::thread::sleep(Duration::from_millis(300));
    let mut view = View::attach(&dir, 100, 30);
    let took = view.until("END2", 5);
    view.pump(100);
    let mut screen = Screen::new(100, 30).unwrap();
    screen.write(&view.seen);
    let text = screen.text().unwrap();
    assert!(
        text.contains("row1\n") && text.contains("row500\n"),
        "scrollback missing"
    );
    assert!(took < Duration::from_secs(1), "the screen took {took:?}");
}

#[test]
fn the_screen_waits_for_the_views_size() {
    let dir = Dir::new();
    start(&dir, "echo before; exec /bin/sh -i");
    let mut view = View::connect(&dir);
    view.send(&packet(1, 0, &[]));
    view.pump(300);
    assert!(
        view.seen.is_empty(),
        "sent before the size: {:?}",
        tail(&view.seen)
    );
    view.send(&size_packet(3, 50, 10));
    view.until("before", 5);
    view.type_text(b"stty size\r");
    view.until("10 50", 5);
}

#[test]
fn hello_is_answered_and_input_without_attach_works() {
    let dir = Dir::new();
    start(&dir, "exec cat > typed");
    let mut hello = View::connect(&dir);
    hello.send(&packet(16, 0, &[]));
    hello.until("meridian-host 1\n", 2);
    assert_eq!(hello.seen, b"meridian-host 1\n");
    let mut pusher = View::connect(&dir);
    pusher.type_text(b"typed without a view\r");
    wait_for(
        || dir.read("typed").contains("typed without a view"),
        5,
        "input",
    );
    pusher.pump(100);
    assert!(
        pusher.seen.is_empty(),
        "an unattached connection got output"
    );
    // Once attached, a hello is no longer answered: the stream is the terminal's.
    let mut view = View::attach(&dir, 80, 24);
    view.pump(200);
    view.send(&packet(16, 0, &[]));
    view.pump(200);
    assert!(!view.has("meridian-host 1"));
}

#[test]
fn the_program_ends_the_host() {
    for with_view in [false, true] {
        let dir = Dir::new();
        start(&dir, "sleep 0.5; echo bye");
        let (host, program) = (dir.pid("host.pid"), dir.pid("program.pid"));
        let mut view = with_view.then(|| View::attach(&dir, 80, 24));
        if let Some(v) = view.as_mut() {
            v.until("bye", 5);
            v.until_closed(5);
        }
        wait_for(|| !dir.socket().exists(), 5, "the socket removed");
        wait_for(|| !alive(host) && !alive(program), 5, "no process left");
    }
}

#[test]
fn sigterm_ends_the_program() {
    let dir = Dir::new();
    start(&dir, "exec sleep 100");
    let (host, program) = (dir.pid("host.pid"), dir.pid("program.pid"));
    let mut view = View::attach(&dir, 80, 24);
    view.pump(100);
    unsafe { libc::kill(host, libc::SIGTERM) };
    view.until_closed(5);
    wait_for(|| !dir.socket().exists(), 5, "the socket removed");
    wait_for(|| !alive(host) && !alive(program), 5, "no process left");
}

#[test]
fn a_view_that_stops_reading_does_not_stop_the_program() {
    let dir = Dir::new();
    // 100 MB of lines, then a mark on the screen and in a file.
    start(
        &dir,
        "sleep 0.3; yes 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx' | head -c 100000000; echo FINISHED$((1+1)); echo done > done; exec cat",
    );
    let host = dir.pid("host.pid");
    let mut view = View::attach(&dir, 120, 40);
    // Read the first redraw, then stop reading.
    view.pump(100);
    let started = Instant::now();
    let mut most: f64 = 0.0;
    while dir.read("done").is_empty() {
        assert!(
            started.elapsed() < Duration::from_secs(120),
            "the program stalled"
        );
        most = most.max(rss_mb(host));
        std::thread::sleep(Duration::from_millis(50));
    }
    most = most.max(rss_mb(host));
    eprintln!(
        "100 MB in {:?}; host memory at most {most:.1} MB",
        started.elapsed()
    );
    assert!(most < 40.0, "host memory {most:.1} MB");
    view.seen.clear();
    view.until("FINISHED2", 10);
}

/// 1 MB of every byte value to a program that reads in raw mode and sleeps between reads, while it keeps printing.
/// dtach writes input with blocking writes, so with dtach the program must not print while it reads.
fn paste_to(host_binary: &str, dir: &Dir, client: &str, ticking: bool) {
    let tick = if ticking { "printf 'tick%d ' $n;" } else { "" };
    let script = format!(
        "stty raw -echo; n=0; while [ $(wc -c < pasted) -lt 1048576 ] && [ $n -lt 6000 ]; do dd bs=8192 count=1 >> pasted 2>/dev/null; n=$((n+1)); {tick} sleep 0.01; done; echo PASTED; exec cat"
    );
    let script = script.as_str();
    fs::write(dir.file("pasted"), b"").unwrap();
    let out = start_with(host_binary, dir, script, &[]);
    assert!(out.status.success());
    let mut view = View::attach(dir, 80, 24);
    view.pump(200);
    let mut data = vec![0u8; 1 << 20];
    let mut x: u32 = 12345;
    for b in data.iter_mut() {
        x = x.wrapping_mul(1103515245).wrapping_add(12345);
        *b = (x >> 16) as u8;
    }
    let mut paste = Command::new(client)
        .arg("-p")
        .arg(dir.socket())
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    let mut input = paste.stdin.take().unwrap();
    let writer = std::thread::spawn(move || input.write_all(&data).map(|_| data));
    if ticking {
        // Output goes on while the paste is read.
        view.seen.clear();
        view.until("tick3 ", 20);
        view.seen.clear();
        view.until("tick9 ", 20);
    }
    let data = writer.join().unwrap().unwrap();
    assert!(paste.wait().unwrap().success());
    view.until("PASTED", 120);
    let got = fs::read(dir.file("pasted")).unwrap();
    assert_eq!(got.len(), data.len());
    assert_eq!(
        Sha256::digest(&got),
        Sha256::digest(&data),
        "the paste arrived changed"
    );
}

#[test]
fn a_view_attaches_while_a_paste_waits_for_a_program_that_does_not_read() {
    let dir = Dir::new();
    // The program reads nothing until the file go exists, then takes 512 KB.
    start(
        &dir,
        "stty raw -echo; echo READY; while [ ! -e go ]; do sleep 0.05; done; head -c 524288 > pasted; stty sane; echo PASTED; exec /bin/sh -i",
    );
    let mut first = View::attach(&dir, 80, 24);
    first.until("READY", 5);
    let mut paste = Command::new(HOST)
        .arg("-p")
        .arg(dir.socket())
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    let mut input = paste.stdin.take().unwrap();
    let writer = std::thread::spawn(move || input.write_all(&vec![b'x'; 524288]));
    // The paste fills the program's input; the client is still writing.
    std::thread::sleep(Duration::from_millis(500));
    assert!(
        !writer.is_finished(),
        "the paste did not wait for the program"
    );
    // A reopened app attaches and gets the screen meanwhile.
    let mut second = View::connect(&dir);
    second.send(&packet(16, 0, &[]));
    second.send(&packet(1, 0, &[]));
    second.send(&size_packet(3, 80, 24));
    let took = second.until("READY", 5);
    assert!(took < Duration::from_secs(1), "the screen took {took:?}");
    // A view that is not pasting changes the size meanwhile.
    first.send(&size_packet(3, 100, 30));
    first.pump(200);
    fs::write(dir.file("go"), b"").unwrap();
    writer.join().unwrap().unwrap();
    assert!(paste.wait().unwrap().success());
    second.until("PASTED", 30);
    assert_eq!(fs::read(dir.file("pasted")).unwrap().len(), 524288);
    second.type_text(b"stty size\r");
    second.until("30 100", 10);
}

/// The host's CPU time in seconds, as ps reports it.
fn cpu_seconds(pid: i32) -> f64 {
    let out = Command::new("/bin/ps")
        .args(["-o", "time=", "-p", &pid.to_string()])
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&out.stdout);
    text.trim().split(':').fold(0.0, |total, part| {
        total * 60.0 + part.parse::<f64>().unwrap_or(0.0)
    })
}

#[test]
fn a_paste_from_a_client_that_ended_waits_without_spinning() {
    let dir = Dir::new();
    start(
        &dir,
        "stty raw -echo; touch ready; while [ ! -e go ]; do sleep 0.05; done; head -c 70000 > pasted; echo PASTED; exec cat",
    );
    let host = dir.pid("host.pid");
    wait_for(|| dir.file("ready").exists(), 5, "raw mode");
    // More than the program's input holds, so some waits with the client, which then ends.
    let mut paste = Command::new(HOST)
        .arg("-p")
        .arg(dir.socket())
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    paste
        .stdin
        .take()
        .unwrap()
        .write_all(&vec![b'y'; 70000])
        .unwrap();
    assert!(paste.wait().unwrap().success());
    std::thread::sleep(Duration::from_millis(300));
    let before = cpu_seconds(host);
    std::thread::sleep(Duration::from_secs(1));
    let used = cpu_seconds(host) - before;
    assert!(
        used < 0.2,
        "the host used {used:.2} s of CPU in a second while the paste waited"
    );
    fs::write(dir.file("go"), b"").unwrap();
    wait_for(
        || {
            fs::metadata(dir.file("pasted"))
                .map(|m| m.len() == 70000)
                .unwrap_or(false)
        },
        10,
        "the whole paste",
    );
}

#[test]
fn a_large_paste_arrives_whole() {
    paste_to(HOST, &Dir::new(), HOST, true);
}

#[test]
fn two_views_of_different_sizes() {
    let dir = Dir::new();
    start(&dir, "exec /bin/sh -i");
    let mut a = View::attach(&dir, 80, 24);
    a.until("$ ", 5);
    let mut b = View::attach(&dir, 100, 30);
    b.until("$ ", 5);
    b.type_text(b"stty size\r");
    b.until("30 100", 5);
    a.until("30 100", 5);
    a.send(&size_packet(3, 70, 20));
    a.type_text(b"stty size; echo ok$((1+1))\r");
    a.until("20 70", 5);
    b.until("ok2", 5);
    b.until("20 70", 5);
}

#[test]
fn answers_queries_only_without_a_view() {
    // Without a view the host answers where the cursor is.
    let alone = Dir::new();
    start(
        &alone,
        "stty raw -echo; printf 'abc\\033[6n'; head -c 6 > reply; exec cat",
    );
    wait_for(
        || alone.read("reply") == "\x1b[1;4R",
        5,
        "the host's answer",
    );
    // With a view the view answers, and the host stays silent.
    let viewed = Dir::new();
    start(
        &viewed,
        "while [ ! -f go ]; do sleep 0.02; done; stty raw -echo; printf '\\033[6n'; head -c 6 > reply; exec cat",
    );
    let mut view = View::attach(&viewed, 80, 24);
    view.pump(100);
    fs::write(viewed.file("go"), b"").unwrap();
    view.until("\x1b[6n", 5);
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(
        viewed.read("reply"),
        "",
        "the host answered while a view was attached"
    );
    view.type_text(b"\x1b[7;7R");
    wait_for(
        || viewed.read("reply") == "\x1b[7;7R",
        5,
        "the view's answer",
    );
}

#[test]
fn the_socket_is_private() {
    let dir = Dir::new();
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(&dir.path, fs::Permissions::from_mode(0o755)).unwrap();
    let before = unsafe { libc::umask(0o022) };
    start(&dir, "umask > umask; exec cat");
    unsafe { libc::umask(before) };
    assert_eq!(mode(&dir.socket()) & 0o777, 0o600);
    assert_eq!(mode(&dir.path), 0o755, "the folder's mode changed");
    wait_for(|| !dir.read("umask").is_empty(), 5, "umask");
    assert_eq!(
        dir.read("umask").trim(),
        "0022",
        "the program got another umask"
    );
}

#[test]
fn the_listener_is_the_parent_of_the_command() {
    let dir = Dir::new();
    let out = start_with(
        HOST,
        &dir,
        "exec sleep 100",
        &[("MERIDIAN_TEST_MARK", "mark-1234")],
    );
    assert!(out.status.success());
    let (host, program) = (dir.pid("host.pid"), dir.pid("program.pid"));
    let ppid = Command::new("/bin/ps")
        .args(["-o", "ppid=", "-p", &program.to_string()])
        .output()
        .unwrap();
    assert_eq!(
        String::from_utf8_lossy(&ppid.stdout).trim(),
        host.to_string()
    );
    let socket = dir.socket().to_string_lossy().into_owned();
    let listeners = Command::new("/usr/sbin/lsof")
        .args(["-t", "-a", "-U", "-c", "meridian-host", &socket])
        .output()
        .unwrap();
    assert!(
        String::from_utf8_lossy(&listeners.stdout)
            .split_whitespace()
            .any(|p| p == host.to_string())
    );
    // The bridge reads the environment of the listener, as it does of dtach. (macOS shows no environment for
    // its own binaries, such as the sleep here.)
    let shown = Command::new("/bin/ps")
        .args(["eww", "-o", "command=", "-p", &host.to_string()])
        .output()
        .unwrap();
    assert!(
        String::from_utf8_lossy(&shown.stdout).contains("MERIDIAN_TEST_MARK=mark-1234"),
        "environment of the host"
    );
    // The program holds neither the socket nor the master side of its terminal.
    let files = Command::new("/usr/sbin/lsof")
        .args(["-p", &program.to_string()])
        .output()
        .unwrap();
    let files = String::from_utf8_lossy(&files.stdout);
    assert!(
        !files.contains(&socket) && !files.contains("ptmx"),
        "the program inherited: {files}"
    );
}

#[test]
fn starting_returns_at_once_and_reports_errors() {
    let dir = Dir::new();
    let started = Instant::now();
    // Output captured through pipes: the host must not keep them open.
    let out = start_with(HOST, &dir, "exec sleep 100", &[]);
    assert!(out.status.success());
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "start took {:?}",
        started.elapsed()
    );
    let again = start_with(HOST, &dir, "exec sleep 100", &[]);
    assert_eq!(again.status.code(), Some(1));
    assert!(!again.stderr.is_empty());
    let other = Dir::new();
    let missing = Command::new(HOST)
        .arg("-n")
        .arg(other.socket())
        .arg("/no/such/program")
        .output()
        .unwrap();
    assert_eq!(missing.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&missing.stderr).contains("/no/such/program"));
    assert!(!other.socket().exists(), "a socket was left behind");
    let version = Command::new(HOST).arg("--version").output().unwrap();
    assert!(String::from_utf8_lossy(&version.stdout).starts_with("meridian-host "));
}

// The clients -p and -a, against this host and against dtach.

fn hosts() -> Vec<String> {
    let mut all = vec![HOST.to_owned()];
    match dtach() {
        Some(d) => all.push(d),
        None => eprintln!("SKIPPED the dtach half: no dtach on PATH and DTACH is not set"),
    }
    all
}

#[test]
fn push_reaches_the_program_on_either_host() {
    for host in hosts() {
        let dir = Dir::new();
        assert!(
            start_with(&host, &dir, "exec cat > typed", &[])
                .status
                .success()
        );
        let mut push = Command::new(HOST)
            .arg("-p")
            .arg(dir.socket())
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        push.stdin
            .take()
            .unwrap()
            .write_all(b"pushed text\n")
            .unwrap();
        assert!(push.wait().unwrap().success());
        wait_for(
            || dir.read("typed").contains("pushed text"),
            5,
            &format!("input through {host}"),
        );
    }
}

#[test]
fn a_large_paste_arrives_whole_on_dtach() {
    match dtach() {
        Some(d) => paste_to(&d, &Dir::new(), HOST, false),
        None => eprintln!("SKIPPED: no dtach"),
    }
}

/// Run `HOST -a SOCKET -E -z -r winch` in a terminal of its own, as Terminal.app would.
struct Attached {
    master: std::fs::File,
    child: std::process::Child,
    seen: Vec<u8>,
}

impl Attached {
    fn new(dir: &Dir, cols: u16, rows: u16) -> Attached {
        use std::os::fd::FromRawFd;
        let (mut master, mut slave) = (0, 0);
        let mut ws = libc::winsize {
            ws_row: rows,
            ws_col: cols,
            ws_xpixel: 0,
            ws_ypixel: 0,
        };
        assert_eq!(
            unsafe {
                libc::openpty(
                    &mut master,
                    &mut slave,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    &mut ws,
                )
            },
            0
        );
        unsafe { libc::fcntl(master, libc::F_SETFD, libc::FD_CLOEXEC) };
        let io = |fd: i32| unsafe { Stdio::from_raw_fd(libc::dup(fd)) };
        let mut command = Command::new(HOST);
        command
            .arg("-a")
            .arg(dir.socket())
            .args(["-E", "-z", "-r", "winch"])
            .stdin(io(slave))
            .stdout(io(slave))
            .stderr(io(slave));
        unsafe {
            use std::os::unix::process::CommandExt;
            command.pre_exec(|| {
                libc::setsid();
                libc::ioctl(0, libc::TIOCSCTTY as _, 0);
                Ok(())
            });
        }
        let child = command.spawn().unwrap();
        unsafe { libc::close(slave) };
        unsafe {
            libc::fcntl(
                master,
                libc::F_SETFL,
                libc::fcntl(master, libc::F_GETFL) | libc::O_NONBLOCK,
            )
        };
        Attached {
            master: unsafe { std::fs::File::from_raw_fd(master) },
            child,
            seen: Vec::new(),
        }
    }

    fn until(&mut self, text: &str, seconds: u64) {
        use std::io::Read;
        let end = Instant::now() + Duration::from_secs(seconds);
        let mut buffer = [0u8; 65536];
        while !contains(&self.seen, text.as_bytes()) {
            assert!(
                Instant::now() < end,
                "timed out waiting for {text:?}; got {:?}",
                tail(&self.seen)
            );
            match self.master.read(&mut buffer) {
                Ok(n) if n > 0 => self.seen.extend_from_slice(&buffer[..n]),
                _ => std::thread::sleep(Duration::from_millis(10)),
            }
        }
    }

    fn resize(&mut self, cols: u16, rows: u16) {
        use std::os::fd::AsRawFd;
        let ws = libc::winsize {
            ws_row: rows,
            ws_col: cols,
            ws_xpixel: 0,
            ws_ypixel: 0,
        };
        unsafe { libc::ioctl(self.master.as_raw_fd(), libc::TIOCSWINSZ, &ws) };
    }
}

impl Drop for Attached {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[test]
fn attach_shows_and_types_on_either_host() {
    for host in hosts() {
        let dir = Dir::new();
        assert!(
            start_with(&host, &dir, "exec /bin/sh -i", &[])
                .status
                .success()
        );
        let mut term = Attached::new(&dir, 90, 25);
        term.write_keys(b"echo hi-$((1+1))\r");
        term.until("hi-2", 5);
        term.resize(77, 21);
        term.write_keys(b"stty size\r");
        term.until("21 77", 5);
        term.write_keys(b"exit\r");
        // Keep reading, as a terminal does, so the client is never stuck writing.
        term.until("[EOF", 10);
        let status = term.child.wait().unwrap();
        assert!(status.success(), "{host}: the client ended with {status}");
        wait_for(|| !dir.socket().exists(), 5, "the socket removed");
    }
}

impl Attached {
    fn write_keys(&mut self, keys: &[u8]) {
        self.master.write_all(keys).unwrap();
    }
}
