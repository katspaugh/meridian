//! What Python 3.9 knows about characters: Unicode 13. A character added since then is no letter and has no case, as
//! before, so that a rule goes on meaning what it meant.

use std::sync::LazyLock;

use regex_syntax::hir::{Class, HirKind};

type Ranges = Vec<(char, char)>;

fn ranges(class: &str) -> Ranges {
    match regex_syntax::parse(class).map(|hir| hir.into_kind()) {
        Ok(HirKind::Class(Class::Unicode(class))) => {
            class.iter().map(|r| (r.start(), r.end())).collect()
        }
        _ => unreachable!("{class} is a class of characters"),
    }
}

fn within(ranges: &Ranges, c: char) -> bool {
    let next = ranges.partition_point(|&(start, _)| start <= c);
    next > 0 && c <= ranges[next - 1].1
}

macro_rules! table {
    ($name:ident, $class:literal) => {
        static $name: LazyLock<Ranges> = LazyLock::new(|| ranges($class));
    };
}
table!(KNOWN, r"\p{Age=13.0}");
table!(ALPHANUMERIC, r"[[\p{L}\p{N}]&&\p{Age=13.0}]");
table!(DIGITS, r"[\p{Nd}&&\p{Age=13.0}]");
table!(NAME_START, r"[[\p{XID_Start}_]&&\p{Age=13.0}]");
table!(NAME, r"[\p{XID_Continue}&&\p{Age=13.0}]");

/// `\w`.
pub fn word(c: char) -> bool {
    match c.is_ascii() {
        true => c.is_ascii_alphanumeric() || c == '_',
        false => within(&ALPHANUMERIC, c),
    }
}

/// `str.isalpha`.
pub fn letter(c: char) -> bool {
    word(c) && !c.is_numeric() && c != '_'
}

/// `\d`.
pub fn digit(c: char) -> bool {
    match c.is_ascii() {
        true => c.is_ascii_digit(),
        false => within(&DIGITS, c),
    }
}

/// `\s`, and what `str.strip` removes.
pub fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.isidentifier`.
pub fn identifier(name: &str) -> bool {
    let mut letters = name.chars();
    letters.next().is_some_and(|c| within(&NAME_START, c)) && letters.all(|c| within(&NAME, c))
}

/// The first character of the lowercase, which is all that Python compares.
pub fn lower(c: char) -> char {
    match c.is_ascii() || within(&KNOWN, c) {
        true => c.to_lowercase().next().unwrap_or(c),
        false => c,
    }
}

/// The first character of the uppercase.
pub fn upper(c: char) -> char {
    match c.is_ascii() || within(&KNOWN, c) {
        true => c.to_uppercase().next().unwrap_or(c),
        false => c,
    }
}

pub fn strip(text: &str) -> &str {
    text.trim_matches(space)
}

pub fn strip_end(text: &str) -> &str {
    text.trim_end_matches(space)
}
