//! The command line, which copies dtach's where they overlap.
use std::ffi::OsString;
use std::path::PathBuf;

pub const USAGE: &str =
    "usage: meridian-host -n SOCKET [-r winch] COMMAND…   start a terminal in the background
       meridian-host -a SOCKET [-E] [-z] [-r winch]   attach this terminal
       meridian-host -p SOCKET                        pass standard input on
       meridian-host --replace SOCKET [BINARY]        replace a running host, keeping its program
       meridian-host --version";

#[derive(Debug, PartialEq, Eq)]
pub enum Command {
    Start {
        socket: PathBuf,
        command: Vec<OsString>,
    },
    Attach {
        socket: PathBuf,
        detach_key: Option<u8>,
        suspend: bool,
    },
    Push {
        socket: PathBuf,
    },
    Replace {
        socket: PathBuf,
        binary: Option<PathBuf>,
    },
    /// Internal: a newer binary takes over a running host. See replace.rs.
    Resume {
        state: PathBuf,
    },
    Version,
}

pub fn parse(args: &[OsString]) -> Result<Command, String> {
    let text = |a: &OsString| a.to_string_lossy().into_owned();
    let mode = args.first().map(text).ok_or_else(|| USAGE.to_owned())?;
    match mode.as_str() {
        "--version" | "-V" => return Ok(Command::Version),
        "--replace" => {
            let socket = args
                .get(1)
                .map(PathBuf::from)
                .ok_or_else(|| USAGE.to_owned())?;
            return Ok(Command::Replace {
                socket,
                binary: args.get(2).map(PathBuf::from),
            });
        }
        "--resume" => {
            return Ok(Command::Resume {
                state: args
                    .get(1)
                    .map(PathBuf::from)
                    .ok_or_else(|| USAGE.to_owned())?,
            });
        }
        "-n" | "-a" | "-p" => {}
        _ => return Err(USAGE.to_owned()),
    }
    let socket = args
        .get(1)
        .map(PathBuf::from)
        .ok_or_else(|| format!("{mode}: no socket given\n{USAGE}"))?;
    let (mut detach_key, mut suspend) = (Some(0x1c), true);
    let mut i = 2;
    // dtach's options: -e CHAR, -E, -r METHOD, -z, also joined as -Ez.
    while let Some(arg) = args.get(i).map(text) {
        if !arg.starts_with('-') || arg == "-" {
            break;
        }
        i += 1;
        if arg == "--" {
            break;
        }
        let mut letters = arg[1..].chars();
        while let Some(letter) = letters.next() {
            match letter {
                'E' => detach_key = None,
                'z' => suspend = false,
                'e' | 'r' => {
                    let rest: String = letters.by_ref().collect();
                    let value = if rest.is_empty() {
                        i += 1;
                        args.get(i - 1)
                            .map(text)
                            .ok_or_else(|| format!("-{letter} needs a value"))?
                    } else {
                        rest
                    };
                    if letter == 'e' {
                        detach_key = Some(control_key(&value)?);
                    } else if !matches!(value.as_str(), "none" | "ctrl_l" | "winch") {
                        return Err(format!("unknown redraw method {value}"));
                    }
                }
                other => return Err(format!("unknown option -{other}\n{USAGE}")),
            }
        }
    }
    let rest = args[i.min(args.len())..].to_vec();
    match mode.as_str() {
        "-n" if rest.is_empty() => Err(format!("-n: no command given\n{USAGE}")),
        "-n" => Ok(Command::Start {
            socket,
            command: rest,
        }),
        _ if !rest.is_empty() => Err(format!("{mode}: unexpected {}", text(&rest[0]))),
        "-a" => Ok(Command::Attach {
            socket,
            detach_key,
            suspend,
        }),
        _ => Ok(Command::Push { socket }),
    }
}

/// `^X` or a single character, as dtach's -e takes it.
fn control_key(value: &str) -> Result<u8, String> {
    let b = value.as_bytes();
    match b {
        [b'^', b'?'] => Ok(0x7f),
        [b'^', c] => Ok(c.to_ascii_uppercase() & 0x1f),
        [c] => Ok(*c),
        _ => Err(format!("-e: not a key: {value}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p(args: &[&str]) -> Result<Command, String> {
        parse(&args.iter().map(OsString::from).collect::<Vec<_>>())
    }

    #[test]
    fn reads_dtach_command_lines() {
        assert_eq!(
            p(&["-n", "/s", "-r", "winch", "/bin/sh", "-l"]).unwrap(),
            Command::Start {
                socket: "/s".into(),
                command: vec!["/bin/sh".into(), "-l".into()]
            }
        );
        assert_eq!(
            p(&["-a", "/s", "-E", "-z", "-r", "winch"]).unwrap(),
            Command::Attach {
                socket: "/s".into(),
                detach_key: None,
                suspend: false
            }
        );
        assert_eq!(
            p(&["-a", "/s", "-Ez"]).unwrap(),
            Command::Attach {
                socket: "/s".into(),
                detach_key: None,
                suspend: false
            }
        );
        assert_eq!(
            p(&["-a", "/s", "-e", "^A"]).unwrap(),
            Command::Attach {
                socket: "/s".into(),
                detach_key: Some(1),
                suspend: true
            }
        );
        assert_eq!(
            p(&["-p", "/s"]).unwrap(),
            Command::Push {
                socket: "/s".into()
            }
        );
        assert_eq!(
            p(&["--replace", "/s"]).unwrap(),
            Command::Replace {
                socket: "/s".into(),
                binary: None
            }
        );
        assert!(p(&["-n", "/s"]).is_err());
        assert!(p(&["-x"]).is_err());
        assert!(p(&[]).is_err());
    }
}
