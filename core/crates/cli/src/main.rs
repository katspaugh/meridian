use std::env;
use std::process::exit;

fn main() {
    let mut args = env::args_os().skip(1);
    if args.next().is_some_and(|command| command == "hook") {
        exit(meridian_cli::hook::run(args.collect()));
    }
    eprintln!("Use meridian hook KEY SESSION [question].");
    exit(1);
}
