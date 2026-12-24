//! Cuts recorded program output at 40 points. At each one a new view receives the host's redraw and is compared
//! with the host: at once, after both change their width, and after both receive the rest of the output.
//!
//!     cargo run --release --example fidelity -- [--without unwrap|below|modes|continuation] COLS ROWS FILE…
//!
//! Exit status 1 when a comparison differs. With --without, a part of the redraw is left out on purpose, and the
//! comparisons that need it should differ. Record programs with scripts/probes/session-host/record.py; a recording
//! can hold private text, so never commit one.
use meridian_host::screen::{Parts, Screen};
use std::{env, fs, process::ExitCode, time::Instant};

type R<T> = meridian_host::Result<T>;

fn view(s: &Screen) -> R<(String, Vec<u8>)> {
    Ok((s.text()?, s.fingerprint()?))
}

/// The number of the 40 cuts that were equal at once, after a resize and at the end.
fn file(path: &str, cols: u16, rows: u16, parts: Parts) -> R<[usize; 3]> {
    let data = fs::read(path)?;
    let cuts = 40;
    let mut whole = Screen::new(cols, rows)?;
    whole.write(&data);
    let end = view(&whole)?;
    let (mut host, mut at) = (Screen::new(cols, rows)?, 0);
    let (mut same, mut worst, mut biggest) = ([0; 3], 0f64, 0);
    let mut notes = Vec::new();
    for n in 1..=cuts {
        let cut = data.len() * n / cuts;
        host.write(&data[at..cut]);
        at = cut;
        let started = Instant::now();
        let bytes = host.redraw_with(parts)?;
        worst = worst.max(started.elapsed().as_secs_f64() * 1000.0);
        biggest = biggest.max(bytes.len());
        let mut client = Screen::new(cols, rows)?;
        client.write(&bytes);
        if view(&client)? == view(&host)? {
            same[0] += 1
        } else if notes.len() < 2 {
            notes.push(format!(
                "cut at byte {cut}: text equal {}",
                client.text()? == host.text()?
            ));
        }
        // Soft-wrapped lines must still be known as such after both change their width.
        let (mut x, mut y) = (Screen::load(&host.save()?)?, Screen::load(&client.save()?)?);
        for c in [cols / 2, cols + 20] {
            x.resize(c, rows)?;
            y.resize(c, rows)?;
        }
        if x.text()? == y.text()? {
            same[1] += 1
        }
        client.write(&data[cut..]);
        if view(&client)? == end {
            same[2] += 1
        }
    }
    let name = path.rsplit('/').next().unwrap_or(path);
    println!(
        "{name}: {} bytes; same at once {}/{cuts}, after a resize {}/{cuts}, at the end {}/{cuts}; redraw at most {worst:.1} ms, {} KB",
        data.len(),
        same[0],
        same[1],
        same[2],
        biggest / 1024
    );
    for note in notes {
        println!("   {note}");
    }
    Ok(same)
}

fn main() -> R<ExitCode> {
    let mut args: Vec<String> = env::args().skip(1).collect();
    let mut parts = Parts::ALL;
    if args.first().map(String::as_str) == Some("--without") {
        match args.get(1).map(String::as_str) {
            Some("unwrap") => parts.unwrap = false,
            Some("below") => parts.below = false,
            Some("modes") => parts.modes = false,
            Some("continuation") => parts.continuation = false,
            other => return Err(format!("unknown part {other:?}").into()),
        }
        args.drain(..2);
    }
    if args.len() < 3 {
        return Err("usage: fidelity [--without PART] COLS ROWS FILE…".into());
    }
    let (cols, rows) = (args[0].parse()?, args[1].parse()?);
    let mut all = true;
    for path in &args[2..] {
        all &= file(path, cols, rows, parts)?.iter().all(|&n| n == 40);
    }
    println!("{}", if all { "all equal" } else { "some differ" });
    Ok(if all {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}
