use meridian_host::{cli, client, replace, server};
use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let command = match cli::parse(&args) {
        Ok(c) => c,
        Err(message) => {
            eprintln!("{message}");
            return ExitCode::FAILURE;
        }
    };
    let result = match command {
        cli::Command::Version => {
            println!(
                "meridian-host {} protocol {}",
                env!("CARGO_PKG_VERSION"),
                meridian_host::packet::PROTOCOL
            );
            Ok(())
        }
        cli::Command::Start { socket, command } => server::start(&socket, &command),
        cli::Command::Push { socket } => client::push(&socket),
        cli::Command::Attach {
            socket,
            detach_key,
            suspend,
        } => client::attach(&socket, detach_key, suspend),
        cli::Command::Replace { socket, binary } => replace::request(&socket, binary.as_deref()),
        cli::Command::Resume { state } => replace::resume(&state),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("meridian-host: {e}");
            ExitCode::FAILURE
        }
    }
}
