use std::ffi::OsStr;
use std::io;
use std::path::Path;
use std::process::{Command, Output};
use std::time::Duration;

pub struct Git {
    program: &'static str,
}

impl Default for Git {
    fn default() -> Self {
        Git { program: "git" }
    }
}

impl Git {
    /// Another program in Git's place.
    #[cfg(test)]
    pub fn at(program: &Path) -> Self {
        Git {
            program: program.to_str().unwrap().to_owned().leak(),
        }
    }

    fn command<S: AsRef<OsStr>>(&self, folder: &Path, args: &[S]) -> Command {
        let mut command = Command::new(self.program);
        command.arg("-C").arg(folder).args(args);
        command.env("LC_ALL", "C").env("GIT_TERMINAL_PROMPT", "0");
        // The bridge sets a placeholder here, because these commands use no data folder.
        command.env_remove("MERIDIAN_HOME");
        command
    }

    pub fn run<S: AsRef<OsStr>>(&self, folder: &Path, args: &[S]) -> io::Result<Output> {
        self.command(folder, args).output()
    }

    /// Standard output without the white space around it, or None when Git fails.
    pub fn output(&self, folder: &Path, args: &[&str]) -> Option<String> {
        let done = self
            .run(folder, args)
            .ok()
            .filter(|done| done.status.success())?;
        Some(String::from_utf8_lossy(&done.stdout).trim().to_owned())
    }

    /// Like `output`, for a command that asks origin and is killed after `limit`.
    pub fn remote(&self, folder: &Path, args: &[&str], limit: Duration) -> Option<String> {
        let done = meridian_common::run(&mut self.command(folder, args), b"", limit).ok()?;
        done.status
            .success()
            .then(|| String::from_utf8_lossy(&done.stdout).trim().to_owned())
    }
}
