use std::io::ErrorKind;
use std::process::Command;
use std::time::{Duration, Instant};

use meridian_common::run;

fn shell(script: &str) -> Command {
    let mut command = Command::new("/bin/sh");
    command.args(["-c", script]);
    command
}

#[test]
fn input_output_and_status_come_back_whole() {
    let input = vec![b'x'; 300_000];
    let done = run(
        &mut shell("cat; echo problem >&2; exit 3"),
        &input,
        Duration::from_secs(20),
    )
    .unwrap();
    assert_eq!(done.status.code(), Some(3));
    assert_eq!((done.stdout, done.stderr), (input, b"problem\n".to_vec()));
}

#[test]
fn a_program_that_ignores_its_input_is_no_error() {
    let done = run(&mut shell("exit 0"), &[0; 300_000], Duration::from_secs(20)).unwrap();
    assert!(done.status.success());
}

#[test]
fn the_limit_also_ends_what_the_program_started() {
    // The second one leaves a child that holds the output open.
    for script in ["sleep 30 & wait", "sleep 30 &"] {
        let start = Instant::now();
        let error = run(&mut shell(script), b"", Duration::from_millis(300)).unwrap_err();
        assert_eq!(error.kind(), ErrorKind::TimedOut);
        assert!(start.elapsed() < Duration::from_secs(10));
    }
}
