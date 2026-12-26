//! Texts read as Python's `re`, `str` and `json` read and write them: what the previous version stored must compare
//! equal.

use std::fs;

use regex::Regex;

/// Bigger numbers are ignored wherever one is parsed: the app reads them as Swift Ints, and no plan has that many
/// tasks or fix rounds.
pub const MAX_NUMBER: i64 = 9999;

macro_rules! patterns {
    ($($(#[$about:meta])* $name:ident = $pattern:expr;)*) => {
        $($(#[$about])* pub static $name: std::sync::LazyLock<regex::Regex> =
            std::sync::LazyLock::new(|| $crate::text::pattern($pattern));)*
    };
}
pub(crate) use patterns;

patterns! {
    ISO_TIME = r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(?:Z|([+-])(\d{2}):?(\d{2}))?$";
    DATE = r"^\d{4}-\d{2}-\d{2}-";
}

/// A pattern with Python's idea of a space. Only ASCII digits count.
pub fn pattern(pattern: &str) -> Regex {
    let pattern = pattern
        .replace(r"\s", r"[\s\x1c-\x1f]")
        .replace(r"\S", r"[^\s\x1c-\x1f]")
        .replace(r"\d", "[0-9]");
    Regex::new(&pattern).expect("a valid pattern")
}

/// The digits as a number from `least` to `MAX_NUMBER`.
pub fn number(digits: &str, least: i64) -> Option<i64> {
    let number = digits.parse().ok()?;
    (least..=MAX_NUMBER).contains(&number).then_some(number)
}

/// The name of a run after its document's file.
pub fn slug(path: &str) -> &str {
    let name = path.rsplit('/').next().unwrap_or(path);
    let name = name.strip_suffix(".md").unwrap_or(name);
    let name = DATE.find(name).map_or(name, |date| &name[date.end()..]);
    name.strip_suffix("-design").unwrap_or(name)
}

/// A text file, with every line end as `\n`. None when it cannot be read or is not UTF-8.
pub fn read(path: &str) -> Option<String> {
    let text = String::from_utf8(fs::read(path).ok()?).ok()?;
    Some(match text.contains('\r') {
        true => text.replace("\r\n", "\n").replace('\r', "\n"),
        false => text,
    })
}

/// An ISO time such as 2026-11-10T05:41:25Z as epoch seconds, 0 when it cannot be parsed.
pub fn timestamp(text: &str) -> f64 {
    moment(text).unwrap_or(0.0)
}

fn moment(text: &str) -> Option<f64> {
    let found = ISO_TIME.captures(meridian_rules::unicode::strip(text))?;
    let part = |group: usize| found.get(group).map_or("0", |part| part.as_str());
    let number = |group: usize| part(group).parse::<i64>().ok();
    let (year, month, day) = (number(1)?, number(2)?, number(3)?);
    let (hour, minute, second) = (number(4)?, number(5)?, number(6)?);
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        2 => 28 + i64::from(leap),
        4 | 6 | 9 | 11 => 30,
        1..=12 => 31,
        _ => return None,
    };
    let offset = number(9)? * 3600 + number(10)? * 60;
    if year < 1
        || !(1..=days).contains(&day)
        || hour > 23
        || minute > 59
        || second > 59
        || offset >= 86400
    {
        return None;
    }
    // Days since 1970-01-01, with years that start in March.
    let (year, month) = match month {
        1 | 2 => (year - 1, month + 9),
        _ => (year, month - 3),
    };
    let days =
        365 * year + year / 4 - year / 100 + year / 400 + (153 * month + 2) / 5 + day - 1 - 719_468;
    let offset = if part(8) == "-" { -offset } else { offset };
    let whole = days * 86400 + hour * 3600 + minute * 60 + second - offset;
    Some(whole as f64 + format!("0.{}", part(7)).parse::<f64>().ok()?)
}

/// `json.dumps(text)`: a scan's signature is compared as text with one that the previous version may have stored.
pub fn quoted(text: &str) -> String {
    let mut quoted = String::new();
    for c in serde_json::Value::from(text).to_string().chars() {
        match c.is_ascii() {
            true => quoted.push(c),
            false => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    quoted += &format!("\\u{unit:04x}");
                }
            }
        }
    }
    quoted
}

/// `round(value, 2)`: to the nearest, and to the even digit from the middle.
pub fn cents(value: f64) -> f64 {
    format!("{value:.2}").parse().unwrap_or(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times_in_several_forms() {
        for (text, time) in [
            ("2026-11-10T05:41:25Z", 1794289285.0),
            ("2026-11-10T06:41:25+01:00", 1794289285.0),
            ("2026-11-10 04:11:25-0130", 1794289285.0),
            (" 2026-11-10T05:41:25.5\n", 1794289285.5),
            ("1970-01-01T00:00:00Z", 0.0),
            ("2024-02-29T00:00:00Z", 1709164800.0),
            ("2000-03-01T00:00:00Z", 951868800.0),
            ("0001-01-01T00:00:00Z", -62135596800.0),
            ("2026-02-29T00:00:00Z", 0.0),
            ("2026-13-01T00:00:00Z", 0.0),
            ("2026-01-01T24:00:00Z", 0.0),
            ("2026-01-01T00:00:00+24:00", 0.0),
            ("not a time", 0.0),
            ("", 0.0),
        ] {
            assert_eq!(timestamp(text), time, "{text}");
        }
    }

    #[test]
    fn numbers_round_and_texts_are_quoted_as_in_python() {
        for (value, rounded) in [
            (0.125, 0.12),
            (0.375, 0.38),
            (2.675, 2.67),
            (2.0 / 3.0, 0.67),
        ] {
            assert_eq!(cents(value), rounded, "{value}");
        }
        assert_eq!(
            quoted("a\"é😀\n\u{7f}"),
            "\"a\\\"\\u00e9\\ud83d\\ude00\\n\u{7f}\""
        );
        assert_eq!(number(&"9".repeat(4000), 1), None);
        assert_eq!(
            (number("0", 1), number("0", 0), number("0012", 1)),
            (None, Some(0), Some(12))
        );
    }
}
