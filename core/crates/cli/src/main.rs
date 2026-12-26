use std::process::exit;
use std::{env, path::Path};

const USAGE: &str = "Use meridian hook KEY SESSION [question], call GROUP COMMAND, feed SCRIPT, serve [--shadow], status or shadow-status.";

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
        (Some("feed"), [script]) => meridian_cli::feed::main(script),
        (Some("serve"), ["--shadow"]) => at_home(meridian_core::server::shadow),
        (Some("serve"), []) => at_home(meridian_core::server::owner),
        (Some("status"), []) => show(meridian_core::status::line),
        (Some("shadow-status"), []) => show(meridian_core::status::report),
        _ => Err(USAGE.into()),
    };
    if let Err(error) = done {
        eprintln!("{error}");
        exit(1);
    }
}

fn show(text: fn(&Path) -> meridian_core::Result<String>) -> meridian_core::Result<()> {
    at_home(|home| {
        print!("{}", text(home)?);
        Ok(())
    })
}

fn at_home(run: impl FnOnce(&Path) -> meridian_core::Result<()>) -> meridian_core::Result<()> {
    run(&meridian_cli::home::find().ok_or("Meridian's data folder is not there yet.")?)
}
