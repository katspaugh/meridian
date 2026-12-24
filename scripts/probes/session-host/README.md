# Session host prototype

Throwaway. It answers one question for the stage 2 spec: can a small Rust process own a program's PTY and its screen, so
that a terminal opens with its content, and can its binary be replaced while the program runs?

It uses `libghostty-vt`, Ghostty's own terminal core, at a pinned commit, and speaks dtach's socket protocol.

- Build: Rust 1.100 and Zig 0.17.1 on `PATH`, then `cargo build --release` here (3 to 4 minutes the first time).
- `target/release/meridian-host-spike fidelity 120 40 FILE…` cuts recorded output at 40 points. At each one it compares
  the host's screen with a new client's, both screens, styles and modes included, again after both change their width,
  and again after both get the rest. `HARD=1` cuts wrapped lines at the width, and the comparison after the change fails.
- `mkdir work; python3 record.py "$PWD/vim.raw" 8 ':q!\r' vim -N some-file` records a program. A recording can hold
  private text: do not commit one.
- `python3 live.py target/release/meridian-host-spike 20` attaches to a real shell and asks for a new binary 20 times
  while it prints 40,000 lines (a request that arrives during another is merged into it). macOS terminals sometimes print `\r\r\n`; that happens without the host too.
  `NEXT=OTHER_BINARY` continues with another build.
- In the app's own terminal view: start hosts (and a dtach for comparison) with sockets in one folder, copy
  `HostPrototypeTests.swift` to `Tests/MeridianTests`, then
  `SPIKE=FOLDER KINDS=socket1,socket2 swift test --filter HostPrototype`. It prints the text each view shows.
