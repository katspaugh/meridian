// Throwaway prototype: one process owns a PTY and its screen, speaks dtach's socket protocol, gives a new client the
// whole screen, and can replace its own binary without ending the program.
use libghostty_vt::{Terminal, effect, fmt::{Extras, Format, Formatter}, screen::Screen, snapshot::Decoder, terminal::CompressionMode};
use std::{env, ffi::CString, fs, io::{Read, Write}, os::fd::{AsRawFd, FromRawFd, RawFd}, os::unix::net::{UnixListener, UnixStream}, time::Instant};

type R<T> = Result<T, Box<dyn std::error::Error>>;

#[derive(Default)]
struct Answers(Vec<u8>);
impl effect::OnPtyWrite for Answers {
    fn on_pty_write<'t>(&mut self, _: &'t Terminal<'_>, data: &'t [u8]) { self.0.extend_from_slice(data); }
}

fn screen(cols: u16, rows: u16) -> R<Terminal<'static>> {
    let mut t = Terminal::new(cols, rows)?;
    prepare(&mut t)?;
    Ok(t)
}
fn prepare(t: &mut Terminal<'static>) -> R<()> {
    t.set_continuation_max_bytes(1 << 20)?;
    t.set_scrollback_max_bytes(Some(10 << 20))?;
    Ok(())
}
fn format(t: &Terminal, f: Format, extras: Extras) -> R<Vec<u8>> {
    let mut x = Formatter::new(t)?;
    x.set_format(f)?.set_trim(false)?.set_unwrap(f == Format::Vt && env::var("HARD").is_err())?.set_extras(extras)?;
    Ok(x.format_alloc(None)?.to_vec())
}
fn saved(t: &Terminal) -> R<Vec<u8>> { Ok(t.encode_snapshot_alloc(None)?.map(|b| b.to_vec()).unwrap_or_default()) }
fn restored(b: &[u8]) -> R<Terminal<'static>> { Ok(Decoder::new_buf(b)?.decode()?) }

/// What a fresh Ghostty surface must receive to show t, both screens and the unfinished sequence included.
fn redraw(t: &Terminal) -> R<Vec<u8>> {
    let mut out = Vec::new();
    if t.active_screen()? == Screen::Alternate {
        let mut below = restored(&saved(t)?)?;
        below.vt_write(b"\x18\x1b[?1049l");
        out.extend(format(&below, Format::Vt, Extras::CURSOR | Extras::STYLE | Extras::KITTY_KEYBOARD | Extras::CHARSETS | Extras::PROTECTION | Extras::HYPERLINK)?);
        out.extend(b"\x1b[?1049h\x1b[H\x1b[0m");
    }
    out.extend(format(t, Format::Vt, Extras::ALL)?);
    if let Some(rest) = t.continuation_alloc(None)? { out.extend_from_slice(&rest); }
    Ok(out)
}

fn view(t: &Terminal) -> R<(Vec<u8>, Vec<u8>, String)> {
    Ok((format(t, Format::Plain, Extras::NONE)?, format(t, Format::Vt, Extras::ALL)?,
        format!("{:?} cursor {},{} visible {} mouse {} rows {}", t.active_screen()?, t.cursor_x()?, t.cursor_y()?,
                t.is_cursor_visible()?, t.is_mouse_tracking()?, t.total_rows()?)))
}

fn fidelity(file: &str, cols: u16, rows: u16) -> R<()> {
    let data = fs::read(file)?;
    let mut full = screen(cols, rows)?;
    let (mut same, mut after, mut native, mut resized, cuts) = (0, 0, 0, 0, 40);
    let (mut worst, mut biggest, mut notes) = (0f64, 0, Vec::new());
    let mut whole = screen(cols, rows)?;
    whole.vt_write(&data);
    let end = view(&whole)?;
    let mut at = 0;
    for n in 1..=cuts {
        let cut = data.len() * n / cuts;
        full.vt_write(&data[at..cut]);
        at = cut;
        let started = Instant::now();
        let bytes = redraw(&full)?;
        worst = worst.max(started.elapsed().as_secs_f64() * 1000.0);
        biggest = biggest.max(bytes.len());
        let mut client = screen(cols, rows)?;
        client.vt_write(&bytes);
        let (a, b) = (view(&full)?, view(&client)?);
        if a == b { same += 1 } else if notes.len() < 3 {
            notes.push(format!("cut {cut}: text {} style/modes {} | host {} | client {}", a.0 == b.0, a.1 == b.1, a.2, b.2));
            if env::var("DUMP").is_ok() { fs::write(format!("{file}.host"), &a.1)?; fs::write(format!("{file}.client"), &b.1)?; }
        }
        // The same after both change their width, so soft-wrapped lines must still be known as such.
        let (mut x, mut y) = (restored(&saved(&full)?)?, restored(&saved(&client)?)?);
        for cols in [cols / 2, cols + 20] { x.resize(cols, rows, 8, 16)?; y.resize(cols, rows, 8, 16)?; }
        if view(&x)?.0 == view(&y)?.0 { resized += 1 }
        client.vt_write(&data[cut..]);
        let last = view(&client)?;
        if last == end { after += 1 } else if notes.len() < 1 {
            notes.push(format!("end after cut {cut}: text {} style/modes {} | host {} | client {}", last.0 == end.0, last.1 == end.1, end.2, last.2));
            if env::var("DUMP").is_ok() { fs::write(format!("{file}.host"), &end.1)?; fs::write(format!("{file}.client"), &last.1)?; }
        }
        let mut copy = restored(&saved(&full)?)?;
        let equal = view(&copy)? == a;
        copy.vt_write(&data[cut..]);
        if equal && view(&copy)? == end { native += 1 }
    }
    println!("{}: {} bytes; redraw same {same}/{cuts}, same after a resize {resized}/{cuts}, same at the end {after}/{cuts}; own snapshot {native}/{cuts}; redraw at most {worst:.1} ms, {} KB",
             file.rsplit('/').next().unwrap(), data.len(), biggest / 1024);
    for n in notes { println!("   {n}") }
    Ok(())
}

fn cost(file: &str, count: usize) -> R<()> {
    let data = fs::read(file)?;
    let rss = || { let mut u: libc::rusage = unsafe { std::mem::zeroed() }; unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut u) }; u.ru_maxrss as f64 / 1e6 };
    let before = rss();
    let started = Instant::now();
    let mut all = Vec::new();
    let mut fed = 0;
    for _ in 0..count { let mut t = screen(120, 40)?; while fed < data.len() * (all.len() + 1) { t.vt_write(&data); fed += data.len(); } all.push(t); }
    let took = started.elapsed().as_secs_f64();
    let m = all[0].memory_usage()?;
    let first = m.primary.resident_bytes;
    all[0].compress(CompressionMode::Full)?;
    println!("{count} screens: {:.0} MB/s parsed, {:.2} MB more memory each, first screen {} KB, {} KB when compressed, {} rows",
             fed as f64 / 1e6 / took, (rss() - before) / count as f64, first / 1024, all[0].memory_usage()?.primary.resident_bytes / 1024, all[0].total_rows()?);
    Ok(())
}

fn nonblocking(fd: RawFd) { unsafe { let f = libc::fcntl(fd, libc::F_GETFL); libc::fcntl(fd, libc::F_SETFL, f | libc::O_NONBLOCK); } }
fn keep_on_exec(fd: RawFd, keep: bool) { unsafe { libc::fcntl(fd, libc::F_SETFD, if keep { 0 } else { libc::FD_CLOEXEC }); } }
static UPGRADE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
extern "C" fn upgrade(_: i32) { UPGRADE.store(true, std::sync::atomic::Ordering::SeqCst); }

struct Client { io: UnixStream, input: Vec<u8>, output: Vec<u8>, attached: bool, waiting: bool }

fn spawn(cols: u16, rows: u16, command: &[String]) -> R<(RawFd, i32)> {
    let size = libc::winsize { ws_row: rows, ws_col: cols, ws_xpixel: 0, ws_ypixel: 0 };
    let args: Vec<CString> = command.iter().map(|a| CString::new(a.as_str()).unwrap()).collect();
    let mut pointers: Vec<_> = args.iter().map(|a| a.as_ptr()).collect();
    pointers.push(std::ptr::null());
    let mut master = 0;
    let pid = unsafe { libc::forkpty(&mut master, std::ptr::null_mut(), std::ptr::null_mut(), &size as *const _ as *mut _) };
    if pid == 0 { unsafe { libc::execvp(pointers[0], pointers.as_ptr()); libc::_exit(127) } }
    if pid < 0 { return Err("forkpty".into()) }
    Ok((master, pid))
}

fn host(path: &str, mut t: Terminal<'static>, pty: RawFd, pid: i32, listener: UnixListener, old: Vec<UnixStream>) -> R<()> {
    t.register_effects(Answers::default())?.with_on_pty_write()?;
    unsafe { libc::signal(libc::SIGUSR1, upgrade as *const () as usize); libc::signal(libc::SIGPIPE, libc::SIG_IGN); }
    nonblocking(pty);
    listener.set_nonblocking(true)?;
    let mut clients: Vec<Client> = old.into_iter().map(|io| Client { io, input: vec![], output: vec![], attached: true, waiting: false }).collect();
    let (mut keys, mut buffer) = (Vec::<u8>::new(), vec![0u8; 65536]);
    loop {
        if UPGRADE.swap(false, std::sync::atomic::Ordering::SeqCst) && clients.iter().all(|c| c.output.is_empty()) {
            let state = format!("{path}.state");
            fs::write(&state, saved(&t)?)?;
            for fd in [pty, listener.as_raw_fd()].into_iter().chain(clients.iter().map(|c| c.io.as_raw_fd())) { keep_on_exec(fd, true); }
            let fds: Vec<String> = clients.iter().filter(|c| c.attached).map(|c| c.io.as_raw_fd().to_string()).collect();
            let exe = env::var("NEXT").unwrap_or(env::current_exe()?.to_string_lossy().into());
            let args = [exe.as_str(), "resume", path, &pty.to_string(), &pid.to_string(), &listener.as_raw_fd().to_string(), &fds.join(",")].map(|a| CString::new(a).unwrap());
            let mut p: Vec<_> = args.iter().map(|a| a.as_ptr()).collect();
            p.push(std::ptr::null());
            unsafe { libc::execv(p[0], p.as_ptr()) };
            return Err(std::io::Error::last_os_error().into());
        }
        let mut polls = vec![libc::pollfd { fd: pty, events: libc::POLLIN | if keys.is_empty() { 0 } else { libc::POLLOUT }, revents: 0 },
                             libc::pollfd { fd: listener.as_raw_fd(), events: libc::POLLIN, revents: 0 }];
        polls.extend(clients.iter().map(|c| libc::pollfd { fd: c.io.as_raw_fd(), events: libc::POLLIN | if c.output.is_empty() { 0 } else { libc::POLLOUT }, revents: 0 }));
        if unsafe { libc::poll(polls.as_mut_ptr(), polls.len() as u32, -1) } < 0 { continue }
        if polls[0].revents & (libc::POLLIN | libc::POLLHUP) != 0 {
            let n = unsafe { libc::read(pty, buffer.as_mut_ptr().cast(), buffer.len()) };
            if n == 0 || (n < 0 && std::io::Error::last_os_error().raw_os_error() == Some(libc::EIO)) { break }
            if n > 0 {
                let bytes = &buffer[..n as usize];
                t.vt_write(bytes);
                let mut answer = std::mem::take(&mut t.effect_handler_mut::<Answers>()?.0);
                // An attached surface answers for itself, as with dtach.
                if clients.iter().any(|c| c.attached) { answer.clear() }
                keys.extend(answer);
                for c in clients.iter_mut().filter(|c| c.attached) { c.output.extend_from_slice(bytes); }
            }
        }
        for (i, poll) in polls[2..].iter().enumerate() {
            if poll.revents & (libc::POLLIN | libc::POLLHUP) != 0 {
                let mut chunk = [0u8; 8192];
                match clients[i].io.read(&mut chunk) {
                    Ok(0) => { clients[i].attached = false; clients[i].output.clear(); clients[i].input = vec![255; 1]; }
                    Ok(n) => clients[i].input.extend_from_slice(&chunk[..n]),
                    Err(_) => {}
                }
            }
        }
        clients.retain(|c| c.input != [255]);
        for c in clients.iter_mut() {
            while c.input.len() >= 10 {
                let p: Vec<u8> = c.input.drain(..10).collect();
                match p[0] {
                    0 => keys.extend_from_slice(&p[2..2 + (p[1] as usize).min(8)]),
                    // Clients say their size right after they attach: the screen waits for it, so that it is made for that size.
                    1 => c.waiting = true,
                    2 => c.attached = false,
                    3 | 4 => {
                        let n = |i| u16::from_ne_bytes([p[i], p[i + 1]]);
                        let w = libc::winsize { ws_row: n(2), ws_col: n(4), ws_xpixel: n(6), ws_ypixel: n(8) };
                        if w.ws_col > 0 && w.ws_row > 0 && (w.ws_col, w.ws_row) != (t.cols()?, t.rows()?) {
                            t.resize(w.ws_col, w.ws_row, 8, 16)?;
                            unsafe { libc::ioctl(pty, libc::TIOCSWINSZ, &w) };
                        }
                        if std::mem::take(&mut c.waiting) { c.output.extend(redraw(&t)?); c.attached = true }
                    }
                    _ => {}
                }
            }
            if !c.output.is_empty() && let Ok(n) = c.io.write(&c.output) { c.output.drain(..n); }
        }
        if !keys.is_empty() { let n = unsafe { libc::write(pty, keys.as_ptr().cast(), keys.len()) }; if n > 0 { keys.drain(..n as usize); } }
        if polls[1].revents & libc::POLLIN != 0 && let Ok((io, _)) = listener.accept() { io.set_nonblocking(true)?; clients.push(Client { io, input: vec![], output: vec![], attached: false, waiting: false }) }
    }
    let _ = fs::remove_file(path);
    unsafe { libc::waitpid(pid, std::ptr::null_mut(), 0) };
    Ok(())
}

fn main() -> R<()> {
    let a: Vec<String> = env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("fidelity") => for f in &a[4..] { fidelity(f, a[2].parse()?, a[3].parse()?)? },
        Some("cost") => cost(&a[2], a[3].parse()?)?,
        Some("host") => {
            let (cols, rows) = (a[3].parse()?, a[4].parse()?);
            let listener = UnixListener::bind(&a[2])?;
            let (pty, pid) = spawn(cols, rows, &a[5..])?;
            keep_on_exec(pty, false);
            host(&a[2], screen(cols, rows)?, pty, pid, listener, vec![])?
        }
        Some("resume") => {
            let started = Instant::now();
            let state = format!("{}.state", a[2]);
            let mut t = restored(&fs::read(&state)?)?;
            prepare(&mut t)?;
            fs::remove_file(state)?;
            let (pty, pid, l) = (a[3].parse()?, a[4].parse()?, a[5].parse()?);
            let old: Vec<UnixStream> = a[6].split(',').filter(|s| !s.is_empty()).map(|s| unsafe { UnixStream::from_raw_fd(s.parse().unwrap()) }).collect();
            eprintln!("resumed in {:.1} ms with {} clients", started.elapsed().as_secs_f64() * 1000.0, old.len());
            host(&a[2], t, pty, pid, unsafe { UnixListener::from_raw_fd(l) }, old)?
        }
        _ => return Err("fidelity COLS ROWS FILE… | cost FILE N | host SOCKET COLS ROWS COMMAND…".into()),
    }
    Ok(())
}
