import fcntl
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from a2qlinux import config, desktop as d, launcher


class LauncherPidTest(unittest.TestCase):
    """The desktop entry signals only a process that really is the launcher."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self.tmp.name) / ".lock"

    def tearDown(self):
        self.tmp.cleanup()

    def test_pid_of_a_running_launcher(self):
        launcher = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "-m", "a2qlinux.launcher"])
        try:
            # Until the child has exec'd, its /proc cmdline is still this runner's.
            deadline = time.monotonic() + 2
            while (b"a2qlinux.launcher" not in Path(f"/proc/{launcher.pid}/cmdline").read_bytes()
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            self.lock.write_text(f"{launcher.pid}\n")
            self.assertEqual(d.launcher_pid(self.lock), launcher.pid)
        finally:
            launcher.kill()
            launcher.wait()

    def test_pid_of_a_launcher_started_as_a2qlinux_run(self):
        script = Path(self.tmp.name) / "bin" / "a2qlinux-run"
        script.parent.mkdir()
        script.write_text("import time\ntime.sleep(30)\n")
        launcher = subprocess.Popen([sys.executable, str(script)])
        try:
            deadline = time.monotonic() + 2
            while (b"a2qlinux-run" not in Path(f"/proc/{launcher.pid}/cmdline").read_bytes()
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            self.lock.write_text(f"{launcher.pid}\n")
            self.assertEqual(d.launcher_pid(self.lock), launcher.pid)
        finally:
            launcher.kill()
            launcher.wait()

    def test_pid_of_another_program_is_refused(self):
        self.lock.write_text(f"{os.getpid()}\n")       # this test runner, not the launcher
        self.assertIsNone(d.launcher_pid(self.lock))

    def test_empty_or_missing_lock_gives_none(self):
        self.assertIsNone(d.launcher_pid(self.lock))
        self.lock.write_text("")                        # what launchers before the PID was written leave
        self.assertIsNone(d.launcher_pid(self.lock))


class TerminalTest(unittest.TestCase):
    """The status window opens in the first terminal found, with that terminal's own option."""

    def which(self, *installed):
        return lambda name: f"/usr/bin/{name}" if name in installed else None

    def test_konsole_first_when_several_are_installed(self):
        command = d.terminal_command(["bash", "-c", "x"], self.which("xterm", "gnome-terminal", "konsole"))
        self.assertEqual(command, ["/usr/bin/konsole", "-e", "bash", "-c", "x"])

    def test_each_terminal_gets_its_own_option(self):
        for name, option in d.TERMINALS:
            with self.subTest(name):
                self.assertEqual(d.terminal_command(["prog", "arg"], self.which(name)),
                                 [f"/usr/bin/{name}", *option, "prog", "arg"])

    def test_gnome_terminal_and_ptyxis_take_the_program_after_a_double_dash(self):
        self.assertEqual(d.terminal_command(["prog"], self.which("ptyxis"))[1:], ["--", "prog"])
        self.assertEqual(d.terminal_command(["prog"], self.which("gnome-terminal"))[1:], ["--", "prog"])

    def test_none_without_a_terminal(self):
        self.assertIsNone(d.terminal_command(["prog"], self.which()))


class DesktopStartTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = self.root / "config.toml"
        load = config.load
        self.enterContext(patch.object(config, "load", lambda: load(self.settings)))
        self.enterContext(patch.dict(os.environ, QUESTLOG_DIR=str(self.root)))
        self.directory = self.root / "proton-stream"
        self.lock = self.directory / ".lock"
        self.enterContext(patch.object(sys, "argv", ["a2qlinux"]))
        self.enterContext(patch.dict(os.environ, PATH=str(self.root)))
        self.refresh = self.enterContext(patch("a2qlinux.setup_desktop.refresh_entries"))
        self.execute = self.enterContext(patch.object(os, "execv"))
        self.notify = self.enterContext(patch.object(d, "notify"))

    def test_without_a_terminal_the_user_is_told_which_to_install(self):
        with patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(d.main(), 1)
        self.execute.assert_not_called()
        self.notify.assert_called_once()
        message, = self.notify.call_args.args
        self.assertIn("konsole", message)
        self.assertIn("xterm", message)

    def test_still_opens_the_terminal_by_default(self):
        terminal = self.root / "xterm"
        terminal.touch(mode=0o755)
        sys.argv.append("--close-with-game")
        d.main()
        self.execute.assert_called_once()
        executable, command = self.execute.call_args.args
        self.assertEqual(executable, str(terminal))
        self.assertEqual(command[:4], [str(terminal), "-e", "bash", "-c"])
        self.assertEqual(command[5:], [sys.executable, "-m", "a2qlinux.launcher", "--close-with-game"])

    def test_terminal_opens_before_importing_launcher_dependencies(self):
        terminal = self.root / "xterm"
        terminal.touch(mode=0o755)
        with patch.dict(sys.modules, {"a2qlinux.launcher": None, "a2qlinux.focus": None}):
            d.main()
        self.assertEqual(self.execute.call_args.args[0], str(terminal))

    def test_config_error_before_the_log_location_is_known_still_notifies(self):
        with (patch.object(config, "load", side_effect=ValueError("test settings failure")),
              patch.object(launcher, "notify") as notify,
              patch.object(launcher, "LOG_FILE", launcher.LogFile())):
            with self.assertRaisesRegex(ValueError, "test settings failure"):
                d.main()
        self.execute.assert_not_called()
        notify.assert_called_once()
        self.assertNotIn("launcher.log", notify.call_args.args[0])

    def test_menu_starts_the_launcher_directly_when_the_terminal_is_disabled(self):
        self.settings.write_text("show_terminal = false\n")
        d.main()
        self.execute.assert_called_once_with(
            sys.executable, [sys.executable, "-m", "a2qlinux.launcher", f"--no-status-window={self.directory}"])
        self.notify.assert_not_called()

    def test_steam_keeps_launcher_options_but_consumes_for_game(self):
        self.settings.write_text("show_terminal = false\n")
        options = ["--close-with-game", "--game-proton=/opt/Proton%20Experimental"]
        sys.argv.extend(["--for-game", *options])
        d.main()
        self.execute.assert_called_once_with(
            sys.executable, [sys.executable, "-m", "a2qlinux.launcher", f"--no-status-window={self.directory}", *options])

    def test_an_existing_launcher_still_receives_the_menu_or_steam_signal(self):
        self.settings.write_text("show_terminal = false\n")
        for options, expected in (([], signal.SIGUSR1), (["--for-game"], signal.SIGUSR2)):
            with (self.subTest(options=options),
                  patch.object(d, "launcher_running", return_value=True),
                  patch.object(d, "launcher_pid", return_value=1234),
                  patch.object(d, "HANDOVER_WAIT", 0),
                  patch.object(os, "kill") as send):
                sys.argv[1:] = options
                self.assertEqual(d.main(), 0)
                send.assert_called_once_with(1234, expected)
                self.execute.assert_not_called()

    def test_start_retries_while_an_early_error_is_being_logged(self):
        self.settings.write_text("show_terminal = false\n")
        self.directory.mkdir()
        self.lock.write_text("1234\n")
        fd = launcher.session_lock(self.directory, publish_pid=False)
        with os.fdopen(fd, "rb") as held:
            self.assertEqual(self.lock.read_text(), "")
            with patch.object(time, "sleep", side_effect=lambda seconds: held.close()) as retry:
                d.main()
            retry.assert_called_once()
        self.execute.assert_called_once()
        self.notify.assert_not_called()

    def test_start_retries_before_the_writer_clears_a_stale_pid(self):
        self.settings.write_text("show_terminal = false\n")
        self.directory.mkdir()
        self.lock.write_text(f"{os.getpid()}\n")  # this test runner is not a launcher
        with self.lock.open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with patch.object(time, "sleep", side_effect=lambda seconds: held.close()) as retry:
                d.main()
            retry.assert_called_once()
        self.execute.assert_called_once()
        self.notify.assert_not_called()

    def test_busy_notification_waits_only_once_for_an_unverified_pid(self):
        self.settings.write_text("show_terminal = false\n")
        self.directory.mkdir()
        with self.lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with patch.object(time, "monotonic", return_value=0) as clock, patch.object(time, "sleep") as retry:
                def advance_clock(seconds):
                    clock.return_value += d.LOCK_WAIT

                retry.side_effect = advance_clock
                d.main()
            retry.assert_called_once()
        self.execute.assert_not_called()
        self.notify.assert_called_once()

    def test_diagnose_stays_read_only_when_the_terminal_is_disabled(self):
        self.settings.write_text("show_terminal = false\n")
        sys.argv.append("--diagnose")
        with patch("a2qlinux.diagnose.main", return_value=0) as diagnose:
            self.assertEqual(d.main(), 0)
            diagnose.assert_called_once_with(["--diagnose"])
        self.refresh.assert_not_called()
        self.execute.assert_not_called()

    def test_failed_background_exec_is_reported(self):
        self.settings.write_text("show_terminal = false\n")
        self.execute.side_effect = PermissionError("permission denied")
        with patch.object(sys, "stderr", io.StringIO()), patch.object(launcher, "notify") as notify:
            self.assertEqual(d.main(), 1)
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0], "Could not start A2Qlinux: permission denied")
        self.assertFalse(self.directory.exists())

    def test_failed_background_exec_logs_even_if_notification_fails(self):
        self.settings.write_text("show_terminal = false\n")
        (self.root / "Questlog.exe").touch()
        self.execute.side_effect = PermissionError("permission denied")
        with (patch.object(sys, "stderr", None), patch.object(os, "geteuid", return_value=1000),
              patch.object(launcher, "LOG_FILE", launcher.LogFile()),
              patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as send):
            self.assertEqual(d.main(), 1)
        saved = (self.directory / "launcher.log").read_text()
        self.assertIn("Traceback (most recent call last):", saved)
        self.assertIn("PermissionError: permission denied", saved)
        self.assertIn("Could not send a desktop notification", saved)
        send.assert_called_once()
        self.assertIn(str(self.directory / "launcher.log"), send.call_args.args[0][-1])
        self.assertFalse(d.launcher_running(self.lock))

    def test_closed_stderr_does_not_make_an_entry_warning_fatal(self):
        self.settings.write_text("show_terminal = false\n")
        self.refresh.side_effect = OSError("no desktop shortcut")
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "w") as stream, patch.object(sys, "stderr", stream):
            d.main()
        self.execute.assert_called_once()

    def test_unexpected_error_before_exec_is_reported_for_a_hidden_start(self):
        self.settings.write_text("show_terminal = false\n")
        error = ValueError("test menu entry exception")
        self.refresh.side_effect = error
        with patch("a2qlinux.launcher.report_unexpected_exception") as report:
            with self.assertRaisesRegex(ValueError, "test menu entry exception"):
                d.main()
        report.assert_called_once_with(error, self.directory)
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
