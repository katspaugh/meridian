//! What an agent is told about how its worktree was prepared.

use serde_json::Value;

use crate::donor::{LINKED_DIRECTORIES, leaf};

pub fn guide(metadata: &Value) -> String {
    let names = |key: &str| -> Vec<&str> {
        metadata[key]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect()
    };
    let repository = metadata["repository"].as_str().unwrap_or_default();
    let mut text = String::new();
    let links = names("sharedLinks");
    if !links.is_empty() {
        text += &format!(
            "\nMeridian linked these ignored paths in this worktree to the original checkout at {repository}: {}. They \
             are shared with that checkout and other workstreams, so changes there affect all of them.",
            links.join(", ")
        );
        if links
            .iter()
            .any(|name| LINKED_DIRECTORIES.contains(&leaf(name)))
        {
            text += " Before any install or clean install (such as npm ci) in a folder with a linked node_modules, \
                     remove only the link with `rm node_modules`: no trailing slash and no -r, which would empty the \
                     original checkout's folder through the link.";
        }
    }
    let clones = names("clonedDirectories");
    if !clones.is_empty() {
        text += &format!(
            "\nMeridian cloned these ignored folders into this worktree from the original checkout at {repository}: {}. \
             They are separate copies, so installing, rebuilding or deleting there leaves that checkout and other \
             workstreams alone, with two limits. Any .env file inside is still a link to the original. And a build \
             cache or script can record absolute paths into the original checkout, as CMakeCache.txt does, which a tool \
             may then read or write: if a build mentions that checkout, delete the clone and rebuild. Links into the \
             original now lead to the same path in this worktree, and are broken if nothing is there; links to anywhere \
             outside it are unchanged. The copies match the original checkout, not necessarily this branch, so install \
             or rebuild when the lockfile differs.",
            clones.join(", ")
        );
        if clones.iter().any(|name| leaf(name) == ".venv") {
            text += " In a cloned .venv, activate, the commands in bin and editable installs were changed to use this \
                     worktree; scripts elsewhere in it were not.";
        }
    }
    if let Some(note) = metadata["worktreeSetupNote"]
        .as_str()
        .filter(|note| !note.is_empty())
    {
        text += &format!("\n{note} Tell the owner in your first reply.");
    }
    text
}
