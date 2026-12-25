//! `sre_parse.py` of Python 3.9, step by step.

use std::collections::HashMap;

use super::{ASCII, DOTALL, IGNORECASE, MULTILINE, TEMPLATE, UNICODE, VERBOSE};
use crate::unicode;

/// How often a repeat without an end may run.
pub const FOREVER: u64 = u32::MAX as u64;
const NO_SUCH_GROUP: usize = 1 << 30;

/// A part of a pattern. Characters are numbers, because `\ud800` is none.
#[derive(Clone, Debug, PartialEq)]
pub enum Item {
    Literal(u32),
    NotLiteral(u32),
    Any,
    In {
        negate: bool,
        set: Vec<Member>,
    },
    At(At),
    Group(usize),
    Condition(usize, Vec<Item>, Vec<Item>),
    Look {
        behind: bool,
        negate: bool,
        body: Vec<Item>,
    },
    Repeat {
        min: u64,
        max: u64,
        greedy: bool,
        body: Vec<Item>,
    },
    Branch(Vec<Vec<Item>>),
    Sub {
        group: Option<usize>,
        add: u8,
        remove: u8,
        body: Vec<Item>,
    },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Member {
    Literal(u32),
    Range(u32, u32),
    Category(Category),
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Category {
    pub kind: char,
    pub negate: bool,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum At {
    Start,
    LineStart,
    End,
    LineEnd,
    TextEnd,
    Boundary,
    NoBoundary,
}

pub struct Parsed {
    pub items: Vec<Item>,
    pub flags: u8,
    /// The least and most characters each group takes. The first is the whole pattern.
    pub widths: Vec<Option<(u64, u64)>>,
}

enum Stop {
    Error(String),
    /// `(?x)` was found inside: everything is read again with it.
    Verbose,
}

type Result<T> = std::result::Result<T, Stop>;

/// One character, or a backslash and the one after it.
#[derive(Clone, Copy, PartialEq)]
struct Token(char, Option<char>);

impl Token {
    fn len(self) -> usize {
        1 + usize::from(self.1.is_some())
    }

    fn text(self) -> String {
        [Some(self.0), self.1].into_iter().flatten().collect()
    }

    /// The character, unless it is an escape.
    fn plain(self) -> Option<char> {
        self.1.is_none().then_some(self.0)
    }
}

struct Parser<'a> {
    pattern: &'a [char],
    index: usize,
    next: Option<Token>,
    flags: u8,
    names: HashMap<String, usize>,
    widths: Vec<Option<(u64, u64)>>,
    /// How many groups there were before the look-behind that is being read.
    behind: Option<usize>,
}

pub fn parse(pattern: &[char], flags: u8) -> std::result::Result<Parsed, String> {
    let read = match Parser::read(pattern, flags) {
        Err(Stop::Verbose) => Parser::read(pattern, flags | VERBOSE),
        read => read,
    };
    read.map_err(|stop| match stop {
        Stop::Error(message) => message,
        // Python fails with an error of its own here.
        Stop::Verbose => "(?x) is for the whole pattern and cannot be inside (?-x:...)".to_owned(),
    })
}

pub fn width(items: &[Item], groups: &[Option<(u64, u64)>]) -> (u64, u64) {
    let (mut least, mut most) = (0u64, 0u64);
    for item in items {
        let (low, high) = match item {
            Item::Literal(_) | Item::NotLiteral(_) | Item::Any | Item::In { .. } => (1, 1),
            Item::At(_) | Item::Look { .. } => (0, 0),
            Item::Group(group) => groups[*group].unwrap_or((0, 0)),
            Item::Condition(_, yes, no) => {
                let (yes, no) = (width(yes, groups), width(no, groups));
                (yes.0.min(no.0), yes.1.max(no.1))
            }
            Item::Repeat { min, max, body, .. } => {
                let (low, high) = width(body, groups);
                (low.saturating_mul(*min), high.saturating_mul(*max))
            }
            Item::Branch(branches) => branches
                .iter()
                .map(|branch| width(branch, groups))
                .fold((FOREVER - 1, 0), |all, one| {
                    (all.0.min(one.0), all.1.max(one.1))
                }),
            Item::Sub { body, .. } => width(body, groups),
        };
        least = least.saturating_add(low);
        most = most.saturating_add(high);
    }
    (least.min(FOREVER - 1), most.min(FOREVER))
}

fn flag(c: char) -> Option<u8> {
    Some(match c {
        'i' => IGNORECASE,
        'm' => MULTILINE,
        's' => DOTALL,
        'x' => VERBOSE,
        'a' => ASCII,
        'u' => UNICODE,
        't' => TEMPLATE,
        'L' => 0,
        _ => return None,
    })
}

fn category(c: char) -> Option<Category> {
    "dswDSW".contains(c).then(|| Category {
        kind: c.to_ascii_lowercase(),
        negate: c.is_ascii_uppercase(),
    })
}

/// A name as Python's `repr` shows it, but for characters that cannot be printed.
fn quoted(name: &str) -> String {
    let name = name.replace('\\', "\\\\");
    match name.contains('\'') && !name.contains('"') {
        true => format!("\"{name}\""),
        false => format!("'{}'", name.replace('\'', "\\'")),
    }
}

/// Whether two alternatives start alike. Python compares the parts of nested ones by identity.
fn same(a: &Item, b: &Item) -> bool {
    let plain = matches!(
        a,
        Item::Literal(_)
            | Item::NotLiteral(_)
            | Item::Any
            | Item::In { .. }
            | Item::At(_)
            | Item::Group(_)
    );
    plain && a == b
}

impl Parser<'_> {
    fn read(pattern: &[char], flags: u8) -> Result<Parsed> {
        let mut parser = Parser {
            pattern,
            index: 0,
            next: None,
            flags,
            names: HashMap::new(),
            widths: vec![None],
            behind: None,
        };
        parser.advance()?;
        let items = parser.alternatives(flags & VERBOSE != 0)?;
        if parser.next.is_some() {
            return Err(parser.error("unbalanced parenthesis", 0));
        }
        if parser.flags & ASCII == 0 {
            parser.flags |= UNICODE;
        } else if parser.flags & UNICODE != 0 {
            return Err(Stop::Error(
                "ASCII and UNICODE flags are incompatible".into(),
            ));
        }
        Ok(Parsed {
            items,
            flags: parser.flags,
            widths: parser.widths,
        })
    }

    fn advance(&mut self) -> Result<()> {
        self.next = match self.pattern.get(self.index) {
            None => None,
            Some('\\') => match self.pattern.get(self.index + 1) {
                Some(&c) => Some(Token('\\', Some(c))),
                None => {
                    let at = self.pattern.len() - 1;
                    let message = format!("bad escape (end of pattern) at position {at}");
                    return Err(Stop::Error(message));
                }
            },
            Some(&c) => Some(Token(c, None)),
        };
        self.index += self.next.map_or(0, Token::len);
        Ok(())
    }

    fn get(&mut self) -> Result<Option<Token>> {
        let token = self.next;
        self.advance()?;
        Ok(token)
    }

    /// The next character, unless it is an escape.
    fn peek(&self) -> Option<char> {
        self.next.and_then(Token::plain)
    }

    fn eat(&mut self, c: char) -> Result<bool> {
        let found = self.peek() == Some(c);
        if found {
            self.advance()?;
        }
        Ok(found)
    }

    /// Up to `limit` digits of this base.
    fn digits(&mut self, limit: usize, base: u32) -> Result<String> {
        let mut found = String::new();
        while found.len() < limit
            && let Some(c) = self.peek().filter(|c| c.is_digit(base))
        {
            found.push(c);
            self.advance()?;
        }
        Ok(found)
    }

    fn until(&mut self, end: char, name: &str) -> Result<String> {
        let mut found = String::new();
        loop {
            let token = self.get()?;
            let missing = found.is_empty();
            match token {
                None if missing => return Err(self.error(&format!("missing {name}"), 0)),
                None => {
                    let message = format!("missing {end}, unterminated name");
                    return Err(self.error(&message, found.chars().count()));
                }
                Some(token) if token.plain() == Some(end) => {
                    if missing {
                        return Err(self.error(&format!("missing {name}"), 1));
                    }
                    return Ok(found);
                }
                Some(token) => found += &token.text(),
            }
        }
    }

    fn tell(&self) -> usize {
        self.index - self.next.map_or(0, Token::len)
    }

    fn error(&self, message: &str, back: usize) -> Stop {
        let at = self.tell() as isize - back as isize;
        let mut message = format!("{message} at position {at}");
        if self.pattern.contains(&'\n') {
            let before = &self.pattern[..(at.max(0) as usize).min(self.pattern.len())];
            let line = before.iter().filter(|&&c| c == '\n').count() + 1;
            let start = before
                .iter()
                .rposition(|&c| c == '\n')
                .map_or(-1, |n| n as isize);
            message += &format!(" (line {line}, column {})", at - start);
        }
        Stop::Error(message)
    }

    /// The character of an escape that means the same in and out of a set, whose first token was read already.
    fn escaped(&mut self, c: char) -> Result<u32> {
        let digits = match c {
            'a' => return Ok(7),
            'b' => return Ok(8),
            'f' => return Ok(12),
            'n' => return Ok(10),
            'r' => return Ok(13),
            't' => return Ok(9),
            'v' => return Ok(11),
            'x' => 2,
            'u' => 4,
            'U' => 8,
            'N' => {
                let message = r"character names such as \N{EM DASH} are not supported, use \uXXXX";
                return Err(self.error(message, 2));
            }
            _ if c.is_ascii_alphanumeric() => {
                return Err(self.error(&format!("bad escape \\{c}"), 2));
            }
            _ => return Ok(c as u32),
        };
        let found = self.digits(digits, 16)?;
        let escape = format!("\\{c}{found}");
        if found.len() != digits {
            return Err(self.error(&format!("incomplete escape {escape}"), escape.len()));
        }
        match u32::from_str_radix(&found, 16) {
            Ok(code) if code <= 0x10ffff => Ok(code),
            _ => Err(self.error(&format!("bad escape {escape}"), escape.len())),
        }
    }

    fn octal(&self, digits: &str) -> Result<u32> {
        match u32::from_str_radix(digits, 8) {
            Ok(code) if code <= 0o377 => Ok(code),
            _ => Err(self.error(
                &format!("octal escape value \\{digits} outside of range 0-0o377"),
                digits.len() + 1,
            )),
        }
    }

    fn set_escape(&mut self, c: char) -> Result<Member> {
        if let Some(category) = category(c) {
            return Ok(Member::Category(category));
        }
        if c.is_digit(8) {
            let digits = format!("{c}{}", self.digits(2, 8)?);
            return Ok(Member::Literal(self.octal(&digits)?));
        }
        Ok(Member::Literal(self.escaped(c)?))
    }

    fn escape(&mut self, c: char) -> Result<Item> {
        if let Some(category) = category(c) {
            let set = vec![Member::Category(category)];
            return Ok(Item::In { negate: false, set });
        }
        Ok(match c {
            'A' => Item::At(At::Start),
            'Z' => Item::At(At::TextEnd),
            'b' => Item::At(At::Boundary),
            'B' => Item::At(At::NoBoundary),
            '0' => {
                let digits = format!("0{}", self.digits(2, 8)?);
                Item::Literal(self.octal(&digits)?)
            }
            '1'..='9' => {
                // An octal number or a group: three octal digits are a number.
                let mut digits = format!("{c}{}", self.digits(1, 10)?);
                if digits.len() == 2 && digits.chars().all(|c| c.is_digit(8)) {
                    digits += &self.digits(1, 8)?;
                }
                if digits.len() == 3 {
                    return Ok(Item::Literal(self.octal(&digits)?));
                }
                let group = digits.parse().unwrap_or(NO_SUCH_GROUP);
                if group >= self.widths.len() {
                    let message = format!("invalid group reference {group}");
                    return Err(self.error(&message, digits.len()));
                }
                self.closed(group, digits.len() + 1)?;
                Item::Group(group)
            }
            _ => Item::Literal(self.escaped(c)?),
        })
    }

    /// A reference to a group must come after it.
    fn closed(&self, group: usize, back: usize) -> Result<()> {
        if self.widths[group].is_none() {
            return Err(self.error("cannot refer to an open group", back));
        }
        self.outside_look_behind(group)
    }

    fn outside_look_behind(&self, group: usize) -> Result<()> {
        let Some(before) = self.behind else {
            return Ok(());
        };
        if self.widths.get(group).copied().flatten().is_none() {
            return Err(self.error("cannot refer to an open group", 0));
        }
        if group >= before {
            let message = "cannot refer to group defined in the same lookbehind subpattern";
            return Err(self.error(message, 0));
        }
        Ok(())
    }

    fn alternatives(&mut self, verbose: bool) -> Result<Vec<Item>> {
        let mut branches = vec![self.sequence(verbose)?];
        while self.eat('|')? {
            branches.push(self.sequence(verbose)?);
        }
        if branches.len() == 1 {
            return Ok(branches.remove(0));
        }
        let mut items = Vec::new();
        while let Some(first) = branches[0].first()
            && branches[1..]
                .iter()
                .all(|branch| branch.first().is_some_and(|item| same(item, first)))
        {
            items.push(first.clone());
            for branch in &mut branches {
                branch.remove(0);
            }
        }
        // Alternatives of one character each are a set.
        let mut set = Vec::new();
        for branch in &branches {
            match branch.as_slice() {
                [Item::Literal(c)] => set.push(Member::Literal(*c)),
                [
                    Item::In {
                        negate: false,
                        set: members,
                    },
                ] => set.extend(members),
                _ => {
                    items.push(Item::Branch(branches));
                    return Ok(items);
                }
            }
        }
        items.push(Item::In { negate: false, set });
        Ok(items)
    }

    fn sequence(&mut self, verbose: bool) -> Result<Vec<Item>> {
        let mut items: Vec<Item> = Vec::new();
        while let Some(token) = self.next {
            if matches!(token.plain(), Some('|' | ')')) {
                break;
            }
            self.advance()?;
            let Some(c) = token.plain() else {
                let item = self.escape(token.1.unwrap_or('\\'))?;
                items.push(item);
                continue;
            };
            match c {
                ' ' | '\t' | '\n' | '\r' | '\u{b}' | '\u{c}' if verbose => {}
                '#' if verbose => {
                    while self.get()?.is_some_and(|token| token.plain() != Some('\n')) {}
                }
                '[' => items.push(self.set()?),
                '*' | '+' | '?' | '{' => self.repeat(c, &mut items)?,
                '.' => items.push(Item::Any),
                '(' => items.extend(self.group(verbose)?),
                '^' => items.push(Item::At(At::LineStart)),
                '$' => items.push(Item::At(At::LineEnd)),
                _ => items.push(Item::Literal(c as u32)),
            }
        }
        // A group that only groups is no part of its own.
        Ok(items
            .into_iter()
            .flat_map(|item| match item {
                Item::Sub {
                    group: None,
                    add: 0,
                    remove: 0,
                    body,
                } => body,
                item => vec![item],
            })
            .collect())
    }

    fn set(&mut self) -> Result<Item> {
        let here = self.tell() - 1;
        let mut set: Vec<Member> = Vec::new();
        let negate = self.eat('^')?;
        let unended =
            |parser: &Self| parser.error("unterminated character set", parser.tell() - here);
        loop {
            let Some(this) = self.get()? else {
                return Err(unended(self));
            };
            if this.plain() == Some(']') && !set.is_empty() {
                break;
            }
            let first = self.member(this)?;
            if !self.eat('-')? {
                set.push(first);
                continue;
            }
            let Some(that) = self.get()? else {
                return Err(unended(self));
            };
            if that.plain() == Some(']') {
                set.extend([first, Member::Literal('-' as u32)]);
                break;
            }
            match (first, self.member(that)?) {
                (Member::Literal(low), Member::Literal(high)) if low <= high => {
                    set.push(Member::Range(low, high));
                }
                _ => {
                    let range = format!("{}-{}", this.text(), that.text());
                    let message = format!("bad character range {range}");
                    return Err(self.error(&message, range.chars().count()));
                }
            }
        }
        let alone = set.iter().all(|member| *member == set[0]);
        Ok(match set[0] {
            Member::Literal(c) if alone && negate => Item::NotLiteral(c),
            Member::Literal(c) if alone => Item::Literal(c),
            _ => Item::In { negate, set },
        })
    }

    fn member(&mut self, token: Token) -> Result<Member> {
        match token.1 {
            Some(escape) => self.set_escape(escape),
            None => Ok(Member::Literal(token.0 as u32)),
        }
    }

    fn repeat(&mut self, c: char, items: &mut Vec<Item>) -> Result<()> {
        let here = self.tell();
        let (min, max) = match c {
            '?' => (0, 1),
            '*' => (0, FOREVER),
            '+' => (1, FOREVER),
            _ => {
                let (index, next) = (self.index, self.next);
                let literal = Item::Literal('{' as u32);
                if self.peek() == Some('}') {
                    items.push(literal);
                    return Ok(());
                }
                let low = self.digits(usize::MAX, 10)?;
                let high = if self.eat(',')? {
                    self.digits(usize::MAX, 10)?
                } else {
                    low.clone()
                };
                if !self.eat('}')? {
                    items.push(literal);
                    (self.index, self.next) = (index, next);
                    return Ok(());
                }
                let count = |digits: &str, none| match digits.parse::<u64>() {
                    _ if digits.is_empty() => Ok(none),
                    Ok(count) if count < FOREVER => Ok(count),
                    _ => Err(Stop::Error("the repetition number is too large".into())),
                };
                let (min, max) = (count(&low, 0)?, count(&high, FOREVER)?);
                if max < min {
                    let message = "min repeat greater than max repeat";
                    return Err(self.error(message, self.tell() - here));
                }
                (min, max)
            }
        };
        let back = self.tell() - here + 1;
        let body = match items.pop() {
            None | Some(Item::At(_)) => return Err(self.error("nothing to repeat", back)),
            Some(Item::Repeat { .. }) => return Err(self.error("multiple repeat", back)),
            Some(Item::Sub {
                group: None,
                add: 0,
                remove: 0,
                body,
            }) => body,
            Some(item) => vec![item],
        };
        let greedy = !self.eat('?')?;
        items.push(Item::Repeat {
            min,
            max,
            greedy,
            body,
        });
        Ok(())
    }

    /// What follows `(`. None: a comment, or flags for the whole pattern.
    fn group(&mut self, verbose: bool) -> Result<Option<Item>> {
        let start = self.tell() - 1;
        let unended = |parser: &Self| {
            let message = "missing ), unterminated subpattern";
            parser.error(message, parser.tell() - start)
        };
        let (mut captures, mut name) = (true, None);
        let (mut add, mut remove) = (0, 0);
        if self.eat('?')? {
            let Some(token) = self.get()? else {
                return Err(self.error("unexpected end of pattern", 0));
            };
            match token.plain() {
                Some('P') => {
                    if self.eat('<')? {
                        name = Some(self.name('>')?);
                    } else if self.eat('=')? {
                        let name = self.name(')')?;
                        let back = name.chars().count() + 1;
                        let group = self.named(&name)?;
                        self.closed(group, back)?;
                        return Ok(Some(Item::Group(group)));
                    } else {
                        let Some(token) = self.get()? else {
                            return Err(self.error("unexpected end of pattern", 0));
                        };
                        let message = format!("unknown extension ?P{}", token.text());
                        return Err(self.error(&message, token.len() + 2));
                    }
                }
                Some(':') => captures = false,
                Some('#') => loop {
                    if self.next.is_none() {
                        let message = "missing ), unterminated comment";
                        return Err(self.error(message, self.tell() - start));
                    }
                    if self.get()?.and_then(Token::plain) == Some(')') {
                        return Ok(None);
                    }
                },
                Some(mut c @ ('=' | '!' | '<')) => {
                    let behind = c == '<';
                    let outer = self.behind;
                    if behind {
                        let Some(token) = self.get()? else {
                            return Err(self.error("unexpected end of pattern", 0));
                        };
                        c = match token.plain() {
                            Some(c @ ('=' | '!')) => c,
                            _ => {
                                let message = format!("unknown extension ?<{}", token.text());
                                return Err(self.error(&message, token.len() + 2));
                            }
                        };
                        self.behind = outer.or(Some(self.widths.len()));
                    }
                    let body = self.alternatives(verbose)?;
                    self.behind = outer;
                    if !self.eat(')')? {
                        return Err(unended(self));
                    }
                    let negate = c == '!';
                    return Ok(Some(Item::Look {
                        behind,
                        negate,
                        body,
                    }));
                }
                Some('(') => {
                    let group = self.condition()?;
                    let yes = self.sequence(verbose)?;
                    let mut no = Vec::new();
                    if self.eat('|')? {
                        no = self.sequence(verbose)?;
                        if self.peek() == Some('|') {
                            let message = "conditional backref with more than two branches";
                            return Err(self.error(message, 0));
                        }
                    }
                    if !self.eat(')')? {
                        return Err(unended(self));
                    }
                    return Ok(Some(Item::Condition(group, yes, no)));
                }
                Some(c) if c == '-' || flag(c).is_some() => match self.group_flags(c)? {
                    None => {
                        if self.flags & VERBOSE != 0 && !verbose {
                            return Err(Stop::Verbose);
                        }
                        return Ok(None);
                    }
                    Some(flags) => {
                        (add, remove) = flags;
                        captures = false;
                    }
                },
                _ => {
                    let message = format!("unknown extension ?{}", token.text());
                    return Err(self.error(&message, token.len() + 1));
                }
            }
        }
        let group = captures.then_some(self.widths.len());
        if let Some(group) = group {
            self.widths.push(None);
            if let Some(name) = name
                && let Some(other) = self.names.insert(name.clone(), group)
            {
                let message = format!(
                    "redefinition of group name {} as group {group}; was group {other}",
                    quoted(&name)
                );
                return Err(self.error(&message, name.chars().count() + 1));
            }
        }
        let verbose = (verbose || add & VERBOSE != 0) && remove & VERBOSE == 0;
        let body = self.alternatives(verbose)?;
        if !self.eat(')')? {
            return Err(unended(self));
        }
        if let Some(group) = group {
            self.widths[group] = Some(width(&body, &self.widths));
        }
        Ok(Some(Item::Sub {
            group,
            add,
            remove,
            body,
        }))
    }

    fn name(&mut self, end: char) -> Result<String> {
        let name = self.until(end, "group name")?;
        if !unicode::identifier(&name) {
            return Err(self.bad_name(&name));
        }
        Ok(name)
    }

    fn bad_name(&self, name: &str) -> Stop {
        let message = format!("bad character in group name {}", quoted(name));
        self.error(&message, name.chars().count() + 1)
    }

    fn named(&self, name: &str) -> Result<usize> {
        self.names.get(name).copied().ok_or_else(|| {
            let message = format!("unknown group name {}", quoted(name));
            self.error(&message, name.chars().count() + 1)
        })
    }

    /// The group whose match a condition asks for. It may come later in the pattern.
    fn condition(&mut self) -> Result<usize> {
        let name = self.until(')', "group name")?;
        let group = if unicode::identifier(&name) {
            self.named(&name)?
        } else {
            // What Python's int() reads.
            let digits = unicode::strip(&name);
            let digits = digits.strip_prefix('+').unwrap_or(digits);
            let number = digits
                .split('_')
                .all(|part| !part.is_empty() && part.chars().all(|c| c.is_ascii_digit()));
            if !number {
                return Err(self.bad_name(&name));
            }
            let group = digits.replace('_', "").parse().unwrap_or(NO_SUCH_GROUP);
            if group == 0 {
                return Err(self.error("bad group number", name.chars().count() + 1));
            }
            if group >= NO_SUCH_GROUP {
                let message = format!("invalid group reference {digits}");
                return Err(self.error(&message, name.chars().count() + 1));
            }
            group
        };
        self.outside_look_behind(group)?;
        Ok(group)
    }

    /// The flags to turn on and off in a group, or None when they were for the whole pattern.
    fn group_flags(&mut self, first: char) -> Result<Option<(u8, u8)>> {
        const KIND: u8 = ASCII | UNICODE;
        let (mut add, mut remove) = (0, 0);
        let mut c = first;
        while c != '-' {
            let Some(found) = flag(c) else { break };
            if c == 'L' {
                let message = "bad inline flags: cannot use 'L' flag with a str pattern";
                return Err(self.error(message, 0));
            }
            add |= found;
            if found & KIND != 0 && add & KIND != found {
                let message = "bad inline flags: flags 'a', 'u' and 'L' are incompatible";
                return Err(self.error(message, 0));
            }
            c = self.flag_after("missing -, : or )", ")-:")?;
        }
        if c == ')' {
            self.flags |= add;
            return Ok(None);
        }
        if add & TEMPLATE != 0 {
            return Err(self.error("bad inline flags: cannot turn on global flag", 1));
        }
        if c == '-' {
            c = self.flag_after("missing flag", "")?;
            while c != ':' {
                if c == 'L' || flag(c).is_some_and(|found| found & KIND != 0) {
                    let message = "bad inline flags: cannot turn off flags 'a', 'u' and 'L'";
                    return Err(self.error(message, 0));
                }
                remove |= flag(c).unwrap_or(0);
                c = self.flag_after("missing :", ":")?;
            }
        }
        if remove & TEMPLATE != 0 {
            return Err(self.error("bad inline flags: cannot turn off global flag", 1));
        }
        if add & remove != 0 {
            return Err(self.error("bad inline flags: flag turned on and off", 1));
        }
        Ok(Some((add, remove)))
    }

    /// The next flag, or one of the characters that may end them.
    fn flag_after(&mut self, missing: &str, ends: &str) -> Result<char> {
        let Some(token) = self.get()? else {
            return Err(self.error(missing, 0));
        };
        match token.plain() {
            Some(c) if ends.contains(c) || flag(c).is_some() => Ok(c),
            Some(c) if unicode::letter(c) => Err(self.error("unknown flag", token.len())),
            _ => Err(self.error(missing, token.len())),
        }
    }
}
