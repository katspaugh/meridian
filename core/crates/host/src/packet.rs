//! dtach's packets: one type byte, one length byte, then eight bytes of input or a `struct winsize`.
pub const SIZE: usize = 10;
/// The protocol this host speaks, said in the answer to a hello.
pub const PROTOCOL: u32 = 1;
pub const HELLO_ANSWER: &[u8] = b"meridian-host 1\n";

pub const INPUT: u8 = 0;
pub const ATTACH: u8 = 1;
pub const DETACH: u8 = 2;
pub const WINCH: u8 = 3;
pub const REDRAW: u8 = 4;
/// Not dtach's: a connection that is not attached asks whether this is a meridian-host. dtach ignores it.
pub const HELLO: u8 = 16;
/// Not dtach's: up to eight bytes of the path of a binary to replace this host with.
pub const REPLACE_PATH: u8 = 17;
/// Not dtach's: replace this host with the binary whose path came before.
pub const REPLACE_NOW: u8 = 18;

/// dtach's redraw methods, sent as the length of a redraw packet.
pub const REDRAW_WINCH: u8 = 3;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Size {
    pub cols: u16,
    pub rows: u16,
    pub xpixel: u16,
    pub ypixel: u16,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Packet<'a> {
    Input(&'a [u8]),
    Attach,
    Detach,
    Winch(Size),
    Redraw(Size),
    Hello,
    ReplacePath(&'a [u8]),
    ReplaceNow,
    Other,
}

pub fn parse(p: &[u8]) -> Packet<'_> {
    let n = |i: usize| u16::from_ne_bytes([p[i], p[i + 1]]);
    // struct winsize { ws_row, ws_col, ws_xpixel, ws_ypixel }
    let size = || Size {
        rows: n(2),
        cols: n(4),
        xpixel: n(6),
        ypixel: n(8),
    };
    match p[0] {
        INPUT => Packet::Input(&p[2..2 + (p[1] as usize).min(8)]),
        ATTACH => Packet::Attach,
        DETACH => Packet::Detach,
        WINCH => Packet::Winch(size()),
        REDRAW => Packet::Redraw(size()),
        HELLO => Packet::Hello,
        REPLACE_PATH => Packet::ReplacePath(&p[2..2 + (p[1] as usize).min(8)]),
        REPLACE_NOW => Packet::ReplaceNow,
        _ => Packet::Other,
    }
}

pub fn simple(kind: u8) -> [u8; SIZE] {
    let mut p = [0; SIZE];
    p[0] = kind;
    p
}

pub fn size(kind: u8, length: u8, s: Size) -> [u8; SIZE] {
    let mut p = simple(kind);
    p[1] = length;
    for (i, v) in [s.rows, s.cols, s.xpixel, s.ypixel].into_iter().enumerate() {
        p[2 + 2 * i..4 + 2 * i].copy_from_slice(&v.to_ne_bytes());
    }
    p
}

/// Input as packets of at most eight bytes.
pub fn input(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len().div_ceil(8) * SIZE);
    for chunk in bytes.chunks(8) {
        let mut p = simple(INPUT);
        p[1] = chunk.len() as u8;
        p[2..2 + chunk.len()].copy_from_slice(chunk);
        out.extend_from_slice(&p);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip() {
        let s = Size {
            cols: 120,
            rows: 40,
            xpixel: 960,
            ypixel: 640,
        };
        assert_eq!(parse(&size(WINCH, 0, s)), Packet::Winch(s));
        assert_eq!(parse(&size(REDRAW, REDRAW_WINCH, s)), Packet::Redraw(s));
        let typed = input(b"0123456789");
        assert_eq!(typed.len(), 20);
        assert_eq!(parse(&typed[..10]), Packet::Input(b"01234567"));
        assert_eq!(parse(&typed[10..]), Packet::Input(b"89"));
        assert_eq!(parse(&simple(HELLO)), Packet::Hello);
        assert_eq!(parse(&simple(99)), Packet::Other);
    }
}
