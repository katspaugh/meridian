//! Python's `re`, as version 3.9 reads and matches a text pattern: the owner's rules were written for it.
//!
//! The `regex` crate reads several forms differently (`$`, `\w`, `[a&&b]`, `{,3}`) and has no look-around, no
//! back-references and no conditions. A pattern is parsed here by the steps of Python's own parser, so what it refuses
//! is refused with the same words, and is matched by backtracking, as Python does. Only `\N{NAME}` is not supported:
//! it needs the name of every character.
//!
//! Text is a list of characters, and only whether it matches is known, never where.

mod matcher;
mod parser;

use std::time::Instant;

pub use matcher::Late;
use matcher::Program;

/// Flags, as in `(?i)`.
const IGNORECASE: u8 = 1;
const MULTILINE: u8 = 2;
const DOTALL: u8 = 4;
const VERBOSE: u8 = 8;
const ASCII: u8 = 16;
const UNICODE: u8 = 32;
const TEMPLATE: u8 = 64;

pub struct Regex(Program);

impl Regex {
    /// The error is Python's message.
    pub fn new(pattern: &str) -> Result<Regex, String> {
        Regex::with_flags(pattern, 0)
    }

    /// With `re.S`: a dot also matches a line end.
    pub fn dot_all(pattern: &str) -> Result<Regex, String> {
        Regex::with_flags(pattern, DOTALL)
    }

    fn with_flags(pattern: &str, flags: u8) -> Result<Regex, String> {
        let pattern: Vec<char> = pattern.chars().collect();
        Ok(Regex(Program::new(&parser::parse(&pattern, flags)?)?))
    }

    /// `re.search(pattern, text) is not None`, unless it takes until `end`.
    pub fn search(&self, text: &[char], end: Instant) -> Result<bool, Late> {
        for start in 0..=text.len() {
            if self.0.run(text, start, false, end)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `re.fullmatch(pattern, text) is not None`, unless it takes until `end`.
    pub fn matches_all(&self, text: &[char], end: Instant) -> Result<bool, Late> {
        self.0.run(text, 0, true, end)
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    fn found(pattern: &str, text: &str) -> bool {
        let text: Vec<char> = text.chars().collect();
        let end = Instant::now() + Duration::from_secs(20);
        let regex = Regex::new(pattern).unwrap_or_else(|error| panic!("{pattern}: {error}"));
        regex.search(&text, end).expect("in time")
    }

    #[test]
    fn what_other_engines_lack_or_read_differently() {
        for (pattern, yes, no) in [
            (
                r"git push(?!.*--dry-run)",
                "git push origin",
                "git push --dry-run",
            ),
            (r"(?<!no-)verify", "--verify", "--no-verify"),
            (r"(\w+) \1\b", "the the", "the then"),
            (r"(?P<q>['\x22])rm(?P=q)", "'rm'", "'rm\""),
            (r"^(<)?a(?(1)>|$)", "<a>", "<a"),
            (r"^a{,2}$", "aa\n", "aaa"),
            (r"^a{,x}$", "a{,x}", "a"),
            (r"^[]a]$", "]", "b"),
            (r"^[a&&b]$", "&", "c"),
            (r"^\w+\Z", "h\u{e9}", "h\u{e9}\n"),
            (r"(?i)\u0130", "i", "j"),
            (r"^(?:(?i:a)b)$", "Ab", "AB"),
            (r"(?x) a b # c", "ab", "a b"),
            (r"^(?:a|ab)(?:c|bcd)$", "abcd", "abc d"),
            (r"^(a*)*b$", "aab", "aac"),
            (r"^(?:a?){3}?b", "aab", "aaaab"),
        ] {
            assert!(found(pattern, yes), "{pattern} in {yes}");
            assert!(!found(pattern, no), "{pattern} in {no}");
        }
    }

    #[test]
    fn a_pattern_that_cannot_be_read_says_what_python_says() {
        for (pattern, expected) in [
            ("(", "missing ), unterminated subpattern at position 0"),
            ("a**", "multiple repeat at position 2"),
            ("[b-a]", "bad character range b-a at position 1"),
            (r"\q", r"bad escape \q at position 0"),
            ("(?<=a+)b", "look-behind requires fixed-width pattern"),
            (r"\", "bad escape (end of pattern) at position 0"),
            ("(?u)(?a))", "ASCII and UNICODE flags are incompatible"),
            (
                "(?-x:(?x)a)",
                "(?x) is for the whole pattern and cannot be inside (?-x:...)",
            ),
            (
                r"\N{EM DASH}",
                r"character names such as \N{EM DASH} are not supported, use \uXXXX at position 0",
            ),
        ] {
            assert_eq!(
                Regex::new(pattern).err().as_deref(),
                Some(expected),
                "{pattern}"
            );
        }
    }

    #[test]
    fn a_runaway_pattern_ends_in_time() {
        let text: Vec<char> = ("a".repeat(60) + "!").chars().collect();
        let start = Instant::now();
        let regex = Regex::new("(a+)+$").unwrap();
        assert!(
            regex
                .search(&text, start + Duration::from_millis(100))
                .is_err()
        );
        assert!(start.elapsed() < Duration::from_secs(5));
    }
}
