//! Actions outside Meridian, stored before they run, so that none is done twice.

use std::path::Path;

use meridian_common::Result;
use serde_json::Value;

pub fn call(_home: &Path, _command: &str, _input: Value) -> Option<Result<Value>> {
    None
}
