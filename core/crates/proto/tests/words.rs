use std::collections::HashSet;
use std::path::Path;

use meridian_proto::{FAMILIES, Reason, ReviewStatus, State, files};

#[test]
fn every_word_is_unique() {
    let mut types = HashSet::new();
    for family in FAMILIES {
        assert!(types.insert(family.swift), "{} is used twice", family.swift);
        let mut words = HashSet::new();
        let mut names = HashSet::new();
        for variant in family.variants {
            assert!(
                words.insert(variant.word),
                "{}: {:?} twice",
                family.rust,
                variant.word
            );
            assert!(
                names.insert(variant.name),
                "{}: {} twice",
                family.rust,
                variant.name
            );
            // The generators write words into string literals without escaping them.
            assert!(
                !variant.word.is_empty()
                    && variant
                        .word
                        .chars()
                        .all(|c| c.is_ascii_alphabetic() || c == ' '),
                "{}: {:?} needs escaping",
                family.rust,
                variant.word
            );
            assert_eq!(variant.word, variant.word.trim());
            assert!(
                !variant.doc.trim().is_empty(),
                "{}: {} has no doc",
                family.rust,
                variant.name
            );
        }
    }
}

#[test]
fn words_round_trip() {
    for state in State::ALL {
        assert_eq!(State::from_word(state.word()), Some(*state));
        let json = serde_json::to_string(state).unwrap();
        assert_eq!(json, format!("\"{}\"", state.word()));
        assert_eq!(serde_json::from_str::<State>(&json).unwrap(), *state);
    }
    for reason in Reason::ALL {
        assert_eq!(Reason::from_word(reason.word()), Some(*reason));
    }
    assert_eq!(State::from_word("Sleeping"), None);
    assert!(serde_json::from_str::<State>("\"Sleeping\"").is_err());
    assert_eq!(ReviewStatus::ChangesRequested.word(), "Changes requested");
    assert_eq!(State::NeedsYou.word(), "Needs you");
}

#[test]
fn the_generated_files_are_current() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    for (path, text) in files() {
        let written = std::fs::read_to_string(root.join(path)).unwrap_or_default();
        assert!(
            written == text,
            "{path} is not what the definitions generate: run `cargo run -p meridian-proto --bin generate` in core/"
        );
    }
}
