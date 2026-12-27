"""Questlog and its window requests when the game leaves its Wine session."""

from unittest import mock

from a2qlinux import launcher as q
from tests.test_questlog_recovery import QuestlogRecoveryFixture


class SessionMigrationTest(QuestlogRecoveryFixture):
    LATE_MAIN = 103

    def setUp(self):
        super().setUp()
        self.now = 0.0
        self.late_open = False
        self.during_release = None
        q.time.monotonic.side_effect = lambda: self.now
        q.time.sleep.side_effect = self.advance
        self.enterContext(mock.patch.object(q, "process_table", return_value={}))
        self.enterContext(mock.patch.object(q, "find_questlog_window", return_value=None))
        self.enterContext(mock.patch.object(q, "wine_session_running", side_effect=self.wine_running))
        self.enterContext(mock.patch.object(q, "game_proton_processes", return_value=[]))

    def advance(self, seconds):
        self.now += seconds
        self.assertLess(self.now, 120, "timed out waiting for the old Wine session")

    def processes(self, appid, names, prefix=None, *, using_executable=None):
        found = super().processes(appid, names, prefix)
        # AION was running at startup. Its steam.exe still waits after it exits.
        if "aion2.exe" in found and "launch" in self.events:
            found["aion2.exe"].clear()
        if "steam.exe" in found and "released" in self.events:
            found["steam.exe"].clear()
        if self.late_open and "questlog.exe" in found and "end-session" in self.events and not self.alive:
            # The first snapshot confirms the original process is gone. Before
            # the next one, the outstanding Open invocation becomes the main.
            self.late_open = False
            self.alive.add(self.LATE_MAIN)
            self.events.append("late main")
        return found

    def control(self, session, command, log_path, *, expected=None, deadline=None):
        if command == "end-session":
            self.first.returncode = self.first.poll.return_value = 0
        return super().control(session, command, log_path)

    def wine_running(self, prefix):
        if self.during_release:
            q.Tray.call_args.args[0].put(self.during_release)
            self.during_release = None
        return bool(self.alive)

    def run_after_game(self):
        def release(why, pids, session):
            self.assertEqual(session.prefix, q.game_prefix.return_value.resolve())
            self.assertFalse(self.alive, "released Steam while Questlog still held the session")
            self.assertEqual(set(pids), {202})
            self.events.append("released")
            return 1

        with mock.patch.object(q, "end_game_steam_helper", side_effect=release):
            self.assertEqual(q.main(), 0)

    def check_late_handover(self, *, quit_from_tray=False, close_with_game=False):
        def ask_for_window():
            requests = q.Tray.call_args.args[0]
            requests.put("open")
            if quit_from_tray:
                requests.put("quit")
            self.first.poll.side_effect = None

        def wait(timeout):
            if self.late_open or self.LATE_MAIN in self.alive:
                self.advance(timeout)
                raise q.subprocess.TimeoutExpired("handover", timeout)
            self.events.append("handover exited")
            return 0

        def show(start_again, pending, *, session):
            task = q.WindowHandover(mock.Mock(), session)
            task.is_alive = mock.Mock(return_value=True)
            task.process.wait.side_effect = wait
            return task

        self.late_open = True
        if close_with_game:
            self.settings.after_game = "close"
        self.first.poll.side_effect = ask_for_window
        q.show_questlog_window.side_effect = show
        self.run_after_game()
        self.assertIn("late main", self.events)
        self.assertIn("released", self.events)
        self.assertLess(self.events.index("handover exited"), self.events.index("released"))
        self.assertEqual(q.launch_questlog.call_count, 1 if quit_from_tray or close_with_game else 2)

    def test_quit_waits_for_the_late_handover_before_releasing_steam(self):
        self.check_late_handover(quit_from_tray=True)

    def test_automatic_close_waits_for_the_late_handover_before_releasing_steam(self):
        self.check_late_handover(close_with_game=True)

    def test_migration_waits_for_the_late_handover_before_releasing_steam(self):
        self.check_late_handover()
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])

    def test_hidden_window_stays_hidden_without_a_request(self):
        self.run_after_game()
        self.assertEqual(q.launch_questlog.call_count, 2)
        self.assertTrue(q.launch_questlog.call_args.kwargs["hidden"])

    def play_during_automatic_shutdown(self, mode, request):
        self.settings.after_game = mode
        pending = False

        def stop():
            nonlocal pending
            if not pending and self.events.count("launch") == 1:
                pending = True
                if request:
                    q.Tray.call_args.args[0].put(request)

        def wait(*args):
            self.events.append("game")
            q.Tray.call_args.args[0].put("open")

        q.Tray.return_value.stop.side_effect = stop
        with mock.patch.object(q, "steam_launch_pending", side_effect=lambda *a: pending), \
                mock.patch.object(q, "wait_for_game_or_cancel", side_effect=wait):
            self.run_after_game()
        self.assertEqual(self.events[-3:], ["released", "game", "launch"])
        self.assertEqual(self.events.count("launch"), 2)
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])

    def test_play_during_post_game_close_precedes_queued_restart(self):
        self.play_during_automatic_shutdown("close", "restart")

    def test_play_during_automatic_migration_honours_open_while_waiting(self):
        self.play_during_automatic_shutdown("keep", None)

    def restart_after_game(self, mode, crash=False, request_at=0.5):
        def request():
            if self.now >= request_at:
                self.request_restart()

        def stop():
            if crash and self.MAIN in self.alive:
                self.first.poll.return_value = self.crash()

        self.settings.after_game = mode
        self.first.poll.side_effect = request
        q.Tray.return_value.stop.side_effect = stop
        self.run_after_game()
        self.assertEqual(self.events[-2:], ["released", "launch"])
        self.assertEqual(self.events.count("launch"), 2)
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])

    def test_explicit_restart_releases_steam_during_the_close_delay(self):
        self.restart_after_game("close")

    def test_explicit_restart_also_handles_pending_session_migration(self):
        self.restart_after_game("keep")

    def test_restart_after_a_crash_during_the_close_delay_releases_steam(self):
        self.restart_after_game("close", crash=True)

    def test_restart_before_the_first_post_game_poll_releases_steam(self):
        self.restart_after_game("close", request_at=0)

    def test_game_exiting_during_a_crash_is_seen_before_restarting(self):
        self.restart_after_game("keep", crash=True, request_at=0)

    def test_completed_play_still_hosting_another_program_cannot_delay_restart_again(self):
        self.settings.after_game = "close"
        self.first.poll.side_effect = self.request_restart
        args = ["python3", "/game/proton", "waitforexitandrun", "AION2.exe"]
        q.game_proton_processes.return_value = [(301, args)]
        q.wine_session_running.side_effect = lambda prefix: True
        with mock.patch.object(q, "wait_for_game_or_cancel", side_effect=AssertionError("old game already started")):
            self.assertEqual(q.main(), 0)
        self.assertEqual(self.events, ["launch", "end-session", "wait", "launch"])

    def test_a_new_play_is_seen_while_an_old_game_command_is_still_hosting_wine(self):
        args = ["python3", "/game/proton", "waitforexitandrun", "AION2.exe"]
        q.game_proton_processes.return_value = [(301, args), (302, args)]
        self.events.append("launch")
        known = {301}
        self.assertTrue(q.steam_launch_pending(q.APPID, q.game_prefix.return_value, known))
        q.game_proton_processes.return_value = [(301, args)]
        self.assertFalse(q.steam_launch_pending(q.APPID, q.game_prefix.return_value, known))
        q.game_proton_processes.return_value = []
        self.assertFalse(q.steam_launch_pending(q.APPID, q.game_prefix.return_value, known))
        self.assertFalse(known)

    def quick_play(self, request=None):
        def packet():
            q.Captures.call_args.args[3]["last_packet"] = self.now
            self.first.poll.side_effect = None

        def play(*args):
            if request and "click" not in self.events:
                self.events.append("click")
                q.Tray.call_args.args[0].put(request)
            return True

        def control(session, command, path, **options):
            if command == "end-session":
                self.assertGreaterEqual(self.now, q.SAVE_WAIT)
            return self.control(session, command, path, **options)

        self.first.poll.side_effect = packet
        q.run_ctl.side_effect = control
        with mock.patch.object(q, "game_launch_state", return_value=("free", set())), \
                mock.patch.object(q.GameJoin, "check", side_effect=play), \
                mock.patch.object(q, "wait_for_game_or_cancel") as wait:
            self.assertEqual(q.main(), 0)
        self.assertEqual(wait.call_count, 0 if request == "quit" else 1)
        self.assertEqual(self.events.count("launch"), 1 if request == "quit" else 2)

    def test_quick_play_after_exit_waits_for_the_last_save(self):
        self.quick_play()

    def test_quick_play_and_late_quit_wait_for_the_save_and_do_not_restart(self):
        self.quick_play("quit")

    def test_quick_play_and_late_restart_wait_for_the_save_and_reopen_once(self):
        self.quick_play("restart")

    def play_with_background_traffic(self, *, cancel=False):
        starts = []

        def traffic():
            q.Captures.call_args.args[3]["last_packet"] = self.now
            self.assertLess(self.now, 40, "background traffic blocked Play indefinitely")

        def pending(*args):
            if not starts:
                starts.append(self.now)
            if cancel and self.now >= 3:
                if self.now < 15:
                    return False
                if len(starts) == 1:
                    starts.append(self.now)
            return True

        def control(session, command, path, **options):
            if command == "end-session":
                self.first.poll.side_effect = None
                self.assertEqual(len(starts), 2 if cancel else 1)
                self.assertGreaterEqual(self.now, starts[-1] + q.SAVE_WAIT)
                self.assertLess(self.now, starts[-1] + q.SAVE_WAIT + 0.5)
            return self.control(session, command, path, **options)

        self.first.poll.side_effect = traffic
        q.run_ctl.side_effect = control
        with mock.patch.object(q, "game_launch_state", return_value=("free", set())), \
                mock.patch.object(q.GameJoin, "check", side_effect=pending), \
                mock.patch.object(q, "wait_for_game_or_cancel") as wait:
            self.assertEqual(q.main(), 0)
        wait.assert_called_once()
        self.assertEqual(self.events, ["launch", "end-session", "wait", "launch"])

    def test_background_traffic_cannot_postpone_play_indefinitely(self):
        self.play_with_background_traffic()

    def test_cancelled_play_does_not_consume_the_next_save_delay(self):
        self.play_with_background_traffic(cancel=True)

    def close_with_late_packet(self, request=None):
        def packet():
            if self.now >= 1:
                q.Captures.call_args.args[3]["last_packet"] = self.now
                if request:
                    q.Tray.call_args.args[0].put(request)
                self.first.poll.side_effect = None

        def control(session, command, path, **options):
            if command == "end-session":
                self.assertGreaterEqual(self.now, 1 + q.SAVE_WAIT)
            return self.control(session, command, path, **options)

        self.settings.after_game = "close"
        self.settings.after_game_delay = q.SAVE_WAIT
        self.first.poll.side_effect = packet
        q.run_ctl.side_effect = control
        self.run_after_game()
        self.assertEqual(self.events.count("launch"), 2 if request == "restart" else 1)

    def test_auto_close_cannot_cut_short_a_restart_requested_after_buffered_data(self):
        self.close_with_late_packet("restart")

    def test_auto_close_accounts_for_buffered_data_after_exit(self):
        self.close_with_late_packet()

    def test_background_packets_can_extend_auto_close_by_only_one_save_interval(self):
        def traffic():
            q.Captures.call_args.args[3]["last_packet"] = self.now
            self.assertLess(self.now, 40, "unrelated traffic blocked automatic close")

        def control(session, command, path, **options):
            if command == "end-session":
                self.first.poll.side_effect = None
                self.assertAlmostEqual(self.now, self.settings.after_game_delay + q.SAVE_WAIT)
            return self.control(session, command, path, **options)

        self.settings.after_game = "close"
        self.first.poll.side_effect = traffic
        q.run_ctl.side_effect = control
        self.run_after_game()
        notice = next(call.args[0] for call in q.log.call_args_list if "AION 2 has exited" in call.args[0])
        self.assertIn("at least 15 s", notice)
        self.assertIn("up to 10.5 s", notice)
        self.assertEqual(self.events, ["launch", "end-session", "wait", "released"])

    def check_release_veto(self, persistent):
        attempts = []
        def release(why, pids, session):
            attempts.append(self.now)
            return 0 if persistent or len(attempts) == 1 else 1

        def exit_later():
            if self.now >= 10:
                self.alive.clear()
                self.first.returncode = 0
                return 0

        self.first.poll.side_effect = exit_later
        with mock.patch.object(q, "game_launch_state", return_value=("release", {202})), \
                mock.patch.object(q, "end_game_steam_helper", side_effect=release):
            self.assertEqual(q.main(), 0)
        self.assertEqual(len(attempts), 2)
        self.assertGreaterEqual(attempts[1] - attempts[0], q.RELEASE_SETTLE)
        self.assertEqual(any("Steam may still show" in call.args[0] for call in q.log.call_args_list), persistent)

    def test_transient_release_veto_waits_for_another_settle_period(self):
        self.check_release_veto(False)

    def test_persistent_release_veto_is_reported_without_repeated_signals(self):
        self.check_release_veto(True)

    def test_open_during_migration_shows_the_previously_hidden_window(self):
        self.during_release = "open"
        self.run_after_game()
        self.assertEqual(q.launch_questlog.call_count, 2)
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])

    def test_restart_during_migration_launches_once_with_a_visible_window(self):
        self.during_release = "restart"
        self.run_after_game()
        self.assertEqual(q.launch_questlog.call_count, 2)
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])

    def test_quit_during_migration_cancels_the_relaunch(self):
        self.during_release = "quit"
        self.run_after_game()
        self.assertEqual(q.launch_questlog.call_count, 1)

    def test_steam_keep_during_migration_preserves_a_hidden_window(self):
        self.during_release = "keep"
        self.run_after_game()
        self.assertEqual(q.launch_questlog.call_count, 2)
        self.assertTrue(q.launch_questlog.call_args.kwargs["hidden"])

    def test_renderer_left_by_finished_handover_is_cleaned_before_release(self):
        def open_and_quit():
            requests = q.Tray.call_args.args[0]
            requests.put("open")
            requests.put("quit")
            self.first.poll.side_effect = None

        def wait(timeout):
            if "end-session" not in self.events:
                raise q.subprocess.TimeoutExpired("handover", timeout)
            self.alive.add(self.RENDERER)
            self.events.append("handover exited")
            return 0

        task = q.WindowHandover(mock.Mock(), None)
        task.process.wait.side_effect = wait
        q.show_questlog_window.return_value = task
        self.first.poll.side_effect = open_and_quit
        self.run_after_game()
        self.assertFalse(self.alive)
        self.assertEqual(self.events[-1], "released")

    def crash_during_automatic_shutdown(self, request=None):
        def stop_tray():
            if self.MAIN not in self.alive:
                return
            self.crash()
            self.events.append("crash")
            if request:
                q.Tray.call_args.args[0].put(request)
            exit_at = self.now + 0.5
            self.first.poll.side_effect = lambda: -9 if self.now >= exit_at else None

        def release(why, pids, session):
            self.assertFalse(self.alive)
            self.assertEqual(pids, {202})
            self.events.append("released")

        self.settings.after_game = "close"
        q.Tray.return_value.stop.side_effect = stop_tray
        with mock.patch.object(q, "end_game_steam_helper", side_effect=release):
            self.assertEqual(q.main(), 0 if request else 1)
        self.assertEqual(self.events, ["launch", "crash", "released"] + (["launch"] if request else []))
        q.show_questlog_window.assert_not_called()

    def test_auto_close_crash_releases_steam_after_cleaning_the_renderer(self):
        self.crash_during_automatic_shutdown()

    def test_open_waits_for_the_crash_marker_during_auto_close(self):
        self.crash_during_automatic_shutdown("open")

    def test_keep_waits_for_the_crash_marker_during_auto_close(self):
        self.crash_during_automatic_shutdown("keep")
