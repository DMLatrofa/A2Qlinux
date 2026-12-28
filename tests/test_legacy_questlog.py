"""Recover a pre-fingerprint launch only when the old Proton command identifies it."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from a2qlinux import launcher as q


class LegacyQuestlogTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.prefix = self.folder / "pfx"
        self.prefix.mkdir()
        self.exe = self.folder / "Questlog.exe"
        state = self.folder / "proton-stream"
        state.mkdir()
        self.session = q.QuestlogSession(mock.Mock(prefix=self.prefix), state)
        self.bridge = "127.0.0.1:12345:" + "1" * 64
        self.env = {"QUESTLOG_PROTON_BRIDGE": self.bridge, "STEAM_COMPAT_DATA_PATH": str(self.folder),
                    "PWD": str(self.folder)}
        self.files = {pid: dict(self.env, WINEPREFIX=str(self.prefix)) for pid in (1, 2)}
        self.files["3"] = self.env
        self.marker = state / "questlog.exit"
        self.proton = f"/steam/proton\0runinprefix\0{self.exe}\0--no-sandbox\0"
        self.shell = f'/bin/sh\0-c\0"$@"; echo $? > "$0"\0{self.marker}\0' + self.proton
        self.commands = {"3": self.shell}
        self.image = "Z:" + str(self.exe).replace("/", "\\") + "\0"
        self.enterContext(mock.patch.object(q, "os", wraps=os))
        q.os.scandir.side_effect = lambda path: [Path(pid) for pid in self.commands]
        self.enterContext(mock.patch.object(q, "process_environment", side_effect=self.files.__getitem__))
        self.enterContext(mock.patch.object(q, "_read", side_effect=self.read_proc))
        self.enterContext(mock.patch.object(q, "log"))

    def read_proc(self, path, *args):
        if Path(path).name == "status":
            return f"Uid:\t{os.getuid()}\n"
        return self.commands.get(Path(path).parent.name, self.image)

    def add_runtime(self, bridge):
        for pid, name in (("4", "srt-bwrap"), ("5", "pv-adverb")):
            self.commands[pid] = f"{name}\0--\0" + self.shell
            self.files[pid] = dict(self.env, QUESTLOG_PROTON_BRIDGE=bridge)

    def test_old_runtime_can_still_host_the_game_after_a_new_questlog_start(self):
        self.add_runtime(self.bridge[:-1] + "2")
        self.commands["6"] = "python3\0" + self.proton
        self.files["6"] = self.env
        self.assertTrue(self.session.adopt_legacy(self.exe, {1, 2}))
        self.assertTrue(self.session.owns(1) and self.session.owns(2))

    def test_runtime_alone_does_not_authorise_recovery(self):
        self.commands.clear()
        self.add_runtime(self.bridge)
        self.assertFalse(self.session.adopt_legacy(self.exe, {1, 2}))
        self.assertFalse(self.session.path.exists())

    def test_live_proton_still_needs_its_own_exit_wrapper(self):
        self.commands["3"] = "/usr/bin/python3\0" + self.proton
        self.add_runtime(self.bridge[:-1] + "2")
        self.assertFalse(self.session.adopt_legacy(self.exe, {1, 2}))
        self.assertFalse(self.session.path.exists())
        self.add_runtime(self.bridge)
        self.assertTrue(self.session.adopt_legacy(self.exe, {1, 2}))

    def test_python_tool_cannot_make_a_stale_runtime_look_live(self):
        self.add_runtime(self.bridge)
        self.commands["3"] = "/usr/bin/python-config\0" + self.proton
        self.assertFalse(self.session.adopt_legacy(self.exe, {1, 2}))
        self.assertFalse(self.session.path.exists())
        self.commands["3"] = "/usr/bin/python3.14\0" + self.proton
        self.assertTrue(self.session.adopt_legacy(self.exe, {1, 2}))

    def test_two_live_bridges_are_ambiguous_even_if_only_one_matches_questlog(self):
        other = self.bridge[:-1] + "2"
        self.add_runtime(other)
        self.files["6"] = dict(self.env, QUESTLOG_PROTON_BRIDGE=other)
        for command in (self.shell, "python3\0" + self.proton):
            with self.subTest(command=command):
                self.commands["6"] = command
                self.assertFalse(self.session.adopt_legacy(self.exe, {1, 2}))
                self.assertFalse(self.session.path.exists())

    def test_conflicting_live_proton_blocks_recovery_even_without_its_wrapper(self):
        self.commands["4"] = "python3\0" + self.proton
        self.files["4"] = dict(self.env, QUESTLOG_PROTON_BRIDGE=self.bridge[:-1] + "2")
        self.assertFalse(self.session.adopt_legacy(self.exe, {1, 2}))
        self.assertFalse(self.session.path.exists())

    def test_legacy_launch_can_be_recovered_without_storing_the_credential(self):
        self.session.adopt_legacy(self.exe, {1, 2})
        self.assertTrue(self.session.owns(1) and self.session.owns(2))
        self.assertEqual(self.session.path.read_bytes(), self.session.fingerprint(self.bridge))
        self.assertNotIn(self.bridge.encode(), self.session.path.read_bytes())

    def test_unrelated_or_ambiguous_processes_are_left_alone(self):
        for change in ({"QUESTLOG_PROTON_BRIDGE": ""}, {"QUESTLOG_PROTON_BRIDGE": self.bridge[:-1] + "2"},
                       {"WINEPREFIX": "/elsewhere"}, {"STEAM_COMPAT_DATA_PATH": "/elsewhere"},
                       {"PWD": "/other"}, {"A2QLINUX_QUESTLOG_EXIT": "/new.exit"}):
            with self.subTest(change=list(change)), mock.patch.dict(self.files[2], change):
                self.session.adopt_legacy(self.exe, {1, 2})
                self.assertIsNone(self.session.digest)
        self.assertFalse(self.session.path.exists())

    def test_bridge_alone_or_a_different_launch_does_not_authorise_recovery(self):
        for command in ("", self.shell.replace(str(self.exe), "/other/Questlog.exe"),
                        "python3\0" + self.proton, self.shell.replace("questlog.exit", "another.exit")):
            with self.subTest(command=command), mock.patch.dict(self.commands, {"3": command}):
                self.session.adopt_legacy(self.exe, {1, 2})
                self.assertIsNone(self.session.digest)
        with mock.patch.object(self, "image", "Z:\\elsewhere\\Questlog.exe\0"):
            self.session.adopt_legacy(self.exe, {1, 2})
            self.assertIsNone(self.session.digest)

    def test_existing_fingerprint_cannot_be_replaced_by_legacy_evidence(self):
        self.session.claim("newer")
        self.session.adopt_legacy(self.exe, {1, 2})
        self.assertFalse(self.session.owns(1))
        self.assertEqual(self.session.path.read_bytes(), self.session.fingerprint("newer"))

    def test_old_wine_image_uses_the_selected_prefix_drive_mapping(self):
        devices = self.prefix / "dosdevices"
        devices.mkdir()
        (devices / "c:").symlink_to(self.folder)
        (devices / "q:").symlink_to(self.prefix)
        with mock.patch.object(self, "image", "Q:\\Questlog.exe\0"):
            self.session.adopt_legacy(self.exe, {1, 2})
            self.assertIsNone(self.session.digest)
        with mock.patch.object(self, "image", "C:\\Questlog.exe\0"):
            self.assertTrue(self.session.adopt_legacy(self.exe, {1, 2}))
