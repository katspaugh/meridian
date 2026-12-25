//! Matching by backtracking, in the order of Python's `_sre`. What it does not try again at the same place, and which
//! groups are set after a failed attempt, follow it too.

use std::collections::BTreeSet;
use std::time::Instant;

use super::parser::{At, Category, FOREVER, Item, Member, Parsed, width};
use super::{ASCII, DOTALL, IGNORECASE, MULTILINE, TEMPLATE, UNICODE};
use crate::unicode;

/// It was not known in time whether the text matches.
#[derive(Debug)]
pub struct Late;

/// A place in the text that is not known.
const NOWHERE: usize = usize::MAX;
/// How many steps to go between two looks at the clock.
const STEPS: u32 = 1 << 12;
/// Attempts to come back to. More are given up like a match that takes too long.
const MOST_ATTEMPTS: usize = 1 << 24;

pub struct Program {
    steps: Vec<Step>,
    /// Two for each group and two for each counted repeat.
    registers: usize,
}

enum Step {
    One(Class),
    /// A repeat of one character.
    Run {
        class: Class,
        min: usize,
        max: usize,
        greedy: bool,
    },
    At(At),
    WordEdge {
        ascii: bool,
        edge: bool,
    },
    /// Try the first, then the second.
    Either(usize, usize),
    Jump(usize),
    Save(usize),
    Group {
        register: usize,
        fold: Fold,
    },
    /// Go there when the group has not matched.
    Unless {
        register: usize,
        there: usize,
    },
    /// The steps up to `after` must match, or not, from `back` characters earlier.
    Look {
        back: usize,
        negate: bool,
        after: usize,
    },
    Begin {
        register: usize,
    },
    /// Do the next step again, or go on after the repeat.
    Again {
        register: usize,
        min: usize,
        max: usize,
        greedy: bool,
        after: usize,
    },
    Enter {
        register: usize,
    },
    Done,
}

/// How a character is changed before it is compared.
#[derive(Clone, Copy, PartialEq)]
enum Fold {
    No,
    Ascii,
    Unicode,
}

impl Fold {
    fn of(flags: u8) -> Fold {
        match flags {
            _ if flags & IGNORECASE == 0 => Fold::No,
            _ if flags & UNICODE != 0 => Fold::Unicode,
            _ => Fold::Ascii,
        }
    }

    fn lower(self, c: u32) -> u32 {
        match (self, char::from_u32(c)) {
            (Fold::Ascii, Some(c)) => c.to_ascii_lowercase() as u32,
            (Fold::Unicode, Some(c)) => unicode::lower(c) as u32,
            _ => c,
        }
    }

    fn cased(self, c: u32) -> bool {
        match (self, char::from_u32(c)) {
            (Fold::Ascii, Some(c)) => c.is_ascii_alphabetic(),
            (Fold::Unicode, Some(c)) => unicode::lower(c) != c || unicode::upper(c) != c,
            _ => false,
        }
    }

    /// Other lowercase characters with the same uppercase one.
    fn others(self, c: u32) -> impl Iterator<Item = u32> {
        const ALIKE: &[&[u32]] = &[
            &[0x69, 0x131],
            &[0x73, 0x17f],
            &[0xb5, 0x3bc],
            &[0x345, 0x3b9, 0x1fbe],
            &[0x390, 0x1fd3],
            &[0x3b0, 0x1fe3],
            &[0x3b2, 0x3d0],
            &[0x3b5, 0x3f5],
            &[0x3b8, 0x3d1],
            &[0x3ba, 0x3f0],
            &[0x3c0, 0x3d6],
            &[0x3c1, 0x3f1],
            &[0x3c2, 0x3c3],
            &[0x3c6, 0x3d5],
            &[0x1e61, 0x1e9b],
            &[0xfb05, 0xfb06],
        ];
        let alike = ALIKE
            .iter()
            .find(|alike| self == Fold::Unicode && alike.contains(&c));
        let alike = alike.copied().unwrap_or_default();
        alike.iter().copied().filter(move |&other| other != c)
    }
}

/// A set of characters. A lone character is one too.
struct Class {
    negate: bool,
    fold: Fold,
    members: Vec<Kind>,
}

enum Kind {
    Range(u32, u32),
    /// Characters beyond U+FFFF, where a range also holds the uppercase of what is in the text.
    WideRange(u32, u32),
    Listed(Vec<u32>),
    Category(Category, bool),
}

impl Class {
    fn all() -> Class {
        Class {
            negate: true,
            fold: Fold::No,
            members: Vec::new(),
        }
    }

    fn literal(c: u32, negate: bool, flags: u8) -> Class {
        let fold = Fold::of(flags);
        if !fold.cased(c) {
            return Class {
                negate,
                fold: Fold::No,
                members: vec![Kind::Range(c, c)],
            };
        }
        let c = fold.lower(c);
        let listed: BTreeSet<u32> = [c].into_iter().chain(fold.others(c)).collect();
        let listed = listed.into_iter().collect();
        Class {
            negate,
            fold,
            members: vec![Kind::Listed(listed)],
        }
    }

    fn set(set: &[Member], negate: bool, flags: u8) -> Class {
        let fold = Fold::of(flags);
        let (mut members, mut listed, mut cased) = (Vec::new(), BTreeSet::new(), false);
        for member in set {
            let (low, high) = match *member {
                Member::Category(category) => {
                    members.push(Kind::Category(category, flags & ASCII != 0));
                    continue;
                }
                Member::Literal(c) => (c, c),
                Member::Range(low, high) => (low, high),
            };
            if fold == Fold::No {
                members.push(Kind::Range(low, high));
                continue;
            }
            // Python lists the lowercase of everything up to U+FFFF and leaves the rest as it is.
            for c in low..=high.min(0xffff) {
                let lower = fold.lower(c);
                listed.insert(lower);
                listed.extend(fold.others(lower));
                cased |= fold.cased(c);
            }
            if high > 0xffff {
                cased = true;
                members.push(match member {
                    Member::Literal(_) => Kind::Range(low, high),
                    _ => Kind::WideRange(low, high),
                });
            }
        }
        if !listed.is_empty() {
            members.push(Kind::Listed(listed.into_iter().collect()));
        }
        let fold = if cased { fold } else { Fold::No };
        Class {
            negate,
            fold,
            members,
        }
    }

    fn has(&self, c: char) -> bool {
        let c = self.fold.lower(c as u32);
        let has = self.members.iter().any(|member| match member {
            Kind::Range(low, high) => (*low..=*high).contains(&c),
            Kind::WideRange(low, high) => {
                let upper = char::from_u32(c).map_or(c, |c| unicode::upper(c) as u32);
                (*low..=*high).contains(&c) || (*low..=*high).contains(&upper)
            }
            Kind::Listed(listed) => listed.binary_search(&c).is_ok(),
            Kind::Category(category, ascii) => {
                char::from_u32(c).is_some_and(|c| category_has(*category, *ascii, c))
            }
        });
        has != self.negate
    }
}

fn category_has(category: Category, ascii: bool, c: char) -> bool {
    let has = match category.kind {
        _ if ascii && !c.is_ascii() => false,
        'd' => unicode::digit(c),
        's' if ascii => matches!(c, '\t'..='\r' | ' '),
        's' => unicode::space(c),
        _ => unicode::word(c),
    };
    has != category.negate
}

struct Compiler<'a> {
    parsed: &'a Parsed,
    steps: Vec<Step>,
    registers: usize,
    /// A group that a condition asks for and the pattern does not have.
    missing: Option<usize>,
}

impl Program {
    pub fn new(parsed: &Parsed) -> Result<Program, String> {
        let mut compiler = Compiler {
            parsed,
            steps: Vec::new(),
            registers: parsed.widths.len() * 2,
            missing: None,
        };
        compiler.items(&parsed.items, parsed.flags)?;
        if let Some(group) = compiler.missing {
            return Err(format!("invalid group reference {group}"));
        }
        compiler.steps.push(Step::Done);
        Ok(Program {
            steps: compiler.steps,
            registers: compiler.registers,
        })
    }
}

impl Compiler<'_> {
    fn items(&mut self, items: &[Item], flags: u8) -> Result<(), String> {
        items.iter().try_for_each(|item| self.item(item, flags))
    }

    /// Leave room for a step that needs to know what comes after it.
    fn hole(&mut self) -> usize {
        self.steps.push(Step::Done);
        self.steps.len() - 1
    }

    /// The one character an item takes.
    fn class(item: &Item, flags: u8) -> Option<Class> {
        Some(match item {
            Item::Literal(c) => Class::literal(*c, false, flags),
            Item::NotLiteral(c) => Class::literal(*c, true, flags),
            Item::Any if flags & DOTALL != 0 => Class::all(),
            Item::Any => Class::literal('\n' as u32, true, 0),
            Item::In { negate, set } => Class::set(set, *negate, flags),
            _ => return None,
        })
    }

    fn item(&mut self, item: &Item, flags: u8) -> Result<(), String> {
        if let Some(class) = Self::class(item, flags) {
            self.steps.push(Step::One(class));
            return Ok(());
        }
        match item {
            Item::At(At::Boundary | At::NoBoundary) => self.steps.push(Step::WordEdge {
                ascii: flags & ASCII != 0,
                edge: *item == Item::At(At::Boundary),
            }),
            Item::At(at) => self.steps.push(Step::At(match at {
                At::LineStart if flags & MULTILINE == 0 => At::Start,
                At::LineEnd if flags & MULTILINE == 0 => At::End,
                at => *at,
            })),
            Item::Group(group) => self.steps.push(Step::Group {
                register: group * 2,
                fold: Fold::of(flags),
            }),
            Item::Condition(group, yes, no) => {
                if *group >= self.parsed.widths.len() {
                    self.missing = Some(*group);
                }
                let unless = self.hole();
                self.items(yes, flags)?;
                let jump = self.hole();
                self.steps[unless] = Step::Unless {
                    register: group * 2,
                    there: jump + 1,
                };
                self.items(no, flags)?;
                self.steps[jump] = Step::Jump(self.steps.len());
            }
            Item::Look {
                behind,
                negate,
                body,
            } => {
                let mut back = 0;
                if *behind {
                    let (least, most) = width(body, &self.parsed.widths);
                    if least != most {
                        return Err("look-behind requires fixed-width pattern".into());
                    }
                    back = least as usize;
                }
                let look = self.hole();
                self.items(body, flags)?;
                self.steps.push(Step::Done);
                self.steps[look] = Step::Look {
                    back,
                    negate: *negate,
                    after: self.steps.len(),
                };
            }
            Item::Repeat { .. } if flags & TEMPLATE != 0 => {
                return Err("internal: unsupported template operator".into());
            }
            Item::Repeat {
                min,
                max,
                greedy,
                body,
            } => {
                self.repeat(*min as usize, *max, *greedy, body, flags)?;
            }
            Item::Branch(branches) => {
                let mut ends = Vec::new();
                for (number, branch) in branches.iter().enumerate() {
                    if number + 1 == branches.len() {
                        self.items(branch, flags)?;
                        break;
                    }
                    let either = self.hole();
                    self.items(branch, flags)?;
                    ends.push(self.hole());
                    self.steps[either] = Step::Either(either + 1, self.steps.len());
                }
                for end in ends {
                    self.steps[end] = Step::Jump(self.steps.len());
                }
            }
            Item::Sub {
                group,
                add,
                remove,
                body,
            } => {
                let kept = match add & (ASCII | UNICODE) {
                    0 => flags,
                    _ => flags & !(ASCII | UNICODE),
                };
                self.steps.extend(group.map(|group| Step::Save(group * 2)));
                self.items(body, (kept | add) & !remove)?;
                self.steps
                    .extend(group.map(|group| Step::Save(group * 2 + 1)));
            }
            _ => unreachable!("a character has a class"),
        }
        Ok(())
    }

    fn repeat(
        &mut self,
        min: usize,
        max: u64,
        greedy: bool,
        body: &[Item],
        flags: u8,
    ) -> Result<(), String> {
        let max = if max == FOREVER {
            NOWHERE
        } else {
            max as usize
        };
        if let [item] = body
            && let Some(class) = Self::class(item, flags)
        {
            self.steps.push(Step::Run {
                class,
                min,
                max,
                greedy,
            });
            return Ok(());
        }
        let register = self.registers;
        self.registers += 2;
        self.steps.push(Step::Begin { register });
        let again = self.hole();
        self.steps.push(Step::Enter { register });
        self.items(body, flags)?;
        self.steps.push(Step::Jump(again));
        self.steps[again] = Step::Again {
            register,
            min,
            max,
            greedy,
            after: self.steps.len(),
        };
        Ok(())
    }
}

/// What to do when an attempt fails.
enum Back {
    Try {
        step: usize,
        at: usize,
    },
    Restore {
        register: usize,
        value: usize,
    },
    /// A repeat of one character that took up to `at`: take one less, but never fewer than up to `least`.
    Less {
        step: usize,
        least: usize,
        at: usize,
    },
    /// One that took as few as it could: take one more, up to `most`.
    More {
        step: usize,
        at: usize,
        most: usize,
    },
}

struct Run<'a> {
    steps: &'a [Step],
    text: &'a [char],
    whole: bool,
    end: Instant,
    registers: Vec<usize>,
    back: Vec<Back>,
    count: u32,
}

impl Program {
    /// Whether the text matches from `start`, and up to its end if `whole`.
    pub fn run(
        &self,
        text: &[char],
        start: usize,
        whole: bool,
        end: Instant,
    ) -> Result<bool, Late> {
        let mut run = Run {
            steps: &self.steps,
            text,
            whole,
            end,
            registers: vec![NOWHERE; self.registers],
            back: Vec::new(),
            count: 0,
        };
        if start.is_multiple_of(64) && Instant::now() >= end {
            return Err(Late);
        }
        run.go(0, start, 0)
    }
}

impl Run<'_> {
    fn set(&mut self, register: usize, value: usize) {
        let old = std::mem::replace(&mut self.registers[register], value);
        self.back.push(Back::Restore {
            register,
            value: old,
        });
    }

    fn group(&self, register: usize) -> Option<(usize, usize)> {
        let (start, end) = (self.registers[register], self.registers[register + 1]);
        (start != NOWHERE && end != NOWHERE && start <= end).then_some((start, end))
    }

    /// Match from this step on. `depth`: how deep in look-arounds. After a success the attempts that are left stay.
    fn go(&mut self, mut step: usize, mut at: usize, depth: usize) -> Result<bool, Late> {
        let bottom = self.back.len();
        loop {
            self.count += 1;
            if self.count >= STEPS {
                self.count = 0;
                if Instant::now() >= self.end || self.back.len() > MOST_ATTEMPTS {
                    return Err(Late);
                }
            }
            let next = self.step(step, at, depth)?;
            if let Some((next, place)) = next {
                if next == NOWHERE {
                    return Ok(true);
                }
                (step, at) = (next, place);
                continue;
            }
            match self.retry(bottom) {
                Some(found) => (step, at) = found,
                None => return Ok(false),
            }
        }
    }

    /// The next step and place, or None when the attempt fails.
    fn step(
        &mut self,
        step: usize,
        at: usize,
        depth: usize,
    ) -> Result<Option<(usize, usize)>, Late> {
        let steps = self.steps;
        let on = |holds: bool| Ok(holds.then_some((step + 1, at)));
        match &steps[step] {
            Step::One(class) => {
                let has = self.text.get(at).is_some_and(|&c| class.has(c));
                Ok(has.then_some((step + 1, at + 1)))
            }
            Step::Run {
                class,
                min,
                max,
                greedy,
            } => {
                let left = &self.text[at..];
                let wanted = if *greedy { *max } else { *min };
                let taken = left
                    .iter()
                    .take(wanted)
                    .take_while(|&&c| class.has(c))
                    .count();
                // A long run costs as much as many steps.
                self.count = self.count.saturating_add(taken as u32 / 8);
                if taken < *min {
                    return Ok(None);
                }
                if *greedy && taken > *min {
                    self.back.push(Back::Less {
                        step,
                        least: at + min,
                        at: at + taken,
                    });
                } else if !greedy && max > min {
                    let most = at.saturating_add(*max).min(self.text.len());
                    self.back.push(Back::More {
                        step,
                        at: at + taken,
                        most,
                    });
                }
                Ok(Some((step + 1, at + taken)))
            }
            Step::At(place) => {
                let (text, length) = (self.text, self.text.len());
                on(match place {
                    At::Start => at == 0,
                    At::LineStart => at == 0 || text[at - 1] == '\n',
                    At::End => at == length || at + 1 == length && text[at] == '\n',
                    At::LineEnd => at == length || text[at] == '\n',
                    _ => at == length,
                })
            }
            Step::WordEdge { ascii, edge } => {
                let word = |c: &char| unicode::word(*c) && (c.is_ascii() || !ascii);
                let before = at > 0 && word(&self.text[at - 1]);
                let after = self.text.get(at).is_some_and(word);
                // Python finds neither in an empty text.
                on(!self.text.is_empty() && (before != after) == *edge)
            }
            Step::Either(first, second) => {
                self.back.push(Back::Try { step: *second, at });
                Ok(Some((*first, at)))
            }
            Step::Jump(there) => Ok(Some((*there, at))),
            Step::Save(register) => {
                self.set(*register, at);
                on(true)
            }
            Step::Group { register, fold } => {
                let Some((start, end)) = self.group(*register) else {
                    return Ok(None);
                };
                let (length, text) = (end - start, self.text);
                let alike = |(a, b): (&char, &char)| fold.lower(*a as u32) == fold.lower(*b as u32);
                let found = text.len() - at >= length
                    && text[start..end]
                        .iter()
                        .zip(&text[at..at + length])
                        .all(alike);
                Ok(found.then_some((step + 1, at + length)))
            }
            Step::Unless { register, there } => match self.group(*register) {
                Some(_) => on(true),
                None => Ok(Some((*there, at))),
            },
            Step::Look {
                back,
                negate,
                after,
            } => {
                let there = Some((*after, at));
                if *back > at {
                    return Ok(there.filter(|_| *negate));
                }
                let bottom = self.back.len();
                let found = self.go(step + 1, at - back, depth + 1)?;
                if found && *negate {
                    while self.retry(bottom).is_some() {}
                } else if found {
                    // What it matched stands; only the groups it set are undone when a later step fails.
                    let mut kept = self.back.split_off(bottom);
                    kept.retain(|back| matches!(back, Back::Restore { .. }));
                    self.back.append(&mut kept);
                }
                Ok(there.filter(|_| found != *negate))
            }
            Step::Begin { register } => {
                self.set(*register, 0);
                self.set(*register + 1, NOWHERE);
                on(true)
            }
            Step::Again {
                register,
                min,
                max,
                greedy,
                after,
            } => {
                let (count, last) = (self.registers[*register], self.registers[*register + 1]);
                let (enter, leave) = ((step + 1, at), (*after, at));
                if count < *min {
                    return Ok(Some(enter));
                }
                // Once more from the same place would find nothing new.
                if count >= *max || last == at {
                    return Ok(Some(leave));
                }
                let (first, second) = if *greedy {
                    (enter, leave)
                } else {
                    (leave, enter)
                };
                self.back.push(Back::Try { step: second.0, at });
                Ok(Some(first))
            }
            Step::Enter { register } => {
                self.set(*register, self.registers[*register] + 1);
                self.set(*register + 1, at);
                on(true)
            }
            Step::Done if depth == 0 && self.whole && at != self.text.len() => Ok(None),
            Step::Done => Ok(Some((NOWHERE, at))),
        }
    }

    /// Undo up to the last choice above `bottom` and take its other way.
    fn retry(&mut self, bottom: usize) -> Option<(usize, usize)> {
        while self.back.len() > bottom {
            match self.back.pop()? {
                Back::Try { step, at } => return Some((step, at)),
                Back::Restore { register, value } => self.registers[register] = value,
                Back::Less { step, least, at } => {
                    if at - 1 > least {
                        self.back.push(Back::Less {
                            step,
                            least,
                            at: at - 1,
                        });
                    }
                    return Some((step + 1, at - 1));
                }
                Back::More { step, at, most } => {
                    let Step::Run { class, .. } = &self.steps[step] else {
                        continue;
                    };
                    if at < most && class.has(self.text[at]) {
                        self.back.push(Back::More {
                            step,
                            at: at + 1,
                            most,
                        });
                        return Some((step + 1, at + 1));
                    }
                }
            }
        }
        None
    }
}
