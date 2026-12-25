//! Project rules that apply to some tool calls or files only.

use std::path::Path;

use meridian_common::Result;
use serde_json::Value;

pub fn call(_home: &Path, _command: &str, _input: Value) -> Option<Result<Value>> {
    None
}
