"""A game can start or stop while Proton has yet to create Questlog.exe."""

from unittest import mock

from a2qlinux import launcher as q
from a2qlinux import proton
from tests.test_questlog_recovery import QuestlogRecoveryFixture


class DelayedGameTest(QuestlogRecoveryFixture):
    def setUp(self):
        super().setUp()
        self.game_running = False
        self.now = 0.0
        self.ready_at = self.settings.after_game_delay + 2
        q.time.monotonic.side_effect = lambda: self.now
        q.time.sleep.side_effect = self.advance
        self.proton_processes = self.enterContext(mock.patch.object(q, "game_proton_processes", return_value=[]))

    def processes(self, appid, names, prefix=None, *, using_executable=None):
        found = super().processes(appid, names, prefix)
        if not self.game_running:
            for name in ("aion2.exe", "steam.exe"):
                if name in found:
                    found[name].clear()
        return found

    def launch(self, *args, **kwargs):
        launch = super().launch(*args, **kwargs)
        if launch is self.first:
            self.game_running = False
            self.alive.clear()
        return launch

    def advance(self, seconds):
        previous = self.now
        self.now += seconds
        self.assertLess(self.now, 60, "launcher never closed the delayed Questlog")
        if previous < self.ready_at <= self.now:
            q.os.close.assert_not_called()
            self.assertEqual(q.launch_questlog.call_count, 1)
            self.events.append("ready")
            self.alive.update((self.MAIN, self.RENDERER))

    def control(self, session, command, log_path, *, expected=None, deadline=None):
        if command == "end-session":
            self.assertIn(self.MAIN, self.alive, "tried to close Questlog before Proton started it")
            self.first.returncode = self.first.poll.return_value = 0
        return super().control(session, command, log_path)

    def test_waitforexitandrun_waits_for_questlog_before_yielding_to_steam(self):
        def wait_for_game(appid, prefix=None, played=None):
            self.assertEqual(prefix, q.game_prefix.return_value.resolve())
            self.assertFalse(self.alive)
            self.events.append("game")
            self.game_running = True

        proton.Wine.return_value.folder = q.Path("/different")
        self.proton_processes.return_value = [(301, ["python3", "/game/proton", "waitforexitandrun"])]
        with mock.patch.object(q, "wait_for_game_or_cancel", side_effect=wait_for_game):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait", "game", "launch"])

    def test_rapid_play_cancels_the_pending_quit_even_before_join_is_reported(self):
        self.ready_at = 0.4
        def poll():
            if self.now == 1:
                q.Captures.call_args.args[3]["last_packet"] = self.now
                q.Tray.call_args.args[0].put("quit")
            if self.now == 2:
                self.proton_processes.return_value = [(301, ["python3", "/game/proton", "waitforexitandrun"])]
            if self.now >= 2.5:
                self.game_running = True
            if self.now >= 13:
                self.first.returncode = 0
                self.alive.clear()
                return 0

        self.first.poll.side_effect = poll
        proton.Wine.return_value.folder = q.Path("/game")
        with mock.patch.object(q, "process_table", return_value={}):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready"])
        self.assertEqual(q.Tray.return_value.start.call_count, 2)

    def test_restart_does_not_wait_again_for_a_game_already_past_its_waiter(self):
        self.ready_at = 0.4
        proton.Wine.return_value.folder = q.Path("/game")
        self.proton_processes.return_value = [(301, ["python3", "/game/proton", "waitforexitandrun"])]
        def restart():
            if self.now >= 2:
                self.request_restart()
        self.first.poll.side_effect = restart
        with mock.patch.object(q, "process_table", return_value={302: (301, "", "steam.exe")}), \
                mock.patch.object(q, "wait_for_game_or_cancel") as wait:
            self.assertEqual(q.main(), 0)
        wait.assert_not_called()
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait", "launch"])

    def restart_during_join(self, *, waiter_exits):
        self.ready_at = 0.4
        wine = proton.Wine.return_value
        wine.folder = q.Path("/game")
        wine.check_prefix.return_value = q.game_prefix.return_value.resolve()
        table = {302: (301, "", "wineserver")}
        def restart():
            if self.now >= 1:
                self.proton_processes.return_value = [(301, ["python3", "/game/proton", "waitforexitandrun"])]
                self.request_restart()
        def sent(fd, sig):
            if waiter_exits:
                del table[302]
                table[303] = (301, "", "steam.exe")
        self.first.poll.side_effect = restart
        with mock.patch.object(q, "process_table", return_value=table), \
                mock.patch.object(q, "proton_wait", return_value=302), \
                mock.patch.object(q.signal, "pidfd_send_signal", side_effect=sent) as send, \
                mock.patch.object(q, "wait_for_game_or_cancel") as wait:
            self.assertEqual(q.main(), 0)
        send.assert_called_once()
        self.assertEqual(wait.call_count, 0 if waiter_exits else 1)
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait", "launch"])

    def test_restart_rechecks_a_waiter_that_exits_during_shutdown(self):
        self.restart_during_join(waiter_exits=True)

    def test_restart_still_yields_to_a_waiter_that_has_not_exited(self):
        self.restart_during_join(waiter_exits=False)

    def test_immediate_quit_does_not_try_to_join_steam_before_closing(self):
        self.ready_at = 0.4
        def quit_now():
            if self.now >= 1:
                q.Tray.call_args.args[0].put("quit")
                self.first.poll.side_effect = None
        def join(*args):
            self.assertLess(self.now, 1)
        self.first.poll.side_effect = quit_now
        with mock.patch.object(q.GameJoin, "check", side_effect=join):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait"])

    def test_quit_queued_as_steam_takes_over_cancels_the_wait_for_the_game(self):
        self.ready_at = 0.2
        def pending(*args):
            if not self.alive and q.launch_questlog.called:
                q.Tray.call_args.args[0].put("quit")
                self.events.append("quit")
                self.advance(self.ready_at)
            return True

        with mock.patch.object(q.GameJoin, "check", side_effect=pending), \
                mock.patch.object(q, "wait_for_game_or_cancel") as wait:
            self.assertEqual(q.main(), 0)
        wait.assert_not_called()
        self.assertEqual(self.events, ["launch", "quit", "ready", "end-session", "wait"])

    def test_close_with_game_still_closes_questlog_when_it_appears_after_the_grace_period(self):
        q.sys.argv.append("--close-with-game")
        self.game_running = True
        self.assertEqual(q.main(), 0)
        self.assertEqual(self.events[:3], ["launch", "ready", "end-session"])
        self.assertFalse(self.alive)
        self.assertEqual(q.launch_questlog.call_count, 1)

    def yield_during_save(self, request, *, immediate=False):
        self.ready_at = 0.4
        def request_close():
            if self.now >= 1:
                if not immediate:
                    q.Captures.call_args.args[3]["last_packet"] = 0
                q.Tray.call_args.args[0].put(request)
                self.first.poll.side_effect = None

        def control(session, command, path, **options):
            if command == "end-session" and not immediate:
                self.assertGreaterEqual(self.now, q.SAVE_WAIT)
            return self.control(session, command, path, **options)

        def wait_for_game(*args):
            self.events.append("game")
            self.game_running = True

        self.first.poll.side_effect = request_close
        q.run_ctl.side_effect = control
        with mock.patch.object(q.GameJoin, "check", side_effect=lambda *a: self.now >= (1 if immediate else 2)), \
                mock.patch.object(q, "wait_for_game_or_cancel", side_effect=wait_for_game):
            self.assertEqual(q.main(), 0)
        expected = ["launch", "ready", "end-session", "wait"]
        if request == "restart":
            expected.extend(["game", "launch"])
        self.assertEqual(self.events, expected)

    def test_steam_during_restart_waits_for_saves_and_reopens_once(self):
        self.yield_during_save("restart")

    def test_steam_during_quit_waits_for_saves_without_reopening(self):
        self.yield_during_save("quit")

    def test_immediate_restart_and_play_share_a_single_shutdown(self):
        self.yield_during_save("restart", immediate=True)

    def test_steam_gets_the_prefix_before_a_restart_after_a_crash(self):
        self.ready_at = 0.4
        def poll():
            if self.now >= 2.5:
                self.events.append("crash")
                self.alive.clear()
                self.first.returncode = -9
                return -9
            if self.now == 1:
                q.Captures.call_args.args[3]["last_packet"] = self.now
                q.Tray.call_args.args[0].put("restart")

        def wait_for_game(*args):
            self.events.append("game")
            self.game_running = True

        self.first.poll.side_effect = poll
        with mock.patch.object(q, "steam_launch_pending", side_effect=lambda *a: self.now >= 2), \
                mock.patch.object(q, "wait_for_game_or_cancel", side_effect=wait_for_game):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready", "crash", "game", "launch"])

    def test_keep_received_during_automatic_shutdown_reopens_questlog(self):
        def keep(session, command, log_path, *, expected=None, deadline=None):
            if command == "end-session":
                q.Tray.call_args.args[0].put("keep")
            return self.control(session, command, log_path)

        q.sys.argv.append("--close-with-game")
        self.game_running = True
        q.run_ctl.side_effect = keep
        self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait", "launch"])

    def test_keep_during_automatic_shutdown_survives_a_late_exit_marker(self):
        def keep(session, command, log_path, *, expected=None, deadline=None):
            if command == "end-session":
                q.Tray.call_args.args[0].put("keep")
                # All processes disappear before Proton reports the exit on the next poll.
                self.first.poll.side_effect = [None, 0]
            return self.control(session, command, log_path)

        q.sys.argv.append("--close-with-game")
        self.game_running = True
        q.run_ctl.side_effect = keep
        self.assertEqual(q.main(), 0)
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_only_steam_in_the_selected_prefix_can_interrupt_questlog(self):
        def pending_elsewhere(appid, prefix=None):
            if prefix == q.game_prefix.return_value.resolve():
                return []
            return [(301, ["python3", "/game/proton", "waitforexitandrun"])]

        def exit_normally():
            if self.now >= 2:
                self.first.returncode = 0
                return 0

        self.proton_processes.side_effect = pending_elsewhere
        self.first.poll.side_effect = exit_normally
        self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch"])
        self.proton_processes.assert_called_with(q.APPID, q.game_prefix.return_value.resolve())
        q.running_game_proton.assert_called_with(q.APPID, q.game_prefix.return_value.resolve())
        self.assertEqual(proton.Wine.call_args.kwargs["prefix_fd"], q.prefix_lock.return_value)

    def test_quit_before_the_first_pid_has_a_deadline(self):
        self.ready_at = float("inf")
        self.first.poll.side_effect = lambda: q.Tray.call_args.args[0].put("quit")
        self.assertEqual(q.main(), 1)
        self.assertLessEqual(self.now, q.INVOCATION_WAIT + 0.5)
        self.assertEqual(self.events, ["launch"])
        q.notify.assert_called_once()
        self.assertIn("start A2Qlinux again", q.notify.call_args.args[0])
        self.assertEqual(q.os.close.call_count, 2)

    def test_restart_cannot_stack_a_second_pending_launch(self):
        self.ready_at = float("inf")
        self.first.poll.side_effect = self.request_restart
        self.assertEqual(q.main(), 1)
        self.assertEqual(self.events, ["launch"])
        q.notify.assert_called_once()

    def test_cancelled_steam_start_does_not_consume_a_later_quit_deadline(self):
        def quit_later():
            if self.now >= 31:
                q.Tray.call_args.args[0].put("quit")
                self.first.poll.side_effect = None

        self.ready_at = 35
        self.first.poll.side_effect = quit_later
        with mock.patch.object(q.GameJoin, "check", side_effect=lambda *a: self.now < 1):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "ready", "end-session", "wait"])
        q.notify.assert_not_called()

    def test_timeout_of_an_unfinished_launch_notifies_once_and_skips_replacement(self):
        self.ready_at = 1
        self.first.poll.side_effect = self.request_restart
        def wait(timeout):
            self.advance(timeout)
            raise q.subprocess.TimeoutExpired("Proton", timeout)
        self.first.wait.side_effect = wait
        self.assertEqual(q.main(), 1)
        self.assertEqual(self.events, ["launch", "ready", "end-session"])
        q.notify.assert_called_once()
        self.assertIn("start A2Qlinux again", q.notify.call_args.args[0])
        self.assertLessEqual(self.now, 1 + q.INVOCATION_WAIT + 0.5)

    def test_timeout_notification_precedes_a_bounded_tray_restore(self):
        def restore(session, command, log_path, *, deadline=None):
            self.assertEqual(command, "show-tray")
            q.notify.assert_called_once()
            self.assertLessEqual(deadline - self.now, 5)

        self.ready_at = float("inf")
        self.first.poll.side_effect = self.request_restart
        q.run_ctl.side_effect = restore
        self.assertEqual(q.main(status_window=False), 1)
        q.run_ctl.assert_called_once()
        q.notify.assert_called_once()
