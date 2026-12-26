//! The core, `meridian serve`: the one writer of the tables that say what every terminal is doing. The app starts it, and
//! while the app is closed `meridian hook` stands in for it, one request at a time. It writes the event log too (`log`).
//! As a shadow, `--shadow`, it follows the event log that Python writes, decides every terminal's rows itself and reports
//! where they differ; nothing uses those rows, and it writes nothing of Python's.

pub mod command;
pub mod judge;
pub mod log;
pub mod owner;
pub mod server;
pub mod shadow;
pub mod status;
pub mod store;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
