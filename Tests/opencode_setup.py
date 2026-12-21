"""Interactive setup fixture. Quit Meridian first. Inspect the installed sheet at each prompt."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

app = "/Applications/Meridian.app/Contents/MacOS/Meridian"
if subprocess.run(["pgrep", "-x", "Meridian"], capture_output=True).returncode == 0:
    raise SystemExit("Quit Meridian first.")
with tempfile.TemporaryDirectory(prefix="meridian-setup-") as directory:
    home = Path(directory)
    cli = home / ".local/bin/opencode"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\necho 'opencode v1.18.2'\n")
    cli.chmod(0o755)
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=directory, MERIDIAN_HOME=str(home / "meridian"),
               CODEX_HOME=str(home / ".codex"), TMPDIR=tempfile.gettempdir(), USER=os.environ["USER"])
    (home / ".codex").mkdir()
    with subprocess.Popen([app], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            print(app, process.pid, flush=True)
            input("OpenCode 1 fixture. Check that Continue is disabled. Press Return for OpenCode 2.\n")
            cli.unlink()
            cli.symlink_to(shutil.which("opencode"))
            print(subprocess.check_output([cli, "--version"], env=env, text=True).strip())
            input("Check that Continue is enabled. Press Return to add signed-out Codex.\n")
            codex = cli.with_name("codex")
            codex.symlink_to(shutil.which("codex"))
            auth = subprocess.run([codex, "login", "status"], env=env, capture_output=True, text=True)
            assert auth.returncode != 0, "Expected signed-out Codex in a fresh CODEX_HOME"
            print((auth.stdout + auth.stderr).strip(), flush=True)
            input("Check the agent warning and single Sign in button. Press Return to finish.\n")
        finally:
            if process.poll() is None:
                process.terminate()
