//! A new view that receives `redraw()` must show what the host shows: text, styles, modes and cursor.
use meridian_host::screen::Screen;

fn screen(cols: u16, rows: u16) -> Screen {
    Screen::new(cols, rows).expect("screen")
}

/// What a fresh view of the same size shows after it receives `a.redraw()`.
fn view_of(a: &Screen) -> Screen {
    let mut b = screen(a.cols(), a.rows());
    b.write(&a.redraw().expect("redraw"));
    b
}

fn assert_same(a: &Screen, b: &Screen) {
    assert_eq!(a.text().unwrap(), b.text().unwrap(), "text differs");
    assert_eq!(
        String::from_utf8_lossy(&a.fingerprint().unwrap()),
        String::from_utf8_lossy(&b.fingerprint().unwrap()),
        "styles, modes or cursor differ"
    );
}

#[test]
fn restores_text_styles_modes_and_cursor() {
    let mut a = screen(80, 24);
    a.write(b"plain line\r\n\x1b[1;31mbold red\x1b[0m \x1b[38;2;10;200;30mtrue colour\x1b[0m\r\n");
    a.write("Кириллица 中文 ✓\r\n".as_bytes());
    a.write(b"\x1b[?1000h\x1b[?1006h\x1b[?2004h\x1b[?25l\x1b[4 q\x1b]8;;https://example.com\x07link\x1b]8;;\x07");
    a.write(b"\x1b[6;10Hcursor here\x1b[7m");
    let b = view_of(&a);
    assert_same(&a, &b);
    assert!(b.text().unwrap().contains("Кириллица 中文 ✓"));
}

#[test]
fn restores_the_primary_screen_below_a_full_screen_program() {
    let mut a = screen(80, 24);
    // The shell below sets its own Kitty keyboard flags, then a full-screen program sets others.
    a.write(b"$ ls\r\nfile-one  file-two\r\n\x1b[>1u$ vim\r\n");
    a.write(b"\x1b[?1049h\x1b[>5u\x1b[2J\x1b[H\x1b[44m~ editor ~\x1b[0m\x1b[10;5H");
    let mut b = view_of(&a);
    assert_same(&a, &b);
    let leave = b"\x1b[<u\x1b[?1049l";
    a.write(leave);
    b.write(leave);
    assert_same(&a, &b);
    assert!(b.text().unwrap().contains("file-one  file-two"));
}

#[test]
fn wrapped_lines_stay_whole_after_a_resize() {
    let mut a = screen(120, 40);
    let line: String = (0..300)
        .map(|i| char::from(b'a' + (i % 26) as u8))
        .collect();
    a.write(format!("{line}\r\nnext\r\n").as_bytes());
    let mut b = view_of(&a);
    assert_same(&a, &b);
    for cols in [60, 140] {
        a.resize(cols, 40).unwrap();
        b.resize(cols, 40).unwrap();
        assert_eq!(
            a.text().unwrap(),
            b.text().unwrap(),
            "after a resize to {cols}"
        );
    }
    assert!(b.text().unwrap().contains(&line[..140]));
}

#[test]
fn continues_an_unfinished_sequence() {
    let cuts: [(&[u8], &[u8]); 3] = [
        (b"before \x1b[3", b"1mred\x1b[0m after"),
        (b"before \x1b]2;a ti", b"tle\x07 after"),
        (b"before \xd0", b"\x96 after"),
    ];
    for (head, tail) in cuts {
        let mut a = screen(80, 24);
        a.write(head);
        let mut b = view_of(&a);
        a.write(tail);
        b.write(tail);
        assert_same(&a, &b);
    }
}

#[test]
fn save_and_load_round_trip() {
    let mut a = screen(100, 30);
    for n in 0..500 {
        a.write(format!("\x1b[3{}mline {n}\x1b[0m\r\n", n % 8).as_bytes());
    }
    a.write(b"\x1b[?2004h\x1b[5;5H");
    let b = Screen::load(&a.save().unwrap()).unwrap();
    assert_same(&a, &b);
    assert_eq!((b.cols(), b.rows()), (100, 30));
}

#[test]
fn a_snapshot_that_cannot_be_read_is_an_error() {
    assert!(Screen::load(b"not a snapshot").is_err());
    let mut a = screen(80, 24);
    a.write(b"some text\r\n");
    let saved = a.save().unwrap();
    assert!(Screen::load(&saved[..saved.len() / 2]).is_err());
    assert!(Screen::load(&[]).is_err());
}

#[test]
fn answers_queries() {
    let mut a = screen(80, 24);
    a.write(b"\x1b[c");
    assert!(
        !a.take_answers().is_empty(),
        "no answer to primary device attributes"
    );
    a.write(b"\x1b[5;7H\x1b[6n");
    assert_eq!(a.take_answers(), b"\x1b[5;7R");
    assert!(a.take_answers().is_empty());
    let mut b = screen(80, 24);
    b.write(&a.redraw().unwrap());
    assert!(b.take_answers().is_empty(), "redraw() holds a query");
}

#[test]
fn scrollback_is_limited() {
    let mut a = screen(120, 40);
    let line = format!("{}\r\n", "x".repeat(118));
    let chunk = line.repeat(1000);
    let mut fed = 0;
    while fed < 50 << 20 {
        a.write(chunk.as_bytes());
        fed += chunk.len();
    }
    let memory = a.memory().unwrap();
    assert!(memory < 12 << 20, "{memory} bytes after 50 MB");
}

#[test]
fn compressing_keeps_the_text() {
    let mut a = screen(120, 40);
    for n in 0..20_000 {
        a.write(format!("line {n} of some repeated scrollback text\r\n").as_bytes());
    }
    let (text, before) = (a.text().unwrap(), a.memory().unwrap());
    let mut steps = 0;
    while a.compress_step() {
        steps += 1;
        assert!(steps < 100_000, "compression never finishes");
    }
    let after = a.memory().unwrap();
    assert!(
        after < before / 2,
        "compression saved too little: {before} to {after} bytes"
    );
    // Reading compressed history restores it.
    assert_eq!(a.text().unwrap(), text);
}
