//! meridian-host keeps a terminal's program and its screen, so a view that attaches later sees the screen at once.
pub mod screen;

pub type Error = Box<dyn std::error::Error + Send + Sync>;
pub type Result<T> = std::result::Result<T, Error>;
