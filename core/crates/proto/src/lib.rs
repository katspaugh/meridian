//! Meridian's shared definitions. Types only, no I/O. The words are defined once here, in `state`, and
//! `cargo run -p meridian-proto --bin generate` writes them for the app (Swift), the bridge (Python) and the OpenCode
//! plugin (JavaScript). The generated files are committed, so building the app needs no Rust.

pub mod event;
pub mod state;

pub use event::{Activity, Agent, Decision, Line, Provider, Rows, Skipped};
pub use state::{FAMILIES, PullAttention, Reason, ReviewStatus, State};

/// One family of words, as the generator sees it.
pub struct Family {
    pub rust: &'static str,
    /// The Swift type's name, which must not collide with the app's own types.
    pub swift: &'static str,
    /// The Python tuple that holds every word of the family.
    pub python_all: &'static str,
    /// Whether a stored word may come from a newer Meridian. Swift then keeps an unknown word as it is.
    pub open: bool,
    pub doc: &'static str,
    pub variants: &'static [Variant],
}

pub struct Variant {
    pub name: &'static str,
    pub word: &'static str,
    pub doc: &'static str,
}

/// The generated files, by path from the repository's root.
pub fn files() -> Vec<(&'static str, String)> {
    vec![
        ("Sources/GeneratedStates.swift", swift()),
        ("Sources/generated_states.py", python()),
        ("Sources/opencode-plugin/generated_states.js", javascript()),
    ]
}

const HEADER: &str = "Generated from core/crates/proto/src/state.rs by `cargo run -p meridian-proto --bin generate`. \
                      Do not edit.";

fn lines(doc: &str) -> impl Iterator<Item = &str> {
    doc.lines().map(str::trim)
}

/// `NeedsYou` as `NEEDS_YOU`.
fn screaming(name: &str) -> String {
    let mut out = String::new();
    for (index, c) in name.chars().enumerate() {
        if c.is_uppercase() && index > 0 {
            out.push('_');
        }
        out.push(c.to_ascii_uppercase());
    }
    out
}

/// `NeedsYou` as `needsYou`.
fn camel(name: &str) -> String {
    let mut chars = name.chars();
    chars
        .next()
        .map(|first| first.to_ascii_lowercase().to_string() + chars.as_str())
        .unwrap_or_default()
}

pub fn python() -> String {
    let mut out = format!("\"\"\"{HEADER}\"\"\"\n");
    for family in FAMILIES {
        out += &format!("\n\nclass {}(str):\n    \"\"\"", family.rust);
        out += &lines(family.doc).collect::<Vec<_>>().join("\n    ");
        out += "\"\"\"\n";
        for variant in family.variants {
            out += &format!("    {} = \"{}\"\n", screaming(variant.name), variant.word);
        }
    }
    out += "\n\n";
    for family in FAMILIES {
        let names: Vec<String> = family
            .variants
            .iter()
            .map(|v| format!("{}.{}", family.rust, screaming(v.name)))
            .collect();
        out += &wrap(&format!("{} = (", family.python_all), &names, ")\n");
    }
    out
}

/// `start` and the items, separated by commas, in lines of at most 120 characters, then `end`.
fn wrap(start: &str, items: &[String], end: &str) -> String {
    let indent = " ".repeat(start.len());
    let mut out = start.to_string();
    let mut line = start.len();
    for (index, item) in items.iter().enumerate() {
        let last = index + 1 == items.len();
        let piece = format!("{item}{}", if last { "" } else { "," });
        if index > 0 {
            if line + 1 + piece.len() + end.trim_end().len() > 120 {
                out += &format!("\n{indent}");
                line = indent.len();
            } else {
                out.push(' ');
                line += 1;
            }
        }
        out += &piece;
        line += piece.len();
    }
    if items.len() == 1 {
        out.push(',');
    }
    out + end
}

pub fn javascript() -> String {
    let mut out = format!("// {HEADER}\n");
    for family in FAMILIES {
        out += "\n";
        for line in lines(family.doc) {
            out += &format!("// {line}\n");
        }
        out += &format!("export const {} = Object.freeze({{\n", family.rust);
        for variant in family.variants {
            out += &format!("  {}: \"{}\",\n", screaming(variant.name), variant.word);
        }
        out += "})\n";
    }
    out
}

fn swift_doc(out: &mut String, doc: &str, indent: &str) {
    for line in lines(doc) {
        *out += &format!("{indent}/// {line}\n");
    }
}

pub fn swift() -> String {
    let mut out = format!("// {HEADER}\n");
    for family in FAMILIES {
        out += "\n";
        swift_doc(&mut out, family.doc, "");
        if family.open {
            swift_open(&mut out, family);
        } else {
            swift_closed(&mut out, family);
        }
    }
    out
}

fn swift_closed(out: &mut String, family: &Family) {
    *out += &format!(
        "enum {}: String, Codable, CaseIterable, Hashable, Sendable {{\n",
        family.swift
    );
    for variant in family.variants {
        swift_doc(out, variant.doc, "    ");
        *out += &format!("    case {} = \"{}\"\n", camel(variant.name), variant.word);
    }
    *out += "}\n";
}

fn swift_open(out: &mut String, family: &Family) {
    let name = family.swift;
    *out += &format!("enum {name}: Hashable, Sendable {{\n");
    for variant in family.variants {
        swift_doc(out, variant.doc, "    ");
        *out += &format!("    case {}\n", camel(variant.name));
    }
    *out += "    /// A word this version does not know, kept as it was written: a newer Meridian may have written it.\n";
    *out += "    case unknown(String)\n\n";
    let known: Vec<String> = family
        .variants
        .iter()
        .map(|v| format!(".{}", camel(v.name)))
        .collect();
    *out += &format!(
        "    static let known: [{name}] = [{}]\n\n",
        known.join(", ")
    );
    *out += "    init(word: String) {\n        switch word {\n";
    for variant in family.variants {
        *out += &format!(
            "        case \"{}\": self = .{}\n",
            variant.word,
            camel(variant.name)
        );
    }
    *out += "        default: self = .unknown(word)\n        }\n    }\n\n";
    *out += "    var word: String {\n        switch self {\n";
    for variant in family.variants {
        *out += &format!(
            "        case .{}: return \"{}\"\n",
            camel(variant.name),
            variant.word
        );
    }
    *out += "        case .unknown(let word): return word\n        }\n    }\n\n";
    *out += "    /// By word, so that `.unknown` of a known word equals that word's case.\n";
    *out +=
        &format!("    static func == (a: {name}, b: {name}) -> Bool {{ a.word == b.word }}\n\n");
    *out += "    func hash(into hasher: inout Hasher) { hasher.combine(word) }\n}\n\n";
    *out += &format!("extension {name}: Codable {{\n");
    *out += "    init(from decoder: Decoder) throws {\n";
    *out += "        self.init(word: try decoder.singleValueContainer().decode(String.self))\n    }\n\n";
    *out += "    func encode(to encoder: Encoder) throws {\n";
    *out += "        var container = encoder.singleValueContainer()\n";
    *out += "        try container.encode(word)\n    }\n}\n";
}
