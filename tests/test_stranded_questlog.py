"""A dead Chromium leader can leave a mapped X window and a blocked Wine start.exe."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from a2qlinux import launcher as q
from a2qlinux import proton
from tests.test_questlog_recovery import QuestlogRecoveryFixture


class StrandedProcessTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.prefix = root / "pfx"
        self.prefix.mkdir()
        state = root / "proton-stream"
        state.mkdir()
        self.session = q.QuestlogSession(proton.Wine(self.prefix, []), state)
        self.session.claim("test-bridge")
        self.exe = root / "Questlog.exe"
        self.marker = state / "questlog-1-2.exit"
        self.marker.touch()
        self.env = (f"WINEPREFIX={self.prefix}\0QUESTLOG_PROTON_BRIDGE=test-bridge\0"
                    f"A2QLINUX_QUESTLOG_EXIT={self.marker}\0")
        status = f"Uid:\t{os.getuid()}\n"
        self.files = {
            "/proc/101/status": status + "State:\tZ (zombie)\nThreads:\t59\n",
            "/proc/101/task/104/status": status + "State:\tS (sleeping)\nTgid:\t101\n",
            "/proc/101/task/104/cmdline": "Z:" + str(self.exe).replace("/", "\\") + "\0",
            "/proc/101/task/104/environ": self.env,
            "/proc/201/status": status + "State:\tS (sleeping)\n",
            "/proc/201/cmdline": f"python3\0/proton/proton\0runinprefix\0{self.exe}\0--no-sandbox\0",
            "/proc/201/environ": self.env,
            "/proc/201/task/201/children": "202 ",
            "/proc/202/status": status + "State:\tS (sleeping)\nPPid:\t201\n",
            "/proc/202/cmdline": f"start.exe\0/exec\0{self.exe}\0",
            "/proc/202/environ": self.env,
        }
        self.enterContext(mock.patch.object(q, "_read", side_effect=lambda path, *a: self.files.get(str(path), "")))
        self.enterContext(mock.patch.object(q, "os", wraps=os))
        q.os.scandir.return_value = [Path(str(pid)) for pid in (101, 201, 202)]
        q.os.listdir.return_value = ["101", "104"]
        q.os.stat = mock.Mock(return_value=mock.Mock(st_nlink=4))
        q.os.pidfd_open.return_value = 55
        q.os.close = mock.Mock()
        self.send = self.enterContext(mock.patch.object(q.signal, "pidfd_send_signal"))
        self.enterContext(mock.patch.object(q, "log"))

    def test_single_threaded_empty_commands_do_not_need_a_status_read(self):
        q.os.stat.return_value.st_nlink = 3
        self.files.pop("/proc/101/task/104/cmdline")
        self.assertFalse(self.session.pids())
        self.assertNotIn(mock.call("/proc/101/status"), q._read.call_args_list)

    def test_worker_running_a_renamed_link_only_prevents_replacing_the_executable(self):
        q.os.scandir.return_value = [Path("101")]
        self.exe.touch()
        other = self.prefix.parent / "other"
        other.mkdir()
        link = other / "meter.exe"
        link.symlink_to(self.exe)
        task = "/proc/101/task/104"
        self.files[f"{task}/cmdline"] = "Z:" + str(link).replace("/", "\\") + "\0"
        self.files[f"{task}/environ"] = f"WINEPREFIX={other}\0"
        self.assertFalse(self.session.pids())
        self.assertFalse(self.session.owns(101))
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(self.exe)
        self.session.require_idle(other / "Questlog.exe")
        self.send.assert_not_called()

    def test_losing_one_verified_worker_does_not_make_the_group_idle(self):
        q.os.scandir.return_value = [Path("101")]
        q.os.listdir.return_value = ["101", "104", "105"]
        first = "/proc/101/task/104"
        for field in ("cmdline", "environ", "status"):
            self.files[f"/proc/101/task/105/{field}"] = self.files[f"{first}/{field}"]

        def read(path, *args):
            if path == f"{first}/status":
                self.files.pop(f"{first}/cmdline", None)
                self.files.pop(f"{first}/environ", None)
            return self.files.get(path, "")

        q._read.side_effect = read
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(self.exe)
        self.assertEqual(self.session.pids(), {101})
        self.send.assert_not_called()

    def test_dead_leader_is_signalled_through_its_group_only_after_worker_verification(self):
        self.assertEqual(self.session.pids(), {101})
        self.assertTrue(self.session.owns(101))
        self.assertFalse(q.questlog_main(101))
        q.signal_questlog({101}, q.signal.SIGTERM, self.session)
        q.os.pidfd_open.assert_called_once_with(101)
        self.send.assert_called_once_with(55, q.signal.SIGTERM)

    def test_main_dying_during_failed_end_session_still_counts_as_a_crash(self):
        with mock.patch.object(q, "run_ctl", return_value=1), mock.patch.object(q, "wait_for_questlog_exit") as wait:
            self.assertFalse(q.close_questlog(self.session, self.session.log_path, {101}))
            wait.assert_not_called()

    def test_foreign_worker_blocks_recovery_without_signalling_it(self):
        self.files["/proc/101/task/104/environ"] = self.env.replace("test-bridge", "foreign")
        with self.assertRaises(RuntimeError):
            self.session.require_owned(self.session.pids())
        q.signal_questlog({101}, q.signal.SIGTERM, self.session)
        self.send.assert_not_called()

    def test_inherited_bridge_and_marker_do_not_cover_another_executable(self):
        self.files["/proc/101/task/104/cmdline"] = "Z:\\other\\Questlog.exe\0"
        self.assertFalse(self.session.owns(101))
        q.signal_questlog({101}, q.signal.SIGTERM, self.session)
        self.send.assert_not_called()

    def test_legacy_browser_image_is_rechecked_before_every_signal(self):
        self.legacy_launch()
        self.assertTrue(self.session.adopt_legacy(self.exe, {101}))
        self.files["/proc/101/task/104/cmdline"] = "Z:\\other\\Questlog.exe\0"
        q.signal_questlog({101}, q.signal.SIGTERM, self.session)
        self.send.assert_not_called()

    def test_copied_fingerprint_does_not_authorise_another_installations_workers(self):
        state = self.session.path.parent / "copy" / "proton-stream"
        state.mkdir(parents=True)
        (state / ".bridge-id").write_bytes(self.session.path.read_bytes())
        copy = q.QuestlogSession(self.session.wine, state)
        self.assertFalse(copy.owns(101))
        q.signal_questlog({101}, q.signal.SIGTERM, copy)
        self.send.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "ownership"):
            q.recover_previous(copy, state.parent / "Questlog.exe")

    def test_invalid_marker_cannot_authorise_cleanup_with_a_matching_bridge(self):
        for name in ("other.exit", "questlog.exit", "questlog-22.exit", "questlog-a-b.exit"):
            with self.subTest(name=name):
                self.files["/proc/101/task/104/environ"] = self.env.replace(self.marker.name, name)
                self.assertFalse(self.session.owns(101))

    def test_diagnostics_recognise_the_worker_bridge_when_the_leader_is_dead(self):
        from a2qlinux import diagnose
        results = []
        with mock.patch.object(q, "game_processes", return_value={"questlog.exe": {101}, "aion2.exe": set()}):
            diagnose.check_running(results, q.APPID, self.prefix)
        self.assertIn("Questlog runs with the bridge", results[1][1])

    def test_worker_losing_ownership_after_the_first_scan_is_not_signalled(self):
        def replace(pid):
            self.files["/proc/101/task/104/environ"] = self.env.replace("test-bridge", "foreign")
            return 55

        pids = self.session.require_owned(self.session.pids())
        q.os.pidfd_open.side_effect = replace
        q.signal_questlog(pids, q.signal.SIGTERM, self.session)
        self.send.assert_not_called()

    def test_no_live_worker_or_unrelated_program_is_ignored(self):
        self.files["/proc/101/task/104/cmdline"] = "AION2.exe\0"
        self.assertFalse(self.session.pids())
        self.files.pop("/proc/101/task/104/cmdline")
        self.assertFalse(self.session.pids())

    def release(self):
        self.files.pop("/proc/101/task/104/cmdline", None)
        launch = mock.Mock(executable=self.exe, exit_file=self.marker)
        launch.wait.side_effect = [q.subprocess.TimeoutExpired("Questlog", 5), 241]
        q.finish_previous_launch(launch, self.session)

    def test_only_the_finished_invocations_stuck_start_process_is_released(self):
        self.release()
        q.os.pidfd_open.assert_called_once_with(202)
        self.send.assert_called_once_with(55, q.signal.SIGTERM)

    def simulate_waiter_exit(self):
        def finish(fd, sig):
            if fd == 101:
                self.files.pop("/proc/101/task/104/cmdline")
            elif fd == 202:
                self.files.pop("/proc/201/cmdline")
                self.files[str(self.marker)] = "241\n"

        q.os.pidfd_open.side_effect = lambda pid: pid
        self.send.side_effect = finish

    def test_next_launcher_recovers_the_dead_leader_and_its_verified_waiter(self):
        self.simulate_waiter_exit()
        with mock.patch.object(q.time, "monotonic", side_effect=range(100)), mock.patch.object(q.time, "sleep"):
            q.recover_previous(self.session, self.exe)
        self.assertEqual(self.send.call_args_list, [mock.call(101, q.signal.SIGTERM),
                                                    mock.call(202, q.signal.SIGTERM)])
        self.assertFalse(self.marker.exists())

    def test_second_orphan_appearing_while_settling_keeps_its_own_waiter_evidence(self):
        second = self.marker.with_name("questlog-1-3.exit")
        second.touch()
        env = self.env.replace(str(self.marker), str(second))
        now = 0.0
        q.os.scandir.return_value = [Path(str(pid)) for pid in (101, 102, 201, 202, 301, 302)]
        q.os.pidfd_open.side_effect = lambda pid: pid
        status = self.files["/proc/201/status"]
        self.files.update({
            "/proc/301/status": status,
            "/proc/301/cmdline": self.files["/proc/201/cmdline"],
            "/proc/301/environ": env,
            "/proc/301/task/301/children": "302 ",
            "/proc/302/status": status + "PPid:\t301\n",
            "/proc/302/cmdline": self.files["/proc/202/cmdline"],
            "/proc/302/environ": env,
        })

        def advance(seconds):
            nonlocal now
            now += seconds
            if now >= 0.5 and "/proc/102/status" not in self.files:
                self.files["/proc/102/status"] = status
                self.files["/proc/102/cmdline"] = f"{self.exe}\0--type=renderer\0"
                self.files["/proc/102/environ"] = env

        def finish(fd, sig):
            if fd in (101, 102):
                task = "101/task/104" if fd == 101 else "102"
                self.files.pop(f"/proc/{task}/cmdline")
            elif fd in (202, 302):
                self.files.pop(f"/proc/{fd-1}/cmdline")
                self.files[str(self.marker if fd == 202 else second)] = "241\n"

        self.send.side_effect = finish
        with mock.patch.object(q.time, "monotonic", side_effect=lambda: now), \
                mock.patch.object(q.time, "sleep", side_effect=advance):
            q.recover_previous(self.session, self.exe)
        self.assertCountEqual([c.args[0] for c in self.send.call_args_list], [101, 102, 202, 302])
        self.assertFalse(self.marker.exists() or second.exists())

    def test_pending_launch_without_a_confirmed_questlog_is_never_released(self):
        self.files.pop("/proc/101/task/104/cmdline")
        with self.assertRaisesRegex(RuntimeError, "still running"):
            q.recover_previous(self.session, self.exe)
        self.send.assert_not_called()
        self.assertTrue(self.marker.exists())

    def test_browser_replacing_an_orphan_during_its_save_delay_gets_a_new_delay(self):
        now = 0.0
        second = self.marker.with_name("questlog-1-3.exit")
        second.touch()
        alive = {101}
        self.files["/proc/101/cmdline"] = f"{self.exe}\0"
        self.files["/proc/101/environ"] = self.env
        self.files["/proc/102/cmdline"] = f"{self.exe}\0"
        self.files["/proc/102/environ"] = self.env.replace(self.marker.name, second.name)

        def advance(seconds):
            nonlocal now
            now += seconds
            if now >= 12 and 101 in alive:
                alive.remove(101)
                alive.add(102)

        def processes(timeout=0):
            if alive:
                advance(timeout)
            return alive.copy()

        def control(session, command, path, *, expected=None, deadline=None):
            if expected is not None and not expected.intersection(alive):
                return None
            self.assertGreaterEqual(now, 12 + q.SAVE_WAIT)
            self.assertEqual(alive, {102})
            alive.clear()
            return 0

        with mock.patch.object(q.time, "monotonic", side_effect=lambda: now), \
                mock.patch.object(q.time, "sleep", side_effect=advance), \
                mock.patch.object(self.session, "pids", side_effect=processes), \
                mock.patch.object(self.session, "require_idle"), \
                mock.patch.object(q, "run_ctl", side_effect=control), mock.patch.object(q, "wait_for_invocation") as wait:
            q.recover_previous(self.session, self.exe)
        self.assertFalse(alive)
        self.assertCountEqual([c.args[0].exit_file for c in wait.call_args_list], [self.marker, second])

    def legacy_launch(self):
        self.session.path.unlink()
        self.session = q.QuestlogSession(self.session.wine, self.session.path.parent)
        self.marker = self.session.path.with_name("questlog.exit")
        status = f"Uid:\t{os.getuid()}\n"
        bridge = "127.0.0.1:12345:" + "1" * 64
        env = (f"WINEPREFIX={self.prefix}\0QUESTLOG_PROTON_BRIDGE={bridge}\0"
               f"STEAM_COMPAT_DATA_PATH={self.prefix.parent}\0PWD={self.exe.parent}\0")
        for task in ("101/task/104", "200", "201", "202"):
            self.files[f"/proc/{task}/environ"] = env
        self.files["/proc/101/task/104/cmdline"] = "Z:" + str(self.exe).replace("/", "\\") + "\0"
        self.files["/proc/200/status"] = status
        self.files["/proc/200/cmdline"] = (f'/bin/sh\0-c\0"$@"; echo $? > "$0"\0{self.marker}\0'
                                           f'/proton/proton\0runinprefix\0{self.exe}\0--no-sandbox\0')
        self.files["/proc/201/status"] += "PPid:\t200\n"
        q.os.scandir.return_value = [Path(str(pid)) for pid in (101, 200, 201, 202)]
        q.os.pidfd_open.side_effect = lambda pid: pid
        self.now = 0
        def advance(seconds):
            self.now += seconds
            self.assertLess(self.now, 40)
        self.enterContext(mock.patch.object(q.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(mock.patch.object(q.time, "sleep", side_effect=advance))

        def finish(fd, sig):
            if fd == 101:
                self.files.pop("/proc/101/task/104/cmdline")
            elif fd == 202:
                self.files.pop("/proc/201/cmdline")
                self.marker.write_text("241\n")

        self.send.side_effect = finish

    def test_legacy_waiter_is_released_only_after_its_stranded_main_has_gone(self):
        self.legacy_launch()
        q.recover_previous(self.session, self.exe)
        self.assertEqual(self.send.call_args_list, [mock.call(101, q.signal.SIGTERM),
                                                    mock.call(202, q.signal.SIGTERM)])
        self.assertTrue(self.marker.exists())  # Runtime still hosts the game.

    def test_copied_legacy_fingerprint_cannot_override_the_original_working_directory(self):
        self.legacy_launch()
        self.session.adopt_legacy(self.exe, {101})
        state = self.exe.parent / "other" / "proton-stream"
        state.mkdir(parents=True)
        (state / ".bridge-id").write_bytes(self.session.path.read_bytes())
        copy = q.QuestlogSession(self.session.wine, state)
        self.assertFalse(copy.owns(101))
        with self.assertRaisesRegex(RuntimeError, "ownership"):
            q.recover_previous(copy, state.parent / "Questlog.exe")
        self.send.assert_not_called()

    def test_legacy_launch_allows_time_for_the_shell_to_write_the_exit_code(self):
        self.legacy_launch()
        def advance(seconds):
            self.now += seconds
            if self.now > 3 and "/proc/201/cmdline" in self.files:
                self.files.pop("/proc/201/cmdline")
                self.marker.write_text("0\n")
        q.time.sleep.side_effect = advance
        q.recover_previous(self.session, self.exe)
        self.send.assert_called_once_with(101, q.signal.SIGTERM)

    def test_legacy_waiter_without_the_old_shell_as_ancestor_is_left_alone(self):
        self.legacy_launch()
        self.files["/proc/201/status"] = self.files["/proc/201/status"].replace("200", "300")
        with self.assertRaises(q.InvocationTimeout):
            q.recover_previous(self.session, self.exe)
        self.send.assert_called_once_with(101, q.signal.SIGTERM)
        self.assertLessEqual(self.now, 3 + q.INVOCATION_WAIT)

    def test_replacement_legacy_waiter_must_not_be_stopped(self):
        self.legacy_launch()
        finish = self.send.side_effect
        def replace(fd, sig):
            finish(fd, sig)
            self.files["/proc/201/task/201/children"] = "204 "
            for name in ("cmdline", "environ", "status"):
                self.files[f"/proc/204/{name}"] = self.files[f"/proc/202/{name}"]
        self.send.side_effect = replace
        with self.assertRaises(q.InvocationTimeout):
            q.recover_previous(self.session, self.exe)
        self.send.assert_called_once_with(101, q.signal.SIGTERM)

    def test_cleanup_at_the_deadline_rechecks_the_exit_marker(self):
        launch = mock.Mock()
        launch.wait.side_effect = [q.subprocess.TimeoutExpired("Open", 5), 0]
        with mock.patch.object(self.session, "pids", return_value={101}), \
                mock.patch.object(q.time, "monotonic", side_effect=[0, 0, 5, q.INVOCATION_WAIT]), \
                mock.patch.object(q, "clean_up_after_exit"):
            q.wait_for_invocation(launch, self.session)
        launch.wait.assert_called_with(timeout=0)

    def test_late_browser_never_loses_its_save_delay_to_the_deadline(self):
        launch = mock.Mock()
        now = 0
        def advance(seconds):
            nonlocal now
            now += seconds
        def wait(timeout):
            advance(timeout)
            raise q.subprocess.TimeoutExpired("Open", timeout)
        launch.wait.side_effect = wait
        with mock.patch.object(q.time, "monotonic", side_effect=lambda: now), \
                mock.patch.object(q.time, "sleep", side_effect=advance), \
                mock.patch.object(self.session, "pids", side_effect=lambda timeout=0: {101} if now >= 25 else set()), \
                mock.patch.object(q, "questlog_process_states", return_value=[(101, False, 10)]), \
                mock.patch.object(q, "run_ctl") as control, self.assertRaises(q.InvocationTimeout):
            q.wait_for_invocation(launch, self.session)
        self.assertLessEqual(now, q.INVOCATION_WAIT)
        control.assert_not_called()
        self.send.assert_not_called()

    def test_mismatched_program_parent_marker_or_owner_prevent_release(self):
        for path, before, after in [
            ("201/cmdline", "runinprefix", "run"), ("201/environ", "test-bridge", "other"),
            ("202/cmdline", "Questlog.exe", "AION2.exe"), ("202/status", "201", "999"),
            ("202/environ", "test-bridge", "other"), ("202/environ", "1-2.exit", "1-3.exit"),
            ("202/environ", str(self.prefix), "/other/pfx"),
        ]:
            key = "/proc/" + path
            with self.subTest(path=path, before=before), mock.patch.dict(
                    self.files, {key: self.files[key].replace(before, after)}):
                self.release()
                self.send.assert_not_called()

    def test_waiter_is_preserved_if_a_process_or_exit_code_appears(self):
        launch = mock.Mock(executable=self.exe, exit_file=self.marker)
        q.release_questlog_start(launch, self.session)
        self.send.assert_not_called()
        self.files.pop("/proc/101/task/104/cmdline")
        self.marker.write_text("0\n")
        q.release_questlog_start(launch, self.session)
        self.send.assert_not_called()

    def test_a_slow_open_must_be_allowed_to_start(self):
        self.files.pop("/proc/101/task/104/cmdline")
        launch = mock.Mock(executable=self.exe, exit_file=self.marker)
        launch.wait.side_effect = [q.subprocess.TimeoutExpired("Questlog", 5), 0]
        q.wait_for_invocation(launch, self.session)
        self.send.assert_not_called()

    def test_stranded_open_can_release_its_own_waiter_after_the_original_exits(self):
        self.simulate_waiter_exit()
        launch = q.QuestlogLaunch(None, self.marker, self.exe)
        with mock.patch.object(q.time, "monotonic", side_effect=range(100)), mock.patch.object(q.time, "sleep"):
            q.wait_for_invocation(launch, self.session)
        self.assertEqual(self.send.call_args_list, [mock.call(101, q.signal.SIGTERM),
                                                    mock.call(202, q.signal.SIGTERM)])

    def test_another_renderer_cannot_authorise_releasing_an_unseen_open(self):
        self.files["/proc/101/task/104/environ"] = self.env.replace("1-2.exit", "1-3.exit")
        self.send.side_effect = lambda fd, sig: self.files.pop("/proc/101/task/104/cmdline")
        launch = q.QuestlogLaunch(None, self.marker, self.exe)
        with mock.patch.object(q.time, "monotonic", side_effect=range(100)), mock.patch.object(q.time, "sleep"), \
                self.assertRaises(q.InvocationTimeout):
            q.wait_for_invocation(launch, self.session)
        self.send.assert_called_once_with(55, q.signal.SIGTERM)

    def check_browser_arriving_during_cleanup(self, arrived_at):
        now = 0.0
        q.os.pidfd_open.side_effect = lambda pid: pid
        alive = {101}
        launch = mock.Mock(exit_file=self.marker, executable=self.exe)

        def advance(seconds):
            nonlocal now
            now += seconds
            self.assertLessEqual(now, q.INVOCATION_WAIT)

        def wait(timeout):
            if alive:
                advance(timeout)
                raise q.subprocess.TimeoutExpired("Open", timeout)
            return 0

        def processes(timeout=0):
            advance(timeout)
            if alive == {101} and now >= arrived_at:
                alive.clear()
                alive.add(102)
            return alive.copy()

        def end(session, command, path, *, expected, deadline):
            self.assertEqual((command, expected), ("end-session", {102}))
            self.assertGreaterEqual(now, arrived_at + q.SAVE_WAIT)
            alive.clear()
            return 0

        launch.wait.side_effect = wait
        self.files["/proc/101/task/104/environ"] = self.env.replace("1-2.exit", "1-3.exit")
        self.files["/proc/102/environ"] = self.env
        self.files["/proc/102/cmdline"] = f"{self.exe}\0"
        with mock.patch.object(q.time, "monotonic", side_effect=lambda: now), \
                mock.patch.object(q.time, "sleep", side_effect=advance), \
                mock.patch.object(self.session, "pids", side_effect=processes), \
                mock.patch.object(q, "run_ctl", side_effect=end) as control:
            q.wait_for_invocation(launch, self.session)
        control.assert_called_once()
        expected = [101, 202] if arrived_at > 7 else [202]
        self.assertEqual(self.send.call_args_list, [mock.call(pid, q.signal.SIGTERM) for pid in expected])

    def test_browser_arriving_while_the_old_renderer_exits_gets_its_own_save_delay(self):
        self.check_browser_arriving_during_cleanup(8)

    def test_browser_arriving_during_settle_still_identifies_the_open_waiter(self):
        self.check_browser_arriving_during_cleanup(6)


class StrandedExitTest(QuestlogRecoveryFixture):
    def check_exit(self, request):
        self.now = 0
        q.time.monotonic.side_effect = lambda: self.now

        def advance(seconds):
            self.now += seconds
            self.assertLess(self.now, 40, "launcher never recovered from the missing exit marker")

        def crash():
            self.alive.remove(self.MAIN)
            self.first.poll.side_effect = None
            if request:
                q.Tray.call_args.args[0].put(request)

        def wait(timeout):
            self.assertFalse(self.alive)
            self.first.returncode = self.first.poll.return_value = 241
            return 241

        def poll():
            # The normal startup check sees both PIDs first.
            if self.now >= 0.5:
                crash()

        q.time.sleep.side_effect = advance
        self.first.wait.side_effect = wait
        self.first.poll.side_effect = poll
        self.assertEqual(q.main(), 0 if request else 1)
        self.assertFalse(self.alive)
        self.assertEqual(q.launch_questlog.call_count, 2 if request == "restart" else 1)

    def test_quit_when_only_renderers_remain_and_proton_never_reports_exit(self):
        self.check_exit("quit")

    def test_restart_when_only_renderers_remain_and_proton_never_reports_exit(self):
        self.check_exit("restart")

    def test_a_crash_without_a_tray_action_is_detected_before_the_marker(self):
        def status(path, *args):
            if path == f"/proc/{self.MAIN}/status" and self.MAIN not in self.alive:
                return "State:\tZ (zombie)\nThreads:\t59\n"
            return self.read_proc(path, *args)

        with mock.patch.object(q, "_read", side_effect=status):
            self.check_exit(None)
        q.notify.assert_called()
