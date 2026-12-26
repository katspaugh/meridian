//! A terminal's subagents, as `subagents.discover` finds them: by their rows, and by the files that Claude Code keeps
//! beside the transcript of each conversation.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use meridian_proto::State;
use serde_json::{Value, json};

use crate::tables::Facts;

/// What a folder held, and each `.meta.json`, by path and the time and size they were read at.
#[derive(Default)]
pub struct Files {
    folders: HashMap<PathBuf, (SystemTime, Vec<String>)>,
    metas: HashMap<PathBuf, ((SystemTime, u64), Value)>,
}

impl Files {
    fn listing(&mut self, folder: &Path) -> Vec<String> {
        let Ok(changed) = fs::metadata(folder).and_then(|found| found.modified()) else {
            return Vec::new();
        };
        if let Some((read, names)) = self.folders.get(folder)
            && *read == changed
        {
            return names.clone();
        }
        let names: Vec<String> = fs::read_dir(folder)
            .into_iter()
            .flatten()
            .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
            .filter(|name| name.starts_with("agent-"))
            .collect();
        self.folders
            .insert(folder.to_owned(), (changed, names.clone()));
        names
    }

    fn meta(&mut self, file: &Path) -> Option<&Value> {
        let found = fs::metadata(file).ok()?;
        let key = (found.modified().ok()?, found.len());
        if self.metas.get(file).is_none_or(|(read, _)| *read != key) {
            let meta: Value = serde_json::from_slice(&fs::read(file).ok()?).ok()?;
            self.metas.insert(file.to_owned(), (key, meta));
        }
        self.metas.get(file).map(|(_, meta)| meta)
    }
}

/// Whether the owner may see a subagent in this state: `streams.streams` leaves the others out.
fn at_work(state: &str) -> bool {
    state == State::Working.word() || state == State::NeedsYou.word()
}

pub fn codex(facts: &Facts, terminal: &str, live: bool) -> Vec<Value> {
    let children = facts.children.iter();
    children
        .filter(|child| live && at_work(&child.state))
        .map(|child| {
            json!({"id": child.id, "title": child.title, "role": child.role, "state": child.state, "revision": "",
                   "terminalID": terminal})
        })
        .collect()
}

struct Record {
    session: String,
    agent: String,
    role: Option<String>,
    title: Option<String>,
    state: Option<String>,
    path: Option<String>,
}

pub fn claude(facts: &Facts, terminal: &str, live: bool, files: &mut Files) -> Vec<Value> {
    let activity = facts.activity.as_ref();
    let Some(session) = activity.and_then(|row| row.session.as_deref()) else {
        return Vec::new();
    };
    if !live {
        return Vec::new(); // Offline, all of them.
    }
    let mut records: Vec<Record> = (facts.agents.iter())
        .map(|row| Record {
            session: row.session.clone(),
            agent: row.agent.clone(),
            role: row.role.clone(),
            title: None,
            state: Some(row.state.clone()),
            path: row.path.clone(),
        })
        .collect();
    // Those of an earlier conversation are offline.
    let transcript = (activity.and_then(|row| row.transcript.as_deref()))
        .filter(|path| !path.is_empty())
        .or_else(|| facts.sessions.get(session).map(String::as_str));
    if let Some(transcript) = transcript {
        let folder = Path::new(transcript).with_extension("").join("subagents");
        for name in files.listing(&folder) {
            let about = name.ends_with(".meta.json");
            if !about && !name.ends_with(".jsonl") {
                continue;
            }
            let agent = name["agent-".len()..].split('.').next().unwrap_or_default();
            let known = |record: &Record| record.session == session && record.agent == agent;
            let at = records.iter().position(known).unwrap_or_else(|| {
                records.push(Record {
                    session: session.to_owned(),
                    agent: agent.to_owned(),
                    role: None,
                    title: None,
                    state: None,
                    path: None,
                });
                records.len() - 1
            });
            let record = &mut records[at];
            let file = folder.join(&name);
            if !about {
                record.path = Some(file.to_string_lossy().into_owned());
                continue;
            }
            let Some(meta) = files.meta(&file) else {
                continue;
            };
            let word = |name: &str| meta.get(name).and_then(Value::as_str).map(str::to_owned);
            record.title = word("description");
            record.role = word("agentType")
                .filter(|role| !role.is_empty())
                .or(record.role.take());
            match meta.get("finished") {
                Some(Value::Bool(true)) => record.state = Some(State::Finished.word().to_owned()),
                Some(Value::Bool(false)) if record.state.is_none() => {
                    record.state = Some(State::Working.word().to_owned());
                }
                _ => {}
            }
        }
    }
    records
        .into_iter()
        .filter(|record| record.session == session && record.state.as_deref().is_some_and(at_work))
        .map(|record| {
            let role = (record.role.filter(|role| !role.is_empty())).unwrap_or("Subagent".into());
            let title = record.title.filter(|title| !title.is_empty());
            let title = title.unwrap_or_else(|| {
                let from = record.agent.chars().count().saturating_sub(6);
                let end: String = record.agent.chars().skip(from).collect();
                format!("{role} · {end}")
            });
            let revision = record.path.as_deref().and_then(changed).unwrap_or_default();
            json!({"id": format!("{}/{}", record.session, record.agent), "title": title, "role": role,
                   "state": record.state, "path": record.path, "revision": revision, "terminalID": terminal})
        })
        .collect()
}

/// When the file last changed, in nanoseconds.
fn changed(path: &str) -> Option<String> {
    let changed = fs::metadata(path).ok()?.modified().ok()?;
    Some(
        changed
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_nanos()
            .to_string(),
    )
}
