//! Whether a view shows what the program printed: feeds PROGRAM_OUTPUT to one screen and VIEW_BYTES (what a view
//! received from the host) to another of the same size, and compares text, styles, modes and cursor.
//!
//!     cargo run --release --example compare -- COLS ROWS PROGRAM_OUTPUT VIEW_BYTES
use meridian_host::screen::Screen;
use std::{env, fs, process::ExitCode};

fn main() -> meridian_host::Result<ExitCode> {
    let a: Vec<String> = env::args().skip(1).collect();
    if a.len() != 4 {
        return Err("usage: compare COLS ROWS PROGRAM_OUTPUT VIEW_BYTES".into());
    }
    let (cols, rows) = (a[0].parse()?, a[1].parse()?);
    let mut program = Screen::new(cols, rows)?;
    program.write(&fs::read(&a[2])?);
    let mut view = Screen::new(cols, rows)?;
    view.write(&fs::read(&a[3])?);
    let text = program.text()? == view.text()?;
    let all = program.fingerprint()? == view.fingerprint()?;
    let lines = program.text()?.lines().count();
    println!(
        "text equal {text}, styles, modes and cursor equal {all}; {lines} lines with scrollback"
    );
    if !text {
        let (p, v) = (program.text()?, view.text()?);
        if let Some((n, (x, y))) = p
            .lines()
            .zip(v.lines())
            .enumerate()
            .find(|(_, (x, y))| x != y)
        {
            println!("first difference at line {n}:\n  program {x:?}\n  view    {y:?}");
        }
    }
    Ok(if text && all {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}
