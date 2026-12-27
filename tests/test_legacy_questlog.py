"""Recover a pre-fingerprint launch only when the old Proton command identifies it."""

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
        self.command = ("3", self.exe, state / "questlog.exit")
        self.enterContext(mock.patch.object(q, "proton_invocations", return_value=[self.command]))
        self.enterContext(mock.patch.object(q, "process_environment", side_effect=self.files.__getitem__))
        self.enterContext(mock.patch.object(q, "_read", return_value="Z:" + str(self.exe).replace("/", "\\") + "\0"))
        self.enterContext(mock.patch.object(q, "log"))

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
        pid, exe, marker = self.command
        for wrappers in ([], [(pid, Path("/other/Questlog.exe"), marker)], [(pid, exe, None)],
                         [(pid, exe, marker.with_name("another.exit"))]):
            with self.subTest(wrappers=wrappers), mock.patch.object(q, "proton_invocations", return_value=wrappers):
                self.session.adopt_legacy(self.exe, {1, 2})
                self.assertIsNone(self.session.digest)
        with mock.patch.object(q, "_read", return_value="Z:\\elsewhere\\Questlog.exe\0"):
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
        with mock.patch.object(q, "_read", return_value="Q:\\Questlog.exe\0"):
            self.session.adopt_legacy(self.exe, {1, 2})
            self.assertIsNone(self.session.digest)
        with mock.patch.object(q, "_read", return_value="C:\\Questlog.exe\0"):
            self.assertTrue(self.session.adopt_legacy(self.exe, {1, 2}))
