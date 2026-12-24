//! Prints the data folder that the environment gives, or nothing when it is left to Python, for
//! `Tests/test_core_hook.py`.

use std::os::unix::ffi::OsStrExt;

fn main() -> std::io::Result<()> {
    let found = meridian_cli::home::find();
    let path = found
        .as_ref()
        .map_or(&[][..], |path| path.as_os_str().as_bytes());
    std::io::Write::write_all(&mut std::io::stdout(), path)
}
