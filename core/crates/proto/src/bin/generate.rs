//! Writes the generated Swift, Python and JavaScript files into the repository. CI runs it and then
//! `git diff --exit-code`, so a change to the words that is not generated fails there.

use std::path::Path;

fn main() -> std::io::Result<()> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    for (path, text) in meridian_proto::files() {
        let target = root.join(path);
        if std::fs::read_to_string(&target).ok().as_deref() != Some(text.as_str()) {
            std::fs::write(&target, text)?;
            println!("wrote {path}");
        }
    }
    Ok(())
}
