"""Launcher settings: bot count / skill normalisation, persistence and CLI precedence."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402


class BotSettings(unittest.TestCase):
    def test_bot_count_clamped_and_bad_input_defaults(self):
        self.assertEqual(launcher.normalize_bots(0), 0)
        self.assertEqual(launcher.normalize_bots("8"), 8)
        self.assertEqual(launcher.normalize_bots(99), 8)
        self.assertEqual(launcher.normalize_bots(-3), 0)
        self.assertEqual(launcher.normalize_bots(" 4 "), 4)
        self.assertEqual(launcher.normalize_bots("abc"), launcher.DEFAULT_CONFIG["bots"])
        self.assertEqual(launcher.normalize_bots(None, default=2), 2)

    def test_skill_normalised(self):
        self.assertEqual(launcher.normalize_skill("Veteran"), "veteran")
        self.assertEqual(launcher.normalize_skill("nonsense"), "mixed")
        self.assertEqual(launcher.normalize_skill(None), "mixed")
        self.assertEqual(launcher.normalize_skill("x", default="rookie"), "rookie")

    def test_every_skill_has_help_text(self):
        self.assertEqual(set(launcher.BOT_SKILLS), set(launcher.BOT_SKILL_HELP))

    def test_cli_beats_saved_config_beats_default(self):
        cfg = {"bots": 6, "bot_skill": "veteran"}
        self.assertEqual(launcher.resolve_bot_settings(None, None, cfg), (6, "veteran"))
        self.assertEqual(launcher.resolve_bot_settings(2, None, cfg), (2, "veteran"))
        self.assertEqual(launcher.resolve_bot_settings(None, "rookie", cfg), (6, "rookie"))
        self.assertEqual(launcher.resolve_bot_settings(0, "regular", cfg), (0, "regular"))
        self.assertEqual(launcher.resolve_bot_settings(None, None, {}), (5, "mixed"))
        self.assertEqual(launcher.resolve_bot_settings(50, "bad", cfg), (8, "mixed"))


class ConfigPersistence(unittest.TestCase):
    def test_defaults_when_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = launcher.load_config(Path(d))
            self.assertEqual((cfg["bots"], cfg["bot_skill"], cfg["mode"]), (5, "mixed", "solo"))

    def test_old_config_without_skill_is_upgraded(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "launcher_config.json").write_text(json.dumps({"mode": "remote", "remote_ip": "1.2.3.4", "bots": 3}))
            cfg = launcher.load_config(Path(d))
            self.assertEqual((cfg["mode"], cfg["remote_ip"], cfg["bots"], cfg["bot_skill"]), ("remote", "1.2.3.4", 3, "mixed"))

    def test_corrupt_values_are_repaired(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "launcher_config.json").write_text(json.dumps({"bots": 500, "bot_skill": "godlike"}))
            cfg = launcher.load_config(Path(d))
            self.assertEqual((cfg["bots"], cfg["bot_skill"]), (8, "mixed"))
            (Path(d) / "launcher_config.json").write_text("{not json")
            self.assertEqual(launcher.load_config(Path(d))["bots"], 5)

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            launcher.save_config(Path(d), {"mode": "solo", "bots": 7, "bot_skill": "rookie"})
            cfg = launcher.load_config(Path(d))
            self.assertEqual((cfg["bots"], cfg["bot_skill"]), (7, "rookie"))

    def test_embedded_server_receives_settings(self):
        with tempfile.TemporaryDirectory() as d:
            srv = launcher.EmbeddedServer(Path(d), bots=12, bot_skill="Veteran")
            self.assertEqual((srv.bots, srv.bot_skill), (8, "veteran"))


if __name__ == "__main__":
    unittest.main()
