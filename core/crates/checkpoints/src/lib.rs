//! Checkpoints of a worktree: capture, history, rewind and fork.

use std::path::Path;

use meridian_common::Result;
use serde_json::Value;

pub fn call(_home: &Path, _command: &str, _input: Value) -> Option<Result<Value>> {
    None
}
