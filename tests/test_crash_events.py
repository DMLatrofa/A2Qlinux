"""Ordering of a Questlog exit, tray requests, renderer cleanup and an update deadline."""

from unittest import mock

from a2qlinux import launcher as q
from a2qlinux import update as questlog_update
from tests import test_questlog_recovery as recovery


class CrashRestartTest(recovery.QuestlogRecoveryFixture):
    def test_restart_queued_when_poll_observes_the_crash(self):
        def poll():
            self.request_restart()
            return self.crash()

        self.first.poll.side_effect = poll
        self.assertEqual(q.main(), 0)
        self.assertEqual(q.launch_questlog.call_count, 2)
        questlog_update.rollback.assert_not_called()

    def test_restart_queued_during_renderer_cleanup(self):
        def stop_renderer(*args, **kwargs):
            self.request_restart()
            self.signal_questlog(*args, **kwargs)

        self.first.poll.side_effect = self.crash
        q.signal_questlog.side_effect = stop_renderer
        self.assertEqual(q.main(), 0)
        self.assertEqual(q.launch_questlog.call_count, 2)
        questlog_update.rollback.assert_not_called()


class UpdateDeadlineTest(recovery.QuestlogRecoveryFixture):
    def setUp(self):
        super().setUp()
        self.now = 0.0
        q.time.monotonic.side_effect = lambda: self.now
        q.time.sleep.side_effect = self.advance

    def advance(self, seconds):
        self.now += seconds

    def crash(self):
        self.advance(self.age_at_exit)
        return super().crash()

    def test_crash_inside_trial_still_rolls_back_after_slow_cleanup(self):
        def rollback(*args, **kwargs):
            self.assertFalse(self.alive, "changing installed files while the renderer is still running")
            self.assertGreater(self.now, q.UPDATE_TRIAL)
            return True

        self.age_at_exit = q.UPDATE_TRIAL - 1
        questlog_update.rollback.side_effect = rollback
        result = self.run_update_trial()
        questlog_update.rollback.assert_called_once()
        self.assertEqual(result, 0)
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_crash_after_trial_never_rolls_back(self):
        self.age_at_exit = q.UPDATE_TRIAL + 1
        self.assertNotEqual(self.run_update_trial(), 0)
        questlog_update.rollback.assert_not_called()
        self.assertEqual(q.launch_questlog.call_count, 1)

    def test_trial_crash_with_restart_already_requested_rolls_back_first(self):
        def request_before_crash():
            q.Captures.call_args.args[3]["last_packet"] = self.now
            self.request_restart()
            self.first.poll.side_effect = self.crash

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        self.age_at_exit = 2
        self.first.poll.side_effect = request_before_crash
        self.assertEqual(q.main(), 0)
        questlog_update.rollback.assert_called_once()
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_trial_crash_while_stopping_tray_for_an_immediate_restart(self):
        def stop_tray():
            if self.MAIN in self.alive:
                self.first.poll.return_value = self.crash()

        def rollback(*args, **kwargs):
            self.assertFalse(self.alive)
            self.assertEqual(q.launch_questlog.call_count, 1, "relaunched the failed update before rollback")
            return True

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        self.age_at_exit = 2
        self.first.poll.side_effect = self.request_restart  # No recent packets, so restart is due immediately.
        self.first.wait.side_effect = lambda timeout: self.first.returncode
        q.Tray.return_value.stop.side_effect = stop_tray
        q.run_ctl.side_effect = lambda *args, deadline=None: 1  # Only the renderer remains. No main window to close.
        questlog_update.rollback.side_effect = rollback
        self.assertEqual(q.main(), 0)
        questlog_update.rollback.assert_called_once()
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_delayed_handover_during_intentional_restart_is_not_a_trial_failure(self):
        def open_and_restart():
            q.Tray.call_args.args[0].put("open")
            self.request_restart()

        def window(start_again, pending, *, session):
            task = q.WindowHandover(mock.Mock(), session)
            task.process.wait.side_effect = [q.subprocess.TimeoutExpired("handover", 5), 0]
            return task

        def end(session, command, log_path, *, expected=None, deadline=None):
            if command == "end-session":
                self.first.poll.return_value = self.first.returncode = 0
            return self.control(session, command, log_path)

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        self.first.poll.side_effect = open_and_restart
        q.show_questlog_window.side_effect = window
        q.run_ctl.side_effect = end
        follow_up = mock.Mock(returncode=0)
        follow_up.poll.side_effect = lambda: self.advance(q.UPDATE_TRIAL + 1) or 0

        def launch(*args, **kwargs):
            if q.launch_questlog.call_count == 1:
                return self.launch(*args, **kwargs)
            return follow_up

        q.launch_questlog.side_effect = launch
        self.assertEqual(q.main(), 0)
        questlog_update.rollback.assert_not_called()
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_trial_crash_during_window_handover_before_an_immediate_restart(self):
        def open_and_restart():
            self.advance(q.UPDATE_TRIAL - 2)
            q.Tray.call_args.args[0].put("open")
            self.request_restart()

        def finish_handover():
            self.first.poll.return_value = self.crash()
            return True

        def rollback(*args, **kwargs):
            self.assertFalse(self.alive)
            self.assertEqual(q.launch_questlog.call_count, 1, "relaunched the failed update before rollback")
            return True

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        self.age_at_exit = 1
        self.first.poll.side_effect = open_and_restart
        handover = q.show_questlog_window.return_value
        handover.finish.side_effect = finish_handover
        q.run_ctl.side_effect = lambda *args, deadline=None: 1  # Only the renderer remains.
        questlog_update.rollback.side_effect = rollback
        self.assertEqual(q.main(), 0)
        handover.finish.assert_called_once()
        questlog_update.rollback.assert_called_once()
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_renderer_exiting_after_classification_does_not_block_rollback(self):
        def read_proc(path, *args):
            value = self.read_proc(path, *args)
            if path == f"/proc/{self.RENDERER}/status" and self.RENDERER in self.alive:
                self.alive.remove(self.RENDERER)
                self.events.append("renderer exited")
            return value

        self.age_at_exit = 3
        with mock.patch.object(q, "_read", side_effect=read_proc):
            self.assertEqual(self.run_update_trial(), 0)
        self.assertIn("renderer exited", self.events)
        questlog_update.rollback.assert_called_once()
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_quit_during_crash_cleanup_rolls_back_without_reopening(self):
        def closing(*args, **kwargs):
            q.Tray.call_args.args[0].put("quit")
            self.signal_questlog(*args, **kwargs)

        q.signal_questlog.side_effect = closing
        self.age_at_exit = 1
        self.assertEqual(self.run_update_trial(), 0)
        questlog_update.rollback.assert_called_once()
        self.assertEqual(q.launch_questlog.call_count, 1)

    def reopen_after_window_exit(self, request, *, crash=False):
        def quit_during_save():
            q.Captures.call_args.args[3]["last_packet"] = self.now
            q.Tray.call_args.args[0].put("quit")
            self.first.poll.side_effect = None

        def close_window(session, command, path):
            self.assertEqual(command, "close-window")
            # Questlog is configured to exit when its window is closed.
            self.first.poll.return_value = self.first.returncode = -9 if crash else 0
            self.alive.remove(self.MAIN)

        def reopen(*args, **kwargs):
            q.Tray.call_args.args[0].put(request)
            self.signal_questlog(*args, **kwargs)

        def launch(*args, **kwargs):
            if self.events:
                self.advance(q.UPDATE_TRIAL + 1)
            return self.launch(*args, **kwargs)

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        self.first.poll.side_effect = quit_during_save
        q.run_ctl_async.side_effect = close_window
        q.signal_questlog.side_effect = reopen
        q.launch_questlog.side_effect = launch
        self.assertEqual(q.main(), 0)
        q.run_ctl_async.assert_called_once()
        self.assertEqual(questlog_update.rollback.call_count, int(crash))
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_open_after_a_deliberate_window_exit_does_not_reject_the_update(self):
        self.reopen_after_window_exit("open")

    def test_keep_after_a_deliberate_window_exit_does_not_reject_the_update(self):
        self.reopen_after_window_exit("keep")

    def test_open_when_the_delayed_quit_crashes_rolls_back_before_reopening(self):
        self.reopen_after_window_exit("open", crash=True)

    def cancel_before_window_exit(self, request, *, late=False, crash=False):
        def poll():
            if self.now == 0:
                q.Captures.call_args.args[3]["last_packet"] = self.now
                q.Tray.call_args.args[0].put("quit")
            elif self.now == 0.5:
                q.Tray.call_args.args[0].put(request)
            elif self.now >= (q.SAVE_WAIT + 1 if late else 1):
                self.alive.clear()
                self.first.returncode = -9 if crash else 0
                return self.first.returncode

        def launch(*args, **kwargs):
            if self.events:
                self.advance(q.UPDATE_TRIAL + 1)
            return self.launch(*args, **kwargs)

        self.settings.auto_update = True
        q.prepare_questlog.side_effect = [True, False]
        questlog_update.rollback.return_value = True
        q.launch_questlog.side_effect = launch
        self.first.poll.side_effect = poll
        self.assertEqual(q.main(), 0)
        q.run_ctl_async.assert_called_once()
        self.assertEqual(questlog_update.rollback.call_count, int(late or crash))
        self.assertEqual(q.launch_questlog.call_count, 2)

    def test_keep_arriving_before_the_window_exits_still_reopens_the_trial(self):
        self.cancel_before_window_exit("keep")

    def test_open_arriving_before_the_window_exits_still_reopens_the_trial(self):
        self.cancel_before_window_exit("open")

    def test_cancelled_window_close_cannot_mask_a_crash(self):
        self.cancel_before_window_exit("open", crash=True)

    def test_cancelled_window_close_expires_with_the_save_deadline(self):
        self.cancel_before_window_exit("keep", late=True)

    def request_on_retry(self, action):
        def poll():
            self.alive.discard(self.RENDERER)
            if self.now >= q.START_WAIT:
                q.Tray.call_args.args[0].put(action)
                self.first.poll.side_effect = None

        self.first.poll.side_effect = poll
        with mock.patch.object(q, "end_hung_questlog", side_effect=lambda session: self.alive.clear()) as end:
            self.assertEqual(q.main(), 0)
        end.assert_called_once()

    def test_quit_on_startup_retry_skips_the_replacement(self):
        self.request_on_retry("quit")
        self.assertEqual(self.events, ["launch", "wait"])

    def test_restart_on_startup_retry_opens_exactly_one_replacement(self):
        self.request_on_retry("restart")
        self.assertEqual(self.events, ["launch", "wait", "launch"])
        self.assertFalse(q.launch_questlog.call_args.kwargs["hidden"])
