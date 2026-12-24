//! Runs the reducer over recorded events and compares its rows with Python's.
//!
//! Usage: replay FILE…    (event log files, `$MERIDIAN_HOME/events/*.jsonl`)
//!
//! Prints how many events each provider sent, then every difference as the file and line, the terminal, the event and the
//! names of the fields, never their contents. A difference is either a field the reducer gives another value, or one
//! marked "unrecorded": it changed between two events, so something that leaves no line wrote it. Exits with 1 when
//! there is any, or a line that cannot be read or lacks its rows.
//!
//! Events of one terminal can be handled at the same time, such as those of parallel tool calls. Then a line's rows
//! also hold what the others wrote. A value is explained, and only counted, when the reducer gives it for the event
//! together with one that ran at the same time, in either order.

use meridian_proto::event::CUT;
use meridian_proto::{Decision, Line, Provider, Rows, Skipped, State};
use meridian_state::reduce;
use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{BufRead, BufReader};
use std::process::ExitCode;

const FIELDS: [&str; 10] = [
    "session",
    "state",
    "detail",
    "transcript",
    "reason",
    "tool",
    "subagent role",
    "subagent state",
    "subagent path",
    "subagent result",
];
/// The first field of the subagent's row, which only a subagent's lines hold.
const SUBAGENT: usize = 6;
/// The first version whose Antigravity and OpenCode lines say why an event was skipped or hidden.
const NOTED: u32 = 2;

type Texts = [Option<String>; FIELDS.len()];
type Hashes = [u64; FIELDS.len()];

/// The rows as one text per field. The word before each text tells an empty column from a missing row.
fn texts(rows: &Rows) -> Texts {
    let (activity, agent) = (rows.activity.as_ref(), rows.agent.as_ref());
    let column = |text: &Option<String>| match text {
        Some(text) => format!("text {text}"),
        None => "null".to_owned(),
    };
    [
        activity.map(|row| column(&row.session)),
        activity.map(|row| row.state.word().to_owned()),
        activity.map(|row| column(&row.detail)),
        activity.map(|row| column(&row.transcript)),
        rows.reason
            .as_ref()
            .map(|(detail, reason)| format!("{} {detail}", reason.word())),
        rows.tool
            .as_ref()
            .map(|(session, phrase)| format!("{session} {phrase}")),
        agent.map(|row| column(&row.role)),
        agent.map(|row| row.state.word().to_owned()),
        agent.map(|row| column(&row.path)),
        agent.map(|row| column(&row.result)),
    ]
}

/// Whether two texts are the same as far as the event log kept them.
fn same(one: &Option<String>, other: &Option<String>) -> bool {
    if one == other {
        return true;
    }
    let (Some(one), Some(other)) = (one, other) else {
        return false;
    };
    match (one.strip_suffix(CUT), other.strip_suffix(CUT)) {
        (Some(one), Some(other)) => one.starts_with(other) || other.starts_with(one),
        (Some(cut), None) => other.starts_with(cut),
        (None, Some(cut)) => one.starts_with(cut),
        (None, None) => false,
    }
}

fn hashes(texts: &Texts) -> Hashes {
    texts.each_ref().map(|text| {
        let mut hasher = DefaultHasher::new();
        text.hash(&mut hasher);
        hasher.finish()
    })
}

/// One event of a terminal. Its line is kept as text and read again for the few that need explaining.
struct Event {
    place: (usize, usize),
    name: String,
    start: f64,
    end: f64,
    /// The conversation and id of the subagent the event is about.
    subagent: Subagent,
    before: Hashes,
    after: Hashes,
    /// The fields the reducer gives another value.
    differs: Vec<usize>,
    text: String,
}

type Subagent = Option<(Option<String>, String)>;

/// An event read again, to try what it makes of other rows than its own.
struct Again {
    line: Line,
    subagent: Subagent,
}

impl Again {
    fn read(event: &Event) -> Again {
        Again {
            line: Line::parse(&event.text).expect("it was read before"),
            subagent: event.subagent.clone(),
        }
    }

    /// The rows after this event, where the subagent's row is that of `subagent`.
    fn make(&self, rows: &Rows, subagent: &Subagent) -> Rows {
        let mut made = reduce(rows, &self.line);
        if self.subagent != *subagent {
            made.agent = rows.agent.clone();
        }
        made
    }
}

/// A terminal's events by their start, with what it takes to find those that ran at the same time.
struct Timeline {
    events: Vec<Event>,
    /// The latest end of each event and all before it.
    reach: Vec<f64>,
    ended: Vec<usize>,
    subagents: HashMap<(Option<String>, String), Vec<usize>>,
}

impl Timeline {
    fn new(mut events: Vec<Event>) -> Timeline {
        events.sort_by(|a, b| a.start.total_cmp(&b.start));
        let reach = events.iter().scan(f64::MIN, |reach, event| {
            *reach = reach.max(event.end);
            Some(*reach)
        });
        let reach = reach.collect();
        let mut ended: Vec<usize> = (0..events.len()).collect();
        ended.sort_by(|&a, &b| events[a].end.total_cmp(&events[b].end));
        let mut subagents = HashMap::<_, Vec<usize>>::new();
        for &index in &ended {
            if let Some(subagent) = &events[index].subagent {
                subagents.entry(subagent.clone()).or_default().push(index);
            }
        }
        Timeline {
            events,
            reach,
            ended,
            subagents,
        }
    }

    fn at_the_same_time(&self, index: usize) -> Vec<usize> {
        let event = &self.events[index];
        let earlier = (0..index)
            .rev()
            .take_while(|&other| self.reach[other] >= event.start);
        let later = (index + 1..self.events.len())
            .take_while(|&other| self.events[other].start <= event.end);
        earlier
            .filter(|&other| self.events[other].end >= event.start)
            .chain(later)
            .collect()
    }

    /// The last of these events, by their end, that ended before this one began: its rows are what this one found.
    fn before(&self, index: usize, ended: &[usize]) -> Option<usize> {
        let count =
            ended.partition_point(|&other| self.events[other].end < self.events[index].start);
        count.checked_sub(1).map(|last| ended[last])
    }

    /// Which of the fields that differ have a value that one of the events at the same time explains.
    fn explained_after(&self, index: usize, others: &[usize]) -> Vec<usize> {
        let event = Again::read(&self.events[index]);
        let (Some(before), Some(after)) = (&event.line.before, &event.line.after) else {
            return Vec::new();
        };
        let (after, ours) = (texts(after), reduce(before, &event.line));
        let mut fields = Vec::new();
        for &other in others {
            let other = Again::read(&self.events[other]);
            let last = texts(&other.make(&ours, &event.subagent));
            let first = texts(&reduce(&other.make(before, &event.subagent), &event.line));
            let fits = |field: &usize| {
                same(&after[*field], &last[*field]) || same(&after[*field], &first[*field])
            };
            fields.extend(self.events[index].differs.iter().copied().filter(fits));
        }
        fields
    }

    /// The fields this event found changed since `known` ended, and which of them an event at the same time explains.
    fn changed_since(
        &self,
        index: usize,
        known: usize,
        fields: std::ops::Range<usize>,
        others: &[usize],
    ) -> (Vec<usize>, Vec<usize>) {
        let (event, known) = (&self.events[index], &self.events[known]);
        let changed: Vec<usize> = fields
            .filter(|&field| event.before[field] != known.after[field])
            .collect();
        let mut explained = Vec::new();
        if !changed.is_empty() {
            let (event, known) = (Again::read(event), Again::read(known));
            if let (Some(before), Some(known)) = (&event.line.before, &known.line.after) {
                let before = texts(before);
                for &other in others {
                    let made =
                        texts(&Again::read(&self.events[other]).make(known, &event.subagent));
                    explained.extend(
                        changed
                            .iter()
                            .copied()
                            .filter(|&field| same(&before[field], &made[field])),
                    );
                }
            }
        }
        (changed, explained)
    }
}

/// Whether Python's rows are those of an event that was skipped, hidden by the trust question or sent back by a handoff
/// rule. A line from before `NOTED` does not say so.
fn fits_unsaid(line: &Line, before: &Rows, python: &Texts) -> bool {
    let checking = Decision {
        state: Some(State::Working),
        detail: Some("Checking the project's handoff rules.".to_owned()),
        output: None,
    };
    let cases = [
        (Some(Skipped::Event), false, None),
        (Some(Skipped::Turn), false, None),
        (None, true, None),
        (None, false, Some(&checking)),
        (None, true, Some(&checking)),
    ];
    cases.into_iter().any(|(skipped, untrusted, decision)| {
        let mut line = line.clone();
        (line.skipped, line.untrusted) = (skipped, untrusted);
        if let Some(decision) = decision {
            if line.handoff.is_some()
                || line
                    .event
                    .get("hookEventName")
                    .and_then(|name| name.as_str())
                    != Some("Stop")
            {
                return false;
            }
            line.decision = Some(decision.clone());
        }
        let ours = texts(&reduce(before, &line));
        python
            .iter()
            .zip(&ours)
            .all(|(python, ours)| same(python, ours))
    })
}

#[derive(Default)]
struct Report {
    counts: BTreeMap<(String, String), usize>,
    compared: usize,
    failed: usize,
    refused: usize,
    /// Lines of an early version whose rows fit only if the event was skipped or hidden.
    unsaid: usize,
    together: usize,
    explained: usize,
    unreadable: Vec<(usize, usize)>,
    incomplete: Vec<(usize, usize)>,
    differences: BTreeMap<(usize, usize), Difference>,
}

struct Difference {
    terminal: String,
    name: String,
    /// The fields the reducer gives another value.
    differs: Vec<usize>,
    /// The fields that changed since the terminal's event before.
    unrecorded: Vec<usize>,
}

impl Report {
    fn read(
        &mut self,
        place: (usize, usize),
        text: &str,
        terminals: &mut BTreeMap<String, Vec<Event>>,
    ) {
        let Ok(line) = Line::parse(text) else {
            return self.unreadable.push(place);
        };
        let field = |name: &str| line.event.get(name).and_then(|value| value.as_str());
        let name = field("hook_event_name")
            .or(field("hookEventName"))
            .or(field("state"))
            .unwrap_or("?")
            .to_owned();
        let provider = serde_json::to_value(line.provider).unwrap_or_default();
        *self
            .counts
            .entry((
                provider.as_str().unwrap_or_default().to_owned(),
                name.clone(),
            ))
            .or_default() += 1;
        let (Some(before), Some(after)) = (&line.before, &line.after) else {
            let refusal = line.before.is_none() && line.after.is_none();
            if refusal
                && line
                    .decision
                    .as_ref()
                    .is_some_and(|decision| decision.output.is_some())
            {
                self.refused += 1;
            } else {
                self.incomplete.push(place);
            }
            return;
        };
        let (python, ours) = (texts(after), texts(&reduce(before, &line)));
        let mut differs = Vec::new();
        if line.failed.is_some() {
            self.failed += 1;
        } else {
            self.compared += 1;
            differs = (0..FIELDS.len())
                .filter(|&field| !same(&python[field], &ours[field]))
                .collect();
            let early = line.version < NOTED && line.provider != Provider::Claude;
            if early && !differs.is_empty() && fits_unsaid(&line, before, &python) {
                self.unsaid += 1;
                differs.clear();
            }
        }
        let agent = field("agent_id")
            .filter(|id| !id.is_empty())
            .map(str::to_owned);
        terminals
            .entry(line.terminal.clone())
            .or_default()
            .push(Event {
                place,
                name,
                start: line.time,
                end: line.time + line.seconds.unwrap_or(0.0),
                subagent: agent.map(|agent| (line.session.clone(), agent)),
                before: hashes(&texts(before)),
                after: hashes(&python),
                differs,
                text: text.to_owned(),
            });
    }

    /// Report what a terminal's events do not explain, together or one after the other.
    fn follow(&mut self, terminal: &str, events: Vec<Event>) {
        let timeline = Timeline::new(events);
        for (index, event) in timeline.events.iter().enumerate() {
            let others = timeline.at_the_same_time(index);
            self.together += usize::from(!others.is_empty());
            let mut differs = event.differs.clone();
            if !differs.is_empty() && !others.is_empty() {
                let explained = timeline.explained_after(index, &others);
                differs.retain(|field| !explained.contains(field));
                self.explained += event.differs.len() - differs.len();
            }
            let mut unrecorded = Vec::new();
            let own = event
                .subagent
                .as_ref()
                .and_then(|subagent| timeline.subagents.get(subagent));
            for (ended, fields) in [
                (Some(&timeline.ended), 0..SUBAGENT),
                (own, SUBAGENT..FIELDS.len()),
            ] {
                let Some(known) = ended.and_then(|ended| timeline.before(index, ended)) else {
                    continue;
                };
                let (mut changed, explained) =
                    timeline.changed_since(index, known, fields, &others);
                let count = changed.len();
                changed.retain(|field| !explained.contains(field));
                self.explained += count - changed.len();
                unrecorded.extend(changed);
            }
            if !differs.is_empty() || !unrecorded.is_empty() {
                let (terminal, name) = (terminal.to_owned(), event.name.clone());
                self.differences.insert(
                    event.place,
                    Difference {
                        terminal,
                        name,
                        differs,
                        unrecorded,
                    },
                );
            }
        }
    }

    fn print(&self, files: &[String]) -> bool {
        for ((provider, name), count) in &self.counts {
            println!("{count:8} {provider:9} {name}");
        }
        println!(
            "{} compared, {} failed in Python, {} refused by a gate, {} early ones that fit only if skipped or hidden",
            self.compared, self.failed, self.refused, self.unsaid
        );
        println!(
            "{} ran at the same time as another, which explains {} fields",
            self.together, self.explained
        );
        let place = |(file, line): &(usize, usize)| {
            let name = std::path::Path::new(&files[*file])
                .file_name()
                .unwrap_or_default();
            format!("{}:{line}", name.to_string_lossy())
        };
        let list = |fields: &[usize]| {
            fields
                .iter()
                .map(|&field| FIELDS[field])
                .collect::<Vec<_>>()
                .join(", ")
        };
        for at in &self.unreadable {
            println!("{} cannot be read", place(at));
        }
        for at in &self.incomplete {
            println!("{} has no rows to compare", place(at));
        }
        let (mut wrong, mut missing) = (0, 0);
        for (at, found) in &self.differences {
            let Difference {
                terminal,
                name,
                differs,
                unrecorded,
            } = found;
            if !differs.is_empty() {
                wrong += 1;
                println!("{} {terminal} {name}: {}", place(at), list(differs));
            }
            if !unrecorded.is_empty() {
                missing += 1;
                println!(
                    "{} {terminal} {name}: unrecorded {}",
                    place(at),
                    list(unrecorded)
                );
            }
        }
        println!(
            "{wrong} differences, {missing} unrecorded changes, {} unreadable lines",
            self.unreadable.len()
        );
        wrong + missing + self.unreadable.len() + self.incomplete.len() == 0
    }
}

fn main() -> ExitCode {
    let files: Vec<String> = std::env::args().skip(1).collect();
    if files.is_empty() || files[0].starts_with('-') {
        eprintln!("Usage: replay FILE…");
        return ExitCode::from(2);
    }
    let (mut report, mut terminals) = (Report::default(), BTreeMap::new());
    for (number, path) in files.iter().enumerate() {
        let lines = File::open(path).and_then(|file| {
            for (index, line) in BufReader::with_capacity(1 << 20, file)
                .split(b'\n')
                .enumerate()
            {
                report.read(
                    (number, index + 1),
                    &String::from_utf8_lossy(&line?),
                    &mut terminals,
                );
            }
            Ok(())
        });
        if let Err(error) = lines {
            eprintln!("{path}: {error}");
            return ExitCode::from(2);
        }
    }
    for (terminal, events) in terminals {
        report.follow(&terminal, events);
    }
    if report.print(&files) {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
