//! The sidebar's rows. The bridge builds them (`streams.streams`), and what the activity tables say of a terminal is put
//! into them here, as the bridge would do it now: its state, detail, reason, tool line and subagents, and what the row
//! makes of its terminals. Everything else stays as the bridge last said, also whether a terminal is alive and what
//! became of its review.
//!
//! `tables` reads, `merge` decides, `agents` looks at the subagents' files. None of them writes. `meridian feed` runs
//! them beside the bridge's `watch`; the core can run them in its own process later. `tests/python.rs` compares the
//! rows with those that Python builds.

mod agents;
pub mod merge;
pub mod tables;

pub use merge::Merger;
pub use tables::{Looker, Tables};
