//! The terminal screen the host keeps for its program. This is the only file that names `libghostty_vt`.
use crate::Result;
use libghostty_vt::{
    Terminal, effect,
    fmt::{Extras, Format, Formatter},
    screen::Screen as Which,
    snapshot::Decoder,
    terminal::{CompressionMode, CompressionResult},
};

/// Scrollback kept for each terminal.
pub const SCROLLBACK_BYTES: usize = 10 << 20;
/// An unfinished sequence at the end of the output is kept up to this size, so a redraw can continue it.
const CONTINUATION_BYTES: usize = 1 << 20;

/// Cell size used for pixel sizes when a view does not say: only image protocols and size reports use it.
const CELL: (u32, u32) = (8, 16);

#[derive(Default)]
struct Answers(Vec<u8>);

impl effect::OnPtyWrite for Answers {
    fn on_pty_write<'t>(&mut self, _: &'t Terminal<'_>, data: &'t [u8]) {
        self.0.extend_from_slice(data);
    }
}

/// The parts of a redraw. All are needed; leaving one out is for tests that show it.
#[derive(Clone, Copy, Debug)]
pub struct Parts {
    /// Wrapped lines written whole instead of cut at the width.
    pub unwrap: bool,
    /// The primary screen below a full-screen program.
    pub below: bool,
    /// Terminal modes: mouse reporting, bracketed paste, cursor keys and the others.
    pub modes: bool,
    /// The unfinished sequence at the end of the output.
    pub continuation: bool,
}

impl Parts {
    pub const ALL: Parts = Parts {
        unwrap: true,
        below: true,
        modes: true,
        continuation: true,
    };
}

pub struct Screen {
    terminal: Terminal<'static>,
}

impl Screen {
    pub fn new(cols: u16, rows: u16) -> Result<Screen> {
        Screen::prepared(Terminal::new(cols.max(1), rows.max(1))?)
    }

    fn prepared(mut terminal: Terminal<'static>) -> Result<Screen> {
        terminal.set_continuation_max_bytes(CONTINUATION_BYTES)?;
        terminal.set_scrollback_max_bytes(Some(SCROLLBACK_BYTES))?;
        terminal
            .register_effects(Answers::default())?
            .with_on_pty_write()?;
        Ok(Screen { terminal })
    }

    /// Feed the program's output. Never fails: malformed input is the program's business.
    pub fn write(&mut self, bytes: &[u8]) {
        self.terminal.vt_write(bytes);
    }

    pub fn resize(&mut self, cols: u16, rows: u16) -> Result<()> {
        if (cols, rows) == (self.cols(), self.rows()) || cols == 0 || rows == 0 {
            return Ok(());
        }
        Ok(self.terminal.resize(cols, rows, CELL.0, CELL.1)?)
    }

    pub fn cols(&self) -> u16 {
        self.terminal.cols().unwrap_or(80)
    }

    pub fn rows(&self) -> u16 {
        self.terminal.rows().unwrap_or(24)
    }

    /// Answers to the program's terminal queries since the last call, to be written to the program.
    pub fn take_answers(&mut self) -> Vec<u8> {
        self.terminal
            .effect_handler_mut::<Answers>()
            .map(|a| std::mem::take(&mut a.0))
            .unwrap_or_default()
    }

    /// What a fresh view of the same size must receive to show this screen: scrollback, both screens, styles,
    /// modes, cursor and an unfinished sequence. Wrapped lines are written whole, so a view that changes its
    /// width later wraps them again itself. It holds no query.
    pub fn redraw(&self) -> Result<Vec<u8>> {
        self.redraw_with(Parts::ALL)
    }

    /// `redraw` with parts left out, to show that each part is needed.
    pub fn redraw_with(&self, parts: Parts) -> Result<Vec<u8>> {
        let mut out = Vec::new();
        if parts.below && self.terminal.active_screen()? == Which::Alternate {
            // The primary screen below a full-screen program, with its own Kitty keyboard flags.
            let mut below = Screen::load(&self.save()?)?;
            below.terminal.vt_write(b"\x18\x1b[?1049l");
            let extras = Extras::CURSOR
                | Extras::STYLE
                | Extras::KITTY_KEYBOARD
                | Extras::CHARSETS
                | Extras::PROTECTION
                | Extras::HYPERLINK;
            out.extend(format(&below.terminal, Format::Vt, extras, parts.unwrap)?);
            out.extend_from_slice(b"\x1b[?1049h\x1b[H\x1b[0m");
        }
        let extras = if parts.modes {
            Extras::ALL
        } else {
            Extras::ALL - Extras::MODES
        };
        out.extend(format(&self.terminal, Format::Vt, extras, parts.unwrap)?);
        if parts.continuation
            && let Some(rest) = self.terminal.continuation_alloc(None)?
        {
            out.extend_from_slice(&rest);
        }
        Ok(out)
    }

    /// The whole state in libghostty's own format, for a newer host of the same library version.
    pub fn save(&self) -> Result<Vec<u8>> {
        Ok(self
            .terminal
            .encode_snapshot_alloc(None)?
            .map(|b| b.to_vec())
            .ok_or("the screen cannot be saved")?)
    }

    pub fn load(bytes: &[u8]) -> Result<Screen> {
        if bytes.is_empty() {
            return Err("empty snapshot".into());
        }
        Screen::prepared(Decoder::new_buf(bytes)?.decode()?)
    }

    /// One bounded step of scrollback compression; true while more steps remain.
    pub fn compress_step(&mut self) -> bool {
        matches!(
            self.terminal.compress(CompressionMode::Incremental),
            Ok(CompressionResult::Pending)
        )
    }

    /// Bytes of memory the screen holds, compressed scrollback counted at its compressed size.
    pub fn memory(&self) -> Result<u64> {
        let usage = self.terminal.memory_usage()?;
        Ok(usage.primary.resident_bytes + usage.alternate.resident_bytes)
    }

    /// The text of the scrollback and the screen, one row per line.
    pub fn text(&self) -> Result<String> {
        Ok(
            String::from_utf8_lossy(&format(&self.terminal, Format::Plain, Extras::NONE, false)?)
                .into_owned(),
        )
    }

    /// Everything a view shows, for comparisons: text with styles and modes, and the cursor.
    pub fn fingerprint(&self) -> Result<Vec<u8>> {
        let t = &self.terminal;
        let mut out = format(t, Format::Vt, Extras::ALL, true)?;
        out.extend(
            format!(
                "\n{:?} cursor {},{} visible {} mouse {} rows {}",
                t.active_screen()?,
                t.cursor_x()?,
                t.cursor_y()?,
                t.is_cursor_visible()?,
                t.is_mouse_tracking()?,
                t.total_rows()?
            )
            .bytes(),
        );
        Ok(out)
    }
}

fn format(t: &Terminal, f: Format, extras: Extras, unwrap: bool) -> Result<Vec<u8>> {
    let mut x = Formatter::new(t)?;
    x.set_format(f)?
        .set_trim(false)?
        .set_unwrap(unwrap)?
        .set_extras(extras)?;
    Ok(x.format_alloc(None)?.to_vec())
}
