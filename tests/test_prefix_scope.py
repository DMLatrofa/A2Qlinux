"""Launcher decisions when two Steam installations have the same game's app ID."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from a2qlinux import launcher as q
from a2qlinux import proton


class PrefixScopeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ours = root / "A" / str(q.APPID) / "pfx"
        self.other = root / "B" / str(q.APPID) / "pfx"
        for prefix in (self.ours, self.other):
            prefix.mkdir(parents=True)

        # Model only our stand-ins. Neither scanning /proc nor signalling real
        # processes is safe in a test that uses the actual game ID.
        self.session = q.QuestlogSession(proton.Wine(self.ours, []), self.ours.parent)
        self.files = {}
        self.enterContext(mock.patch.object(q, "_read", side_effect=self.read))
        self.enterContext(mock.patch.object(q, "os", wraps=os))
        q.os.scandir.side_effect = lambda _: [Path(pid) for pid in self.files]
        q.os.pidfd_open.return_value = 47
        q.os.close = mock.Mock()
        self.enterContext(mock.patch.object(q, "log"))
        self.enterContext(mock.patch.object(q, "STEAM_HELPER_WAIT", 0))
        self.send = self.enterContext(mock.patch.object(q.signal, "pidfd_send_signal"))

    def read(self, path, limit=262144):
        path = Path(path)
        return self.files[path.parent.name][path.name]

    def process(self, pid, args, **env):
        self.files[str(pid)] = {
            "cmdline": "\0".join(args) + "\0",
            "status": f"Uid:\t{os.getuid()}\nState:\tS\n",
            "environ": "".join(f"{key}={value}\0" for key, value in env.items()),
        }

    def test_only_steam_in_the_selected_prefix_may_request_a_shutdown(self):
        self.process(101, ["python3", "/B/proton", "waitforexitandrun", "/B/AION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.other.parent, SteamAppId=q.APPID)
        self.assertFalse(q.steam_launch_pending(q.APPID, self.ours))
        self.assertIsNone(q.running_game_proton(q.APPID, self.ours))
        self.process(102, ["python3", "/A/proton", "waitforexitandrun", "/A/AION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.ours.parent)
        self.process(103, ["AION2.exe"], WINEPREFIX=self.other, SteamAppId=q.APPID)
        self.assertTrue(q.steam_launch_pending(q.APPID, self.ours))
        self.assertEqual(q.running_game_proton(q.APPID, self.ours), Path("/A"))
        self.process(104, ["AION2.exe"], WINEPREFIX=self.ours)
        self.assertFalse(q.steam_launch_pending(q.APPID, self.ours))

    def test_proton_uses_compatdata_even_if_it_inherited_a_wine_prefix(self):
        self.process(101, ["python3", "/B/proton", "waitforexitandrun", "/B/AION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.other.parent, WINEPREFIX=self.ours)
        self.assertFalse(q.steam_launch_pending(q.APPID, self.ours))

    def test_only_the_expected_steam_app_and_executable_can_request_a_shutdown(self):
        self.process(101, ["python3", "/A/proton", "waitforexitandrun", "/A/AION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.ours.parent, SteamAppId="999999901")
        self.process(102, ["python3", "/A/proton", "waitforexitandrun", "/A/FakeAION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.ours.parent)
        self.assertFalse(q.steam_launch_pending(q.APPID, self.ours))

    def test_wait_cancels_when_only_another_installation_has_started(self):
        self.process(101, ["AION2.exe"], WINEPREFIX=self.other, SteamAppId=q.APPID)
        with mock.patch.object(q, "time") as clock, mock.patch.object(q, "process_table", return_value={}):
            clock.monotonic.side_effect = [0, 10]
            q.wait_for_game_or_cancel(q.APPID, self.ours)
            clock.sleep.assert_called_once_with(0.5)

    def test_only_a_new_play_in_this_prefix_can_trigger_game_join(self):
        for pid, prefix in ((101, self.other), (102, self.ours)):
            self.process(pid, ["python3", "/game/proton", "waitforexitandrun", "/game/AION2.exe"],
                         STEAM_COMPAT_DATA_PATH=prefix.parent, SteamAppId=q.APPID)
        join = q.GameJoin()
        self.session.wine.folder = Path("/different")
        played = {102}
        with mock.patch.object(q.os, "kill") as send:
            self.assertIsNone(join.check(q.APPID, self.session, 0, played))
            self.process(103, ["python3", "/game/proton", "waitforexitandrun", "/game/AION2.exe"],
                         STEAM_COMPAT_DATA_PATH=self.ours.parent, SteamAppId=q.APPID)
            self.assertIn("another Proton", join.check(q.APPID, self.session, 1, played))
            self.assertEqual(join.proton, 103)
            send.assert_not_called()

    def test_replacing_the_locked_prefix_does_not_let_game_join_signal_a_waiter(self):
        self.process(101, ["python3", "/game/proton", "waitforexitandrun", "/game/AION2.exe"],
                     STEAM_COMPAT_DATA_PATH=self.ours.parent, SteamAppId=q.APPID)
        self.process(102, ["/game/bin/wineserver", "-w"], WINEPREFIX=self.ours)
        self.session.wine.folder = Path("/game")
        def replace(pid):
            self.assertEqual(pid, 102)
            self.ours.rename(self.ours.with_name("old"))
            self.ours.mkdir()
            return 47
        q.os.pidfd_open.side_effect = replace
        with mock.patch.object(q.os, "kill") as raw, \
                mock.patch.object(q, "process_table", return_value={102: (101, "", "/game/bin/wineserver")}):
            with self.assertRaisesRegex(RuntimeError, "no longer matches"):
                q.GameJoin().check(q.APPID, self.session, 0)
        raw.assert_not_called()
        self.send.assert_not_called()
        q.os.close.assert_called_once_with(47)

    def test_only_blockers_in_the_selected_prefix_are_named(self):
        table = {101: (1, "", r"C:\tools\One.exe"), 102: (1, "", r"C:\tools\Two.exe")}
        for pid, prefix in ((101, self.other), (102, self.ours)):
            self.process(pid, [table[pid][2]], WINEPREFIX=prefix, SteamAppId=q.APPID)
        with mock.patch.object(q, "process_table", return_value=table):
            self.assertEqual(q.other_programs(q.APPID, self.ours), {102: "Two.exe"})

    def test_same_app_in_another_prefix_cannot_delay_release(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.other, SteamAppId=q.APPID)
        with mock.patch.object(q, "wine_session_running", return_value=False) as running:
            self.assertTrue(q.release_steam_after_questlog(self.session))
            running.assert_not_called()
        self.send.assert_not_called()

    def test_only_a_verified_steam_helper_counts_for_release(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)
        self.process(102, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId="999999901")
        self.process(103, ["steam.exe"], SteamAppId=q.APPID)
        self.process(104, ["steam.exe"], WINEPREFIX=self.other, SteamAppId=q.APPID)
        self.process(105, ["steam.exe"], STEAM_COMPAT_DATA_PATH=self.ours.parent, SteamAppId="999999901")
        self.process(106, ["steam.exe"], STEAM_COMPAT_DATA_PATH=self.other.parent, WINEPREFIX=self.ours)
        self.assertEqual(q.game_processes(q.APPID, ["steam.exe"], self.ours)["steam.exe"], {101})

    def test_game_with_no_app_id_or_no_readable_environment_vetoes_signal(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)
        for env in ({"WINEPREFIX": self.ours}, {}, {"SteamAppId": "999999901"},
                    {"WINEPREFIX": self.other, "STEAM_COMPAT_DATA_PATH": self.ours.parent},
                    {"WINEPREFIX": self.ours.parent / "missing"}):
            with self.subTest(env=env):
                self.send.reset_mock()
                self.process(102, ["AION2.exe"], **env)
                q.end_game_steam_helper("after session end", {101}, self.session)
                self.send.assert_not_called()

    def test_game_appearing_while_helper_is_being_pinned_vetoes_signal(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)

        def pin(pid):
            self.process(102, ["AION2.exe"])
            self.files["102"]["status"] = ""
            return 47

        q.os.pidfd_open.side_effect = pin
        q.end_game_steam_helper("after session end", {101}, self.session)
        q.os.pidfd_open.assert_called_once_with(101)
        self.send.assert_not_called()

    def test_compatdata_folder_alone_never_authorises_a_steam_signal(self):
        self.process(101, [r"Z:\Tools\steam.exe"], WINEPREFIX=self.ours, STEAM_COMPAT_DATA_PATH=self.ours.parent)
        with mock.patch.object(q, "wine_session_running", return_value=False):
            q.release_steam_after_questlog(self.session)
        q.end_game_steam_helper("during a test", {101}, self.session)
        self.send.assert_not_called()

    def test_unreadable_owner_of_a_second_browser_blocks_native_window_commands(self):
        self.session.claim("test-bridge")
        self.process(100, ["Questlog.exe"], WINEPREFIX=self.ours, QUESTLOG_PROTON_BRIDGE="test-bridge")
        self.process(101, ["Questlog.exe"], WINEPREFIX=self.ours, QUESTLOG_PROTON_BRIDGE="someone-else")
        self.files["101"]["status"] = ""
        with mock.patch.object(self.session.wine, "command") as command, \
                mock.patch.object(q.subprocess, "Popen") as start, self.assertRaisesRegex(RuntimeError, "ownership"):
            q.run_ctl(self.session, "end-session", self.session.log_path, expected={100})
        command.assert_not_called()
        start.assert_not_called()

    def test_game_in_another_prefix_does_not_prevent_releasing_this_one(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)
        self.process(102, ["AION2.exe"], WINEPREFIX=self.other, SteamAppId=q.APPID)
        q.end_game_steam_helper("after session end", {101}, self.session)
        self.send.assert_called_once_with(47, q.signal.SIGTERM)

    def test_game_prefix_keeps_steams_link_to_the_actual_wine_directory(self):
        relocated = self.ours.parents[1] / "relocated"
        self.ours.rename(relocated)
        self.ours.symlink_to(relocated)
        self.process(102, ["AION2.exe"], WINEPREFIX=relocated, STEAM_COMPAT_DATA_PATH=self.ours.parent)
        self.assertEqual(q.game_prefix(q.APPID), self.ours)

    def test_running_game_cannot_select_two_different_prefixes(self):
        self.process(102, ["AION2.exe"], WINEPREFIX=self.other, STEAM_COMPAT_DATA_PATH=self.ours.parent)
        with self.assertRaises(RuntimeError):
            q.game_prefix(q.APPID)

    def test_no_helper_signal_without_a_verified_prefix(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)
        q.end_game_steam_helper("after session end", {101}, None)
        self.send.assert_not_called()

    def test_inherited_prefix_cannot_hide_a_pending_questlog_command(self):
        self.process(101, ["python3", "/game/proton", "runinprefix", "/B/Questlog.exe"],
                     STEAM_COMPAT_DATA_PATH=self.ours.parent, WINEPREFIX=self.other)
        session = q.QuestlogSession(mock.Mock(prefix=self.ours), self.ours.parent)
        with self.assertRaises(RuntimeError):
            session.require_idle(Path("/A/Questlog.exe"))

    def test_another_prefix_cannot_update_the_same_pending_installation(self):
        executable = self.ours.parent / "Questlog.exe"
        marker = self.session.path.with_name("questlog-88-9.exit")
        marker.touch()
        self.process(101, ["python3", "/game/proton", "runinprefix", str(executable)],
                     STEAM_COMPAT_DATA_PATH=self.other.parent, A2QLINUX_QUESTLOG_EXIT=marker)
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(executable)
        self.send.assert_not_called()
        marker.write_text("0\n")
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(executable)
        self.files.clear()
        self.session.require_idle(executable)

    def test_missing_or_unrelated_marker_does_not_exempt_a_live_proton_interpreter(self):
        executable = self.ours.parent / "Questlog.exe"
        for name in ("questlog-88-9.exit", "foreign.exit"):
            with self.subTest(name=name):
                marker = self.session.path.with_name(name)
                self.process(101, ["python3", "/game/proton", "runinprefix", str(executable)],
                             WINEPREFIX=self.ours, A2QLINUX_QUESTLOG_EXIT=marker)
                with self.assertRaisesRegex(RuntimeError, "still running"):
                    self.session.require_idle(executable)

    def test_live_foreign_prefix_blocks_replacing_the_same_files_without_authorising_a_signal(self):
        executable = self.ours.parent / "Questlog.exe"
        self.process(101, ["Z:" + str(executable).replace("/", "\\")], WINEPREFIX=self.other)
        self.assertFalse(self.session.pids())
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(executable)
        self.session.require_idle(self.other.parent / "Questlog.exe")
        self.send.assert_not_called()

    def test_foreign_alias_can_only_block_updates_to_the_same_installation(self):
        executable = self.ours.parent / "Questlog.exe"
        executable.touch()
        alias = self.other.parent / "link"
        alias.symlink_to(executable.parent)
        program = str(alias / executable.name)
        for args in (["Z:" + program.replace("/", "\\")], ["python3", "/game/proton", "runinprefix", program]):
            with self.subTest(args=args):
                self.process(101, args, WINEPREFIX=self.other)
                self.assertFalse(self.session.pids())
                with self.assertRaisesRegex(RuntimeError, "still running"):
                    self.session.require_idle(executable)
                self.send.assert_not_called()

    def test_renamed_executable_link_only_vetoes_replacing_its_target(self):
        executable = self.ours.parent / "Questlog.exe"
        executable.touch()
        alias = self.other.parent / "meter.exe"
        alias.symlink_to(executable)
        for args in (["Z:" + str(alias).replace("/", "\\")], ["python3", "/game/proton", "runinprefix", str(alias)]):
            with self.subTest(args=args):
                self.process(101, args, WINEPREFIX=self.other)
                self.assertFalse(self.session.pids())
                with self.assertRaisesRegex(RuntimeError, "still running"):
                    self.session.require_idle(executable)
                self.session.require_idle(self.other.parent / "Questlog.exe")
                self.send.assert_not_called()

    def test_other_prefix_drive_mapping_protects_the_shared_files_only(self):
        executable = self.ours.parent / "Questlog.exe"
        for prefix, destination in ((self.other, executable.parent), (self.ours, self.other.parent)):
            devices = prefix / "dosdevices"
            devices.mkdir()
            (devices / "s:").symlink_to(destination)
        self.process(101, [r"S:\Questlog.exe"], WINEPREFIX=self.other)
        self.assertFalse(self.session.pids())
        with self.assertRaisesRegex(RuntimeError, "still running"):
            self.session.require_idle(executable)
        self.session.require_idle(self.other.parent / "Questlog.exe")
        self.send.assert_not_called()

    def test_pending_windows_arguments_use_the_other_prefix_drive_map_only_as_a_veto(self):
        executable = self.ours.parent / "Questlog.exe"
        devices = self.other / "dosdevices"
        devices.mkdir()
        (devices / "q:").symlink_to(executable.parent)
        for path in (r"Q:\Questlog.exe", "Z:" + str(executable).replace("/", "\\")):
            with self.subTest(path=path):
                self.process(101, ["python3", "/game/proton", "runinprefix", path],
                             STEAM_COMPAT_DATA_PATH=self.other.parent)
                with self.assertRaisesRegex(RuntimeError, "still running"):
                    self.session.require_idle(executable)
                self.session.require_idle(self.other.parent / "Questlog.exe")
                self.send.assert_not_called()

    def test_relative_launch_in_another_prefix_blocks_only_the_files_it_uses(self):
        executable = self.ours.parent / "Questlog.exe"
        for args in (["./Questlog.exe"], ["python3", "/game/proton", "runinprefix", "Questlog.exe"]):
            with self.subTest(args=args):
                self.process(101, args, WINEPREFIX=self.other)
                with mock.patch.object(q.os, "readlink", return_value=str(executable.parent)):
                    with self.assertRaisesRegex(RuntimeError, "still running"):
                        self.session.require_idle(executable)
                    self.session.require_idle(self.other.parent / "Questlog.exe")
                with mock.patch.object(q.os, "readlink", side_effect=PermissionError()):
                    with self.assertRaisesRegex(RuntimeError, "still running"):
                        self.session.require_idle(executable)
                self.send.assert_not_called()

    def test_same_path_replaced_after_helper_selection_blocks_signal(self):
        self.process(101, ["steam.exe"], WINEPREFIX=self.ours, SteamAppId=q.APPID)

        def replace(pid):
            self.ours.rename(self.ours.with_name("old"))
            self.ours.mkdir()
            return 47

        q.os.pidfd_open.side_effect = replace
        q.end_game_steam_helper("after session end", {101}, self.session)
        self.send.assert_not_called()

    def test_following_a_moved_prefix_cannot_authorize_its_replacement(self):
        relocated = self.ours.with_name("relocated")
        self.ours.rename(relocated)
        self.ours.symlink_to(relocated)
        session = q.QuestlogSession(proton.Wine(self.ours, []), self.ours.parent)
        self.process(101, ["steam.exe"], WINEPREFIX=relocated, SteamAppId=q.APPID)
        destination = self.ours.with_name("moved")
        relocated.rename(destination)
        relocated.mkdir()
        self.ours.unlink()
        self.ours.symlink_to(destination)
        q.end_game_steam_helper("after session end", {101}, session)
        self.send.assert_not_called()
