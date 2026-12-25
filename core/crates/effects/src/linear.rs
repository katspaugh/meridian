//! Linear's API, through the system's curl: it uses the Mac's certificates, and it is stopped like every other program.

use std::fs::File;
use std::time::Duration;

use serde_json::{Value, json};

use crate::outside::{Reach, Trouble, program};

const LIMIT: Duration = Duration::from_secs(12);
/// curl's exit statuses for a name it cannot resolve and a server it cannot connect to.
const NOT_CONNECTED: [i32; 3] = [5, 6, 7];

pub struct Linear {
    key: String,
    url: String,
}

impl Linear {
    /// `{key, url}`, as the caller passed them on stdin.
    pub fn given(input: &Value) -> Option<Linear> {
        let text = |name: &str| input[name].as_str().filter(|text| !text.is_empty());
        Some(Linear {
            key: text("key")?.to_owned(),
            url: text("url")?.to_owned(),
        })
    }

    /// The `data` of the answer.
    pub fn ask(&self, query: &str, variables: Value, claim: &File) -> Result<Value, Trouble> {
        let trouble = |reach, words: &str| {
            let words = words.to_owned();
            Trouble { words, reach }
        };
        let body = json!({"query": query, "variables": variables}).to_string();
        // Everything goes through stdin, because other programs can read a program's arguments.
        let config = format!(
            "url = {}\nheader = {}\nheader = \"Content-Type: application/json\"\ndata-raw = {}\nwrite-out = \"\\n%{{http_code}}\"\n",
            quoted(&self.url),
            quoted(&format!("Authorization: {}", self.key)),
            quoted(&body),
        );
        let limit = LIMIT.as_secs().to_string();
        let mut curl = program("curl", claim);
        // -q: the user's own curl settings could write what is sent to a log. curl follows no redirect by itself.
        curl.args([
            "-q",
            "--silent",
            "--globoff",
            "--max-time",
            &limit,
            "--config",
            "-",
        ]);
        let unreachable = "Could not reach Linear. Check your connection and retry.";
        let done = meridian_common::run(&mut curl, config.as_bytes(), LIMIT * 2)
            .map_err(|_| trouble(Reach::Unknown, unreachable))?;
        if !done.status.success() {
            let sent = !done
                .status
                .code()
                .is_some_and(|code| NOT_CONNECTED.contains(&code));
            let reach = if sent { Reach::Unknown } else { Reach::Nothing };
            return Err(trouble(reach, unreachable));
        }
        let answer = String::from_utf8_lossy(&done.stdout);
        let (body, status) = answer.rsplit_once('\n').unwrap_or_default();
        match status {
            "200" => (),
            "401" | "403" => {
                let words =
                    "Linear denied access. Check the API key and its team permissions in Settings.";
                return Err(trouble(Reach::Refused, words));
            }
            "429" => {
                let words = "Linear's request limit was reached. Try again later.";
                return Err(trouble(Reach::Refused, words));
            }
            _ => {
                // A server that failed may have done it.
                let reach = if status.starts_with('5') {
                    Reach::Unknown
                } else {
                    Reach::Refused
                };
                let words = format!("Linear returned HTTP {status}. Retry the request.");
                return Err(trouble(reach, &words));
            }
        }
        let mut answer: Value =
            serde_json::from_str(&body.replace(&self.key, "(key)")).map_err(|_| {
                trouble(
                    Reach::Unknown,
                    "Linear's answer could not be read. Retry the request.",
                )
            })?;
        if let Some(error) = answer["errors"]
            .as_array()
            .and_then(|errors| errors.first())
        {
            let words = error["message"].as_str().filter(|words| !words.is_empty());
            return Err(trouble(
                Reach::Refused,
                words.unwrap_or("Linear rejected the request."),
            ));
        }
        Ok(answer["data"].take())
    }
}

/// A value in curl's config format. A line break in it would start a new setting.
fn quoted(value: &str) -> String {
    let mut quoted = String::from("\"");
    for c in value.chars() {
        match c {
            '\\' | '"' => quoted.extend(['\\', c]),
            '\n' => quoted.push_str("\\n"),
            '\r' => quoted.push_str("\\r"),
            '\0' => (),
            _ => quoted.push(c),
        }
    }
    quoted.push('"');
    quoted
}
