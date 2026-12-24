//! The core, `meridian serve`. Today it runs only as a shadow: it follows the event log that Python writes, decides
//! every terminal's rows itself and reports where they differ. Nothing uses its rows, and it writes nothing of Python's.

pub mod judge;
pub mod server;
pub mod shadow;
pub mod status;
pub mod store;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
