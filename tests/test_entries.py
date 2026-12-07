from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory
import unittest

from tankarena.__main__ import parse_entry
from tankarena.runner import Entry, stage_strategy


class StrategyEntries(unittest.TestCase):
    def test_registered_file_comes_only_from_the_pinned_commit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)

            def git(*args, **kwargs):
                return check_output(["git", "-C", str(root), *args], **kwargs).strip()

            git("init", "--quiet")
            script = root / "bot_model_a.py"
            content = b"#" * (8 * 1024 * 1024 + 1) + b"\n"
            script.write_bytes(content)
            (root / "bot_decoy.py").write_text("raise AssertionError\n", encoding="utf-8")
            git("add", script.name, "bot_decoy.py")
            link = git("hash-object", "-w", "--stdin", input=b"bot_model_a.py").decode()
            git("update-index", "--add", "--cacheinfo", f"120000,{link},bot_link.py")
            git("-c", "user.email=verify@example.invalid", "-c", "user.name=TankArena tests",
                "commit", "--quiet", "-m", "Freeze strategy")
            commit = git("rev-parse", "HEAD").decode()
            script.unlink()

            entry = parse_entry(f"Model A={script}@{commit}")
            with stage_strategy(entry) as staged:
                self.assertEqual(staged.name, script.name)
                self.assertEqual(staged.read_bytes(), content)
                self.assertEqual(list(staged.parent.iterdir()), [staged])
            self.assertFalse(staged.exists())

            for name in ("bot_link.py", "bot_missing.py"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "not a regular file"):
                    with stage_strategy(Entry("Invalid", root / name, commit)):
                        self.fail("invalid submission was staged")
            tree = git("rev-parse", "HEAD^{tree}").decode()
            with self.assertRaisesRegex(ValueError, "cannot find the pinned commit"):
                with stage_strategy(Entry("Invalid", script, tree)):
                    self.fail("tree was accepted as a commit")

    def test_entry_requires_a_model_in_the_filename(self):
        for name in ("bot.py", "bot_.py", "model.py", "bot_-.py"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "bot_<model_name>"):
                Entry("Invalid", Path(name))
        self.assertEqual(Entry("甲", Path("bot_模型甲.py")).script.name, "bot_模型甲.py")
