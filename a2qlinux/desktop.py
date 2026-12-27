#!/usr/bin/env python3
"""Start one launcher from the desktop, menu or Steam, optionally in a terminal.

Arguments are passed on to the launcher (a2qlinux.launcher), e.g. --close-with-game.

If the launcher (a2qlinux.launcher) is already running (its lock is held), no second one is
started; the running one is asked instead, by a signal to the PID in its lock
file:
  - from the icon or menu: SIGUSR1, "open Questlog's window" - which also calls
    off a quit chosen in our tray icon a moment before;
  - from the Steam launch option (--for-game; the game is starting):
    SIGUSR2, "keep Questlog running" - calls off such a quit, opens nothing.
If the launcher was just ending, it lets go of the lock instead of answering;
a new one is then started here.
"""

import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import traceback

from . import APP_NAME, ICON, config

# Terminals the status window can open in, first found wins, each with the
# option after which it takes a program and its arguments as separate words
# (from each one's manual). x-terminal-emulator is Debian's alternative for
# whichever terminal is installed; Debian policy requires it to take -e so.
TERMINALS = (
    ("konsole", ["-e"]),
    ("gnome-terminal", ["--"]),
    ("ptyxis", ["--"]),
    ("xfce4-terminal", ["-x"]),
    ("mate-terminal", ["-x"]),
    ("x-terminal-emulator", ["-e"]),
    ("xterm", ["-e"]),
)


def terminal_command(program, which=shutil.which):
    """The command that runs `program` (a list of words) in a new terminal window; None without a terminal."""
    for name, option in TERMINALS:
        found = which(name)
        if found:
            return [found, *option, *program]
    return None


LOCK_WAIT = 2  # seconds for a lock without a verified launcher PID


def acquire_launcher_lock(fd, lock, *, timeout=LOCK_WAIT):
    """Wait briefly for an early error writer to finish or a launcher to publish its PID."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            # A writer can still be clearing the PID left by the last run.
            if time.monotonic() >= deadline or launcher_pid(lock) is not None:
                raise
            time.sleep(0.05)


def launcher_running(lock, *, timeout=LOCK_WAIT):
    """True if the launcher (a2qlinux.launcher) holds its lock right now."""
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        acquire_launcher_lock(fd, lock, timeout=timeout)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


HANDOVER_WAIT = 10   # s for a launcher that was ending to let go of its lock


def launcher_pid(lock):
    """PID of the running launcher (a2qlinux.launcher), from its lock file; None if it cannot be told.

    Checked against the process's command line, so a stale or reused PID is
    never signalled. The launcher runs as `python -m a2qlinux.launcher` from
    the menu entry and as `python …/a2qlinux-run` when started in a terminal.
    """
    try:
        pid = int(lock.read_text().strip())
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return None
    ours = b"a2qlinux.launcher" in command or any(os.path.basename(arg) == b"a2qlinux-run" for arg in command)
    return pid if ours else None


def ask_running_launcher(game_starting, lock):
    """Signal the running launcher. True if it answers, False if it has just ended."""
    pid = launcher_pid(lock)
    if pid is None:
        if not launcher_running(lock, timeout=0):  # already waited, check for a release since then
            return False
        notify("A2Qlinux is busy. Try again in a few seconds.")
        return True
    try:
        os.kill(pid, signal.SIGUSR2 if game_starting else signal.SIGUSR1)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + HANDOVER_WAIT
    while time.monotonic() < deadline:
        if not launcher_running(lock):
            return False
        time.sleep(0.2)
    return True


def background_line(stream, text):
    """Write to the journal if available. A closed pipe must not stop a launch."""
    if stream is None:
        return
    try:
        # A buffered write to a broken pipe would fail again when Python exits.
        os.write(stream.fileno(), f"{text}\n".encode("utf-8", "replace"))
    except (OSError, ValueError):
        pass


def notify(text):
    try:
        subprocess.run(["notify-send", f"--app-name={APP_NAME}", f"--icon={ICON}", APP_NAME, text],
                       check=False, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        background_line(sys.stderr, f"a2qlinux: could not show a notification: {error}")


def main():
    if "--version" in sys.argv[1:]:          # answered here: passed on, it would open a terminal window
        from . import shown_version
        print(f"A2Qlinux {shown_version()}")
        return 0
    if "--diagnose" in sys.argv[1:]:        # read only; answered here like --version
        from .diagnose import main as diagnose
        return diagnose(sys.argv[1:])
    settings = None
    directory = None
    try:
        settings, _ = config.load()
        directory = settings.questlog_dir / "proton-stream"
        return start(settings.show_terminal, directory)
    except Exception as error:
        if settings is None or not settings.show_terminal:
            from .launcher import report_unexpected_exception
            report_unexpected_exception(error, directory)
        raise


def start(status_window, directory):
    def warn(text):
        background_line(sys.stderr, f"a2qlinux: {text}")

    try:
        from .setup_desktop import refresh_entries
        refresh_entries(warn)
    except (OSError, RuntimeError) as error:   # never in the way of starting Questlog
        warn(f"could not check the menu entry: {error}")
    # --for-game only tells who is asking; the launcher starts Questlog at once either way.
    for_game = "--for-game" in sys.argv[1:]
    options = [arg for arg in sys.argv[1:] if arg != "--for-game"]
    lock = directory / ".lock"
    if launcher_running(lock) and ask_running_launcher(for_game, lock):
        return 0
    launcher = [sys.executable, "-m", "a2qlinux.launcher"]
    if not status_window:
        try:
            return os.execv(launcher[0], [*launcher, f"--no-status-window={directory}", *options])
        except OSError as error:
            from .launcher import report_failure
            message = f"Could not start A2Qlinux: {error}"
            warn(message)
            report_failure(message, traceback.format_exc().rstrip(), directory)
            return 1

    # The window closes by itself when the launcher ends normally (Questlog
    # closed after the game); on an error it stays open until Enter, so the
    # message can be read.
    script = ('"$0" "$@"; code=$?; if [ $code -ne 0 ]; then echo; '
              'read -rp "A2Qlinux ended with code $code - press Enter to close. "; fi')
    command = terminal_command(["bash", "-c", script, *launcher, *options])
    if command is None:
        message = ("No terminal for the status window was found. Install one of: "
                   + ", ".join(name for name, _ in TERMINALS) + ".")
        warn(message)
        notify(message)
        return 1
    os.execv(command[0], command)


if __name__ == "__main__":
    sys.exit(main())
