//! Replacing a running host with a newer binary, keeping the program, the screen and the views.
use crate::{Result, server::Server};
use std::path::Path;

pub fn request(_socket: &Path, _binary: Option<&Path>) -> Result<()> {
    Err("--replace is not there yet".into())
}

pub fn resume(_state: &Path) -> Result<()> {
    Err("--resume is not there yet".into())
}

pub fn hand_over(_server: &mut Server) -> Result<()> {
    Err("replacing is not there yet".into())
}
