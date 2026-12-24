//! A screen at its scrollback limit: how long a redraw takes, how large it is and how much memory it needs, plain,
//! after compression and on the alternate screen.
//!
//!     cargo run --release --example large [MEGABYTES_OF_OUTPUT]
use meridian_host::screen::Screen;
use std::time::Instant;

type R<T> = meridian_host::Result<T>;

fn rss_mb() -> f64 {
    let mut info: libc::mach_task_basic_info = unsafe { std::mem::zeroed() };
    let mut count = (size_of::<libc::mach_task_basic_info>() / size_of::<libc::natural_t>()) as u32;
    #[allow(deprecated)]
    let task = unsafe { libc::mach_task_self() };
    unsafe {
        libc::task_info(
            task,
            libc::MACH_TASK_BASIC_INFO,
            (&raw mut info).cast(),
            &mut count,
        )
    };
    info.resident_size as f64 / 1e6
}

fn measure(label: &str, s: &Screen) -> R<()> {
    let before = rss_mb();
    let started = Instant::now();
    let bytes = s.redraw()?;
    let took = started.elapsed().as_secs_f64() * 1000.0;
    let peak = rss_mb();
    let started = Instant::now();
    let mut view = Screen::new(s.cols(), s.rows())?;
    view.write(&bytes);
    let parsed = started.elapsed().as_secs_f64() * 1000.0;
    let same = view.text()? == s.text()?;
    println!(
        "{label}: redraw {took:.0} ms, {:.1} MB; a view parses it in {parsed:.0} ms; same text {same}; screen {:.1} MB; process {before:.0} MB, {peak:.0} MB during the redraw",
        bytes.len() as f64 / 1e6,
        s.memory()? as f64 / 1e6
    );
    Ok(())
}

fn main() -> R<()> {
    let megabytes: usize = std::env::args()
        .nth(1)
        .map(|a| a.parse())
        .transpose()?
        .unwrap_or(30);
    let mut s = Screen::new(200, 50)?;
    let mut fed = 0;
    let mut n = 0u64;
    let started = Instant::now();
    while fed < megabytes << 20 {
        let line = format!(
            "\x1b[3{}m{n:>8}\x1b[0m \x1b[1mbold\x1b[0m \x1b[38;2;{};{};90mcolour\x1b[0m {} Кириллица 中文\r\n",
            n % 8,
            n % 256,
            (n * 7) % 256,
            "text ".repeat((n % 30) as usize)
        );
        s.write(line.as_bytes());
        fed += line.len();
        n += 1;
    }
    println!(
        "{megabytes} MB of output, {n} lines, parsed in {:.0} ms; process {:.0} MB",
        started.elapsed().as_secs_f64() * 1000.0,
        rss_mb()
    );
    measure("plain", &s)?;
    while s.compress_step() {}
    println!(
        "compressed: screen {:.1} MB, process {:.0} MB",
        s.memory()? as f64 / 1e6,
        rss_mb()
    );
    measure("after compression", &s)?;
    while s.compress_step() {}
    s.write(b"\x1b[?1049h\x1b[2J\x1b[Hfull-screen program\r\n");
    measure("alternate screen", &s)?;
    Ok(())
}
