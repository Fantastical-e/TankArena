from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from tankarena.local_roster import discover, make_roster
from tankarena.local_play import NAMES


class LocalRosterTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("codex", "deepseek", "gemini", "spare"):
            (self.root / f"bot_{name}.py").write_text("raise RuntimeError('metadata only')", encoding="utf-8")

    def configure(self, **seats):
        (self.root / "local_roster.json").write_text(json.dumps(seats), encoding="utf-8")

    def test_explicit_seats_and_unconfigured_fourth(self):
        self.configure(green="bot_codex.py", red="bot_gemini.py", blue="bot_deepseek.py")
        roster = make_roster(discover(self.root), NAMES, "ai", None)
        self.assertEqual([(item["name"], item["source"]) for item in roster], [
            ("Gemini", "bot_gemini.py"), ("Codex", "bot_codex.py"),
            ("DeepSeek", "bot_deepseek.py"), ("Spare", "bot_spare.py"),
        ])

    def test_legacy_green_only_pin_and_sorted_remaining(self):
        self.configure(green="bot_gemini.py")
        self.assertEqual([p.name for p in discover(self.root)], [
            "bot_gemini.py", "bot_codex.py", "bot_deepseek.py", "bot_spare.py",
        ])

    def test_invalid_pins_rejected(self):
        for seats in (
            dict(green="bot_codex.py", blue="bot_deepseek.py"),
            dict(green="bot_codex.py", red="bot_codex.py"),
            dict(green="bot_missing.py"),
            dict(green="bot_codex.py", cyan="bot_gemini.py"),
        ):
            with self.subTest(seats=seats):
                self.configure(**seats)
                with self.assertRaisesRegex(ValueError, "local_roster.json"):
                    discover(self.root)
