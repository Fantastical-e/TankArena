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
        for name in ("codex", "deepseek", "gemini", "minimax", "spare"):
            (self.root / f"bot_{name}.py").write_text("raise RuntimeError('metadata only')", encoding="utf-8")

    def configure(self, **seats):
        (self.root / "local_roster.json").write_text(json.dumps(seats), encoding="utf-8")

    def test_explicit_four_seats(self):
        (self.root / "bot_spare.py").unlink()
        self.configure(green="bot_codex.py", red="bot_minimax.py", blue="bot_deepseek.py", purple="bot_gemini.py")
        roster = make_roster(discover(self.root), NAMES, "ai", None)
        self.assertEqual([(e["name"], e["source"]) for e in roster], [
            ("MiniMax", "bot_minimax.py"), ("ChatGPT", "bot_codex.py"),
            ("DeepSeek", "bot_deepseek.py"), ("Gemini", "bot_gemini.py"),
        ])

    def test_two_and_three_entrant_prefixes(self):
        for count in (2, 3):
            with self.subTest(count=count):
                paths = [self.root / file for file in ("bot_codex.py", "bot_minimax.py", "bot_deepseek.py")]
                roster = make_roster(paths[:count], NAMES, "ai", None)
                expected = ["MiniMax", "ChatGPT", "DeepSeek"][:count]
                self.assertEqual([e["name"] for e in roster], expected)

    def test_explicit_seats_and_unconfigured_fourth(self):
        (self.root / "bot_minimax.py").unlink()
        self.configure(green="bot_codex.py", red="bot_gemini.py", blue="bot_deepseek.py")
        roster = make_roster(discover(self.root), NAMES, "ai", None)
        self.assertEqual([(item["name"], item["source"]) for item in roster], [
            ("Gemini", "bot_gemini.py"), ("ChatGPT", "bot_codex.py"),
            ("DeepSeek", "bot_deepseek.py"), ("Spare", "bot_spare.py"),
        ])

    def test_legacy_green_only_pin_and_sorted_remaining(self):
        self.configure(green="bot_gemini.py")
        self.assertEqual([p.name for p in discover(self.root)], [
            "bot_gemini.py", "bot_codex.py", "bot_deepseek.py", "bot_minimax.py", "bot_spare.py",
        ])

    def test_human_mode_adds_sixth_black_tank_keeping_five_ai_seats(self):
        self.configure(green="bot_codex.py", red="bot_minimax.py", blue="bot_deepseek.py",
                       purple="bot_gemini.py", orange="bot_spare.py")
        roster = make_roster(discover(self.root), NAMES, "human", None)
        self.assertEqual([(e["name"], e["kind"], e["source"]) for e in roster], [
            ("MiniMax", "ai", "bot_minimax.py"),
            ("ChatGPT", "ai", "bot_codex.py"),
            ("DeepSeek", "ai", "bot_deepseek.py"),
            ("Gemini", "ai", "bot_gemini.py"),
            ("Spare", "ai", "bot_spare.py"),
            ("Player", "human", "keyboard"),
        ])

    def test_bots_subdirectory_with_roster_json_and_chatgpt_filename(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            bots = base / "bots"
            bots.mkdir()
            for name in ("chatgpt", "minimax", "deepseek", "gemini", "claude"):
                (bots / f"bot_{name}.py").write_text("raise RuntimeError('metadata only')", encoding="utf-8")
            (bots / "roster.json").write_text(json.dumps({
                "green": "bot_chatgpt.py",
                "red": "bot_minimax.py",
                "blue": "bot_deepseek.py",
                "purple": "bot_gemini.py",
                "orange": "bot_claude.py",
            }), encoding="utf-8")
            roster = make_roster(discover(base), NAMES, "ai", None)
            self.assertEqual([(e["name"], e["source"]) for e in roster], [
                ("MiniMax", "bot_minimax.py"),
                ("ChatGPT", "bot_chatgpt.py"),
                ("DeepSeek", "bot_deepseek.py"),
                ("Gemini", "bot_gemini.py"),
                ("Claude", "bot_claude.py"),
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
