//! The kinds of outside actions: how each one is done, and how to see that it was done already.

use std::fs::File;
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::process::CommandExt;
use std::process::Command;
use std::time::Duration;

use serde_json::{Value, json};

use crate::linear::Linear;
use crate::{MESSAGE, text};

const ACT: Duration = Duration::from_secs(90);
const LOOK: Duration = Duration::from_secs(30);

const COMMENT: &str = "mutation($input: CommentCreateInput!) {
    commentCreate(input:$input) { success comment { url } } }";
const FIND_COMMENT: &str = "query($id: ID!) {
    comments(first: 1, filter: {id: {eq: $id}}) { nodes { url issue { id } } } }";
const ATTACHMENT: &str = "mutation($input: AttachmentCreateInput!) {
    attachmentCreate(input:$input) { success } }";

/// Why an action was not done, or may not have been.
pub struct Trouble {
    pub words: String,
    pub reach: Reach,
}

/// How far an action got.
pub enum Reach {
    /// It never left this Mac.
    Nothing,
    /// The other side said no.
    Refused,
    Unknown,
}

/// What is needed to look or act again after a kill. All of it is in the effect's payload.
pub enum Action {
    Merge {
        folder: String,
        number: String,
        head: String,
        base: String,
    },
    Create {
        folder: String,
        branch: String,
        base: String,
        /// The number of the branch's newest pull request before this one.
        after: i64,
        title: String,
        body: String,
    },
    Close {
        folder: String,
        number: String,
    },
    /// The input of Linear's mutation, with an id that Meridian chose.
    Comment(Value),
    /// The input of Linear's mutation. The same URL on the same issue replaces the attachment.
    Attachment(Value),
}

impl Action {
    pub fn read(kind: &str, payload: &Value) -> meridian_common::Result<Action> {
        let get = |name| text(payload, name).map(str::to_owned);
        Ok(match kind {
            "github-merge" => Action::Merge {
                folder: get("folder")?,
                number: get("number")?,
                head: get("head")?,
                base: get("base")?,
            },
            "github-pull-create" => Action::Create {
                folder: get("folder")?,
                branch: get("branch")?,
                base: get("base")?,
                after: payload["after"]
                    .as_i64()
                    .ok_or("An outside action needs its after.")?,
                title: get("title")?,
                body: get("body")?,
            },
            "github-pull-close" => Action::Close {
                folder: get("folder")?,
                number: get("number")?,
            },
            "linear-comment" => {
                for name in ["id", "issueId"] {
                    get(name)?;
                }
                Action::Comment(payload.clone())
            }
            "linear-attachment" => {
                for name in ["url", "issueId"] {
                    get(name)?;
                }
                Action::Attachment(payload.clone())
            }
            _ => return Err(format!("Meridian has no outside action {kind}.").into()),
        })
    }

    pub fn on_linear(&self) -> bool {
        matches!(self, Action::Comment(_) | Action::Attachment(_))
    }

    /// Doing it again replaces what is there. So it needs no look, and asking for it again is a new action.
    pub fn replaces(&self) -> bool {
        matches!(self, Action::Attachment(_))
    }

    /// The result, if the action is done already. None: it is not, or nothing can show it and it may be done again.
    pub fn look(&self, linear: Option<&Linear>, claim: &File) -> Result<Option<Value>, Trouble> {
        let state = |folder, number, wanted| {
            let args = ["pr", "view", number, "--json", "state,url"];
            let found = parsed(&gh(folder, &args, LOOK, claim)?)?;
            Ok((found["state"] == wanted).then_some(found))
        };
        match self {
            Action::Merge { folder, number, .. } => state(folder, number, "MERGED"),
            Action::Close { folder, number } => state(folder, number, "CLOSED"),
            Action::Create {
                folder,
                branch,
                base,
                after,
                ..
            } => {
                let args = [
                    "pr",
                    "list",
                    "--head",
                    branch,
                    "--base",
                    base,
                    "--state",
                    "all",
                    "--json",
                    "url,number,state,isCrossRepository",
                    "--limit",
                    "1000",
                ];
                let found = parsed(&gh(folder, &args, LOOK, claim)?)?;
                // One that was closed or merged since was opened too. gh compares only the branch's name, so a fork's
                // is among them, and one that does not say where it is from counts as a fork's.
                let ours = |pull: &&Value| {
                    pull["isCrossRepository"] == false
                        && (pull["state"] == "OPEN" || pull["number"].as_i64() > Some(*after))
                };
                Ok(found.as_array().into_iter().flatten().find(ours).cloned())
            }
            Action::Comment(input) => {
                let answer = ask(linear, FIND_COMMENT, json!({"id": input["id"]}), claim)?;
                let found = answer["comments"]["nodes"].get(0);
                let found = found.filter(|found| found["issue"]["id"] == input["issueId"]);
                Ok(found.map(|found| json!({"url": found["url"]})))
            }
            Action::Attachment(_) => Ok(None),
        }
    }

    pub fn act(&self, linear: Option<&Linear>, claim: &File) -> Result<Value, Trouble> {
        match self {
            Action::Merge {
                folder,
                number,
                head,
                base,
            } => {
                // It may have changed since the caller looked.
                let args = ["pr", "view", number, "--json", "baseRefName"];
                let refused = |words| Trouble {
                    words,
                    reach: Reach::Nothing,
                };
                let found = gh(folder, &args, LOOK, claim).and_then(|out| parsed(&out));
                let found = found.map_err(|trouble| refused(trouble.words))?;
                let target = found["baseRefName"].as_str().unwrap_or_default();
                if target != base {
                    return Err(refused(format!(
                        "PR #{number} targets {target}, not the epic branch {base}. Retarget it first."
                    )));
                }
                // GitHub refuses the merge if anything was pushed after this head.
                let args = [
                    "pr",
                    "merge",
                    number,
                    "--squash",
                    "--match-head-commit",
                    head,
                ];
                gh(folder, &args, ACT, claim)?;
                Ok(json!({"state": "MERGED"}))
            }
            Action::Create {
                folder,
                branch,
                base,
                title,
                body,
                ..
            } => {
                let args = [
                    "pr", "create", "--draft", "--base", base, "--head", branch, "--title", title,
                    "--body", body,
                ];
                let url = gh(folder, &args, ACT, claim)?;
                Ok(json!({"url": url.trim()}))
            }
            Action::Close { folder, number } => {
                gh(folder, &["pr", "close", number], ACT, claim)?;
                Ok(json!({"state": "CLOSED"}))
            }
            Action::Comment(input) => {
                let made = ask(linear, COMMENT, json!({"input": input}), claim)?;
                let made = accepted(
                    &made["commentCreate"],
                    "Linear could not post the question.",
                )?;
                Ok(json!({"url": made["comment"]["url"]}))
            }
            Action::Attachment(input) => {
                let made = ask(linear, ATTACHMENT, json!({"input": input}), claim)?;
                accepted(
                    &made["attachmentCreate"],
                    "Linear could not save the review handoff.",
                )?;
                Ok(json!({}))
            }
        }
    }
}

/// One plain line for the owner about an effect that failed, or that may have been done.
pub fn line(kind: &str, payload: &Value, unknown: bool, error: &str) -> String {
    let get = |name| payload[name].as_str().unwrap_or_default();
    if kind == MESSAGE {
        let agent = get("agent");
        return if unknown {
            format!(
                "A message may not have reached {agent}. Meridian does not send it again: look in its terminal."
            )
        } else {
            format!("A message to {agent} was not typed.")
        };
    }
    let (what, done) = match kind {
        "github-merge" => (format!("PR #{}", get("number")), "merged"),
        "github-pull-create" => (format!("the pull request from {}", get("branch")), "opened"),
        "github-pull-close" => (format!("PR #{}", get("number")), "closed"),
        "linear-comment" => ("the question".into(), "posted to Linear"),
        _ => ("the review".into(), "shared on Linear"),
    };
    let error = error.split_whitespace().collect::<Vec<_>>().join(" ");
    let why: String = error.chars().take(300).collect();
    let line = if unknown {
        format!("Meridian does not know whether {what} was {done}: {why}")
    } else {
        format!("{what} was not {done}: {why}")
    };
    line[..1].to_uppercase() + &line[1..]
}

/// A program that holds the claim for as long as it runs, also when this process is killed.
pub fn program(name: &str, claim: &File) -> Command {
    let (mut command, claim) = (Command::new(name), claim.as_raw_fd());
    // SAFETY: only a system call that is allowed between fork and exec, on a file that is open until the program ends.
    unsafe {
        command.pre_exec(move || match libc::fcntl(claim, libc::F_SETFD, 0) {
            -1 => Err(io::Error::last_os_error()),
            _ => Ok(()),
        })
    };
    command
}

fn gh(folder: &str, args: &[&str], limit: Duration, claim: &File) -> Result<String, Trouble> {
    let mut command = program("gh", claim);
    let done = meridian_common::run(command.args(args).current_dir(folder), b"", limit).map_err(
        |error| {
            let late = error.kind() == io::ErrorKind::TimedOut;
            Trouble {
                words: if late {
                    error.to_string()
                } else {
                    format!("gh did not start in {folder}: {error}")
                },
                reach: if late { Reach::Unknown } else { Reach::Nothing },
            }
        },
    )?;
    let [out, err] =
        [&done.stdout, &done.stderr].map(|bytes| String::from_utf8_lossy(bytes).into_owned());
    if done.status.success() {
        return Ok(out);
    }
    let words = [err.trim(), out.trim()]
        .into_iter()
        .find(|words| !words.is_empty());
    let words = words.map_or_else(
        || format!("gh {} failed.", args[..2].join(" ")),
        str::to_owned,
    );
    let reach = Reach::Refused;
    Err(Trouble { words, reach })
}

fn parsed(out: &str) -> Result<Value, Trouble> {
    serde_json::from_str(out).map_err(|_| Trouble {
        words: "gh gave an answer that Meridian cannot read.".into(),
        reach: Reach::Unknown,
    })
}

fn ask(
    linear: Option<&Linear>,
    query: &str,
    variables: Value,
    claim: &File,
) -> Result<Value, Trouble> {
    let linear = linear.ok_or_else(|| Trouble {
        words: "Meridian has no Linear API key.".into(),
        reach: Reach::Nothing,
    })?;
    linear.ask(query, variables, claim)
}

fn accepted<'a>(made: &'a Value, words: &str) -> Result<&'a Value, Trouble> {
    if made["success"] == true {
        return Ok(made);
    }
    let (words, reach) = (words.into(), Reach::Refused);
    Err(Trouble { words, reach })
}
