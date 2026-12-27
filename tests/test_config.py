import os
import tempfile
import unittest
from pathlib import Path

from a2qlinux import config


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.toml"
        self.saved_env = os.environ.pop("QUESTLOG_DIR", None)

    def tearDown(self):
        if self.saved_env is not None:
            os.environ["QUESTLOG_DIR"] = self.saved_env
        else:
            os.environ.pop("QUESTLOG_DIR", None)
        self.tmp.cleanup()

    def load(self, text):
        self.path.write_text(text)
        return config.load(self.path)

    def test_missing_file_gives_defaults_and_no_problems(self):
        settings, problems = config.load(self.path)
        self.assertEqual(problems, [])
        self.assertEqual(settings.after_game, "keep")
        self.assertEqual(settings.after_game_delay, 15.0)
        self.assertTrue(settings.auto_update)
        self.assertEqual(settings.questlog_dir, Path.home() / "Games" / "Questlog")

    def test_values_are_read(self):
        settings, problems = self.load('after_game = "close"\nafter_game_delay = 20\nauto_update = false\n'
                                       'questlog_dir = "/opt/ql"\ninterface = "eth0"\n')
        self.assertEqual(problems, [])
        self.assertEqual((settings.after_game, settings.after_game_delay, settings.auto_update),
                         ("close", 20.0, False))
        self.assertEqual(settings.questlog_dir, Path("/opt/ql"))
        self.assertEqual(settings.interface, ("eth0",))

    def test_interface_takes_a_list_and_empty_means_all(self):
        settings, problems = self.load('interface = ["enp9s0", "proton0"]\n')
        self.assertEqual(problems, [])
        self.assertEqual(settings.interface, ("enp9s0", "proton0"))
        self.assertEqual(self.load('interface = ""\n')[0].interface, ())

    def test_only_a_boolean_false_disables_the_terminal(self):
        self.assertTrue(self.load("")[0].show_terminal)
        settings, problems = self.load("show_terminal = false\n")
        self.assertEqual(problems, [])
        self.assertFalse(settings.show_terminal)
        settings, problems = self.load('show_terminal = "false"\n')
        self.assertIn("show_terminal", problems[0])
        self.assertTrue(settings.show_terminal)

    def test_an_oversized_delay_does_not_prevent_loading_the_terminal_setting(self):
        settings, problems = self.load(f"show_terminal = false\nafter_game_delay = {10 ** 310}\n")
        self.assertFalse(settings.show_terminal)
        self.assertEqual(settings.after_game_delay, config.SETTINGS["after_game_delay"].default)
        self.assertEqual(len(problems), 1)
        self.assertIn("'after_game_delay' is too large", problems[0])

    def test_an_unknown_home_directory_does_not_prevent_loading_the_terminal_setting(self):
        settings, problems = self.load('show_terminal = false\nquestlog_dir = "~a2qlinux-test-no-such-user/Questlog"\n')
        self.assertFalse(settings.show_terminal)
        self.assertEqual(settings.questlog_dir, Path.home() / "Games" / "Questlog")
        self.assertEqual(len(problems), 1)
        self.assertIn("line 2: cannot expand", problems[0])

    def test_embedded_nul_in_a_folder_uses_the_default(self):
        settings, problems = self.load('show_terminal = false\nquestlog_dir = "bad\\u0000path"\n')
        self.assertFalse(settings.show_terminal)
        self.assertEqual(settings.questlog_dir, Path.home() / "Games" / "Questlog")
        self.assertEqual(len(problems), 1)
        self.assertIn("line 2", problems[0])

    def test_an_integer_over_the_parser_limit_is_reported(self):
        settings, problems = self.load("after_game_delay = " + "9" * 5000 + "\n")
        self.assertEqual(settings.after_game_delay, 15.0)
        self.assertEqual(len(problems), 1)

    def test_invalid_integer_setting_does_not_break_error_formatting(self):
        number = "0x" + "f" * 5000
        for value in (number, f"[{number}]"):
            settings, problems = self.load(f"show_terminal = false\ninterface = {value}\n")
            self.assertFalse(settings.show_terminal)
            self.assertEqual(len(problems), 1)
            self.assertIn("interface", problems[0])

    def test_nonfinite_delays_keep_their_defaults(self):
        settings, problems = self.load("after_game_delay = nan\nupdate_check_hours = inf\n")
        self.assertEqual((settings.after_game_delay, settings.update_check_hours), (15.0, 6.0))
        self.assertEqual(len(problems), 2)

    def test_interface_list_of_non_names_is_reported(self):
        settings, problems = self.load('interface = ["enp9s0", 3]\n')
        self.assertEqual(len(problems), 1)
        self.assertIn("interface names", problems[0])
        self.assertEqual(settings.interface, ())

    def test_unknown_setting_is_reported_with_its_line(self):
        settings, problems = self.load('auto_update = true\nafter_gaem = "close"\n')
        self.assertEqual(len(problems), 1)
        self.assertIn("line 2", problems[0])
        self.assertIn("after_gaem", problems[0])
        self.assertEqual(settings.after_game, "keep")

    def test_wrong_type_wrong_choice_and_too_small_use_the_default(self):
        settings, problems = self.load('auto_update = "yes"\nafter_game = "never"\nafter_game_delay = 5\n')
        self.assertEqual(len(problems), 3)
        self.assertTrue(settings.auto_update)
        self.assertEqual(settings.after_game, "keep")
        self.assertEqual(settings.after_game_delay, 15.0)
        self.assertIn("at least 10.5", problems[2])

    def test_a_bool_is_not_taken_for_a_number(self):
        settings, problems = self.load("update_check_hours = true\n")
        self.assertEqual(len(problems), 1)
        self.assertEqual(settings.update_check_hours, 6.0)

    def test_broken_file_is_reported_and_defaults_used(self):
        settings, problems = self.load('after_game = "close\n')
        self.assertEqual(len(problems), 1)
        self.assertIn("not valid TOML", problems[0])
        self.assertEqual(settings.after_game, "keep")

    def test_environment_overrides_the_file(self):
        os.environ["QUESTLOG_DIR"] = "/env/ql"
        settings, _ = self.load('questlog_dir = "/file/ql"\n')
        self.assertEqual(settings.questlog_dir, Path("/env/ql"))

    def test_template_loads_cleanly_and_carries_the_folder(self):
        settings, problems = self.load(config.template(Path("/games/Questlog")))
        self.assertEqual(problems, [])
        self.assertEqual(settings.questlog_dir, Path("/games/Questlog"))
        self.assertEqual(settings.after_game, "keep")

    def test_a_wrong_type_is_shown_as_the_user_wrote_it(self):
        self.assertIn("must be true or false, not 'no'", self.load('show_terminal = "no"\n')[1][0])
        self.assertIn("must be a number, not 'six'", self.load('update_check_hours = "six"\n')[1][0])
        self.assertIn("not ['eth0', 5]", self.load('interface = ["eth0", 5]\n')[1][0])
        long = self.load(f'show_terminal = "{"x" * 500}"\n')[1][0]
        self.assertIn("xxx...", long)
        self.assertNotIn("x" * 60, long)


class SetQuestlogDirTest(unittest.TestCase):
    """a2qlinux-setup --questlog-dir writes the folder into the settings file, new or existing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "a2qlinux" / "config.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_missing_file_is_created_with_the_folder(self):
        config.set_questlog_dir("/games/QL", self.path)
        settings, problems = config.load(self.path)
        self.assertEqual((settings.questlog_dir, problems), (Path("/games/QL"), []))
        self.assertIn("after_game", self.path.read_text())          # the full template

    def test_an_existing_file_changes_only_that_line(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('# mine\nquestlog_dir = "/old"\nauto_update = false   # off\n')
        config.set_questlog_dir("/new/QL", self.path)
        self.assertEqual(self.path.read_text(), '# mine\nquestlog_dir = "/new/QL"\nauto_update = false   # off\n')

    def test_a_file_without_the_line_gets_it_added(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("auto_update = false")
        config.set_questlog_dir("/new/QL", self.path)
        settings, problems = config.load(self.path)
        self.assertEqual((settings.questlog_dir, settings.auto_update, problems), (Path("/new/QL"), False, []))

    def test_quotes_and_backslashes_in_the_folder_survive(self):
        config.set_questlog_dir('/games/"odd" \\ name', self.path)
        self.assertEqual(config.load(self.path)[0].questlog_dir, Path('/games/"odd" \\ name'))


if __name__ == "__main__":
    unittest.main()
