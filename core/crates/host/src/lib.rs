//! meridian-host keeps a terminal's program and its screen, so a view that attaches later sees the screen at once.
pub mod cli;
pub mod client;
pub mod packet;
pub mod pty;
pub mod replace;
pub mod screen;
pub mod server;

pub type Error = Box<dyn std::error::Error + Send + Sync>;
pub type Result<T> = std::result::Result<T, Error>;
