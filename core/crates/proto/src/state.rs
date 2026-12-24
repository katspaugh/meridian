//! The words that steer Meridian: what a terminal, a subagent or a workstream is doing, why it needs the owner, and
//! how far a review got. The database stores these words, so a word never changes once it is written: a new meaning
//! gets a new word, and older versions show it as it is.

/// Declares a family of words: a Rust enum with `ALL`, `word()` and `from_word()`, and its `FAMILY` for the generator.
macro_rules! words {
    (
        $(#[doc = $doc:literal])*
        family($swift:literal, $python_all:literal, open = $open:literal)
        pub enum $name:ident {
            $( $(#[doc = $variant_doc:literal])* $variant:ident = $word:literal, )+
        }
    ) => {
        $(#[doc = $doc])*
        #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
        pub enum $name {
            $( $(#[doc = $variant_doc])* $variant, )+
        }

        impl $name {
            pub const ALL: &[$name] = &[$($name::$variant),+];

            pub const FAMILY: crate::Family = crate::Family {
                rust: stringify!($name),
                swift: $swift,
                python_all: $python_all,
                open: $open,
                doc: concat!($($doc, "\n"),*),
                variants: &[$(crate::Variant {
                    name: stringify!($variant),
                    word: $word,
                    doc: concat!($($variant_doc, "\n"),*),
                }),+],
            };

            /// The word as the database, the bridge and the app's rows carry it.
            pub fn word(self) -> &'static str {
                match self {
                    $($name::$variant => $word,)+
                }
            }

            pub fn from_word(word: &str) -> Option<$name> {
                match word {
                    $($word => Some($name::$variant),)+
                    _ => None,
                }
            }
        }

        impl serde::Serialize for $name {
            fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                serializer.serialize_str(self.word())
            }
        }

        impl<'de> serde::Deserialize<'de> for $name {
            fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                let word = <std::borrow::Cow<'de, str>>::deserialize(deserializer)?;
                $name::from_word(&word).ok_or_else(|| {
                    serde::de::Error::unknown_variant(&word, &[$($word),+])
                })
            }
        }
    };
}

words! {
    /// What a terminal, a subagent or a workstream is doing. `activity.state`, `agents.state` and
    /// `codex_children.state` hold these words, and the bridge's rows carry them.
    family("AgentState", "STATES", open = true)
    pub enum State {
        /// Stopped for the owner: a question, a permission, an error or a limit. The reason says which.
        NeedsYou = "Needs you",
        /// Running a turn.
        Working = "Working",
        /// At an empty prompt.
        Ready = "Ready",
        /// Finished a turn, with a reply to read.
        Review = "Review",
        /// Its process is gone.
        Offline = "Offline",
        /// Registered, not started yet.
        Queued = "Queued",
        /// A question workstream's answer is ready.
        Answered = "Answered",
        /// A completed workstream.
        Done = "Done",
        /// A subagent that ended.
        Finished = "Finished",
        /// A subagent known only from its record, which says nothing of its state.
        Recorded = "Recorded",
    }
}

words! {
    /// Why a terminal needs the owner, or what Meridian does for it meanwhile. Stored in `activity_reasons`, and valid
    /// only while the terminal's detail is still the one it was written with.
    family("StateReason", "REASONS", open = false)
    pub enum Reason {
        /// The agent asked something.
        Question = "question",
        /// The agent waits for permission to use a tool.
        Permission = "permission",
        /// The agent stopped with an error.
        Error = "error",
        /// The agent reached a usage limit.
        Limit = "limit",
        /// Meridian is judging the agent's request; the owner is not needed yet.
        Reviewing = "reviewing",
    }
}

words! {
    /// How far one reviewer of a workstream review got (`workstream_reviewers.status`), and the review's overall stage.
    family("ReviewStatus", "REVIEW_STATUSES", open = true)
    pub enum ReviewStatus {
        /// Waiting for its turn.
        Queued = "Queued",
        /// Running.
        Reviewing = "Reviewing",
        /// Found nothing to change.
        Passed = "Passed",
        /// Found something to change.
        ChangesRequested = "Changes requested",
        /// Could not finish.
        Failed = "Failed",
        /// A stage only: a reviewer failed and none requested changes.
        Incomplete = "Incomplete",
        /// A stage only: a round whose findings an earlier version dropped (`workstream_reviews.delivered` 2).
        PreviousRevision = "Previous revision",
    }
}

words! {
    /// What a pull request needs from its author, as the bridge reads it from GitHub.
    family("PullAttention", "PULL_ATTENTION", open = false)
    pub enum PullAttention {
        /// A reviewer requested changes.
        ChangesRequested = "Changes requested",
        /// It no longer merges cleanly.
        MergeConflict = "Merge conflict",
    }
}

/// Every family, in the order the generated files list them.
pub const FAMILIES: &[crate::Family] = &[
    State::FAMILY,
    Reason::FAMILY,
    ReviewStatus::FAMILY,
    PullAttention::FAMILY,
];
