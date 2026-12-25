use std::process::exit;
use std::{env, path::Path};

const USAGE: &str = "Use meridian hook KEY SESSION [question], call GROUP COMMAND, serve --shadow or shadow-status [--short].";

fn main() {
    let mut args = env::args_os().skip(1);
    let command = args.next().unwrap_or_default();
    if command == "hook" {
        exit(meridian_cli::hook::run(args.collect()));
    }
    let args: Vec<String> = args.map(|arg| arg.to_string_lossy().into_owned()).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let done = match (command.to_str(), args.as_slice()) {
        (Some("call"), [group, name]) => at_home(|home| meridian_cli::call::run(home, group, name)),
        (Some("serve"), ["--shadow"]) => at_home(meridian_core::server::shadow),
        // Without it the core would own the tables, which Python still writes.
        (Some("serve"), _) => {
            Err("The core runs only as a shadow yet: meridian serve --shadow.".into())
        }
        (Some("shadow-status"), []) => status(false),
        (Some("shadow-status"), ["--short"]) => status(true),
        _ => Err(USAGE.into()),
    };
    if let Err(error) = done {
        eprintln!("{error}");
        exit(1);
    }
}

fn status(short: bool) -> meridian_core::Result<()> {
    at_home(|home| {
        print!("{}", meridian_core::status::report(home, short)?);
        Ok(())
    })
}

fn at_home(run: impl FnOnce(&Path) -> meridian_core::Result<()>) -> meridian_core::Result<()> {
    run(&meridian_cli::home::find().ok_or("Meridian's data folder is not there yet.")?)
}
