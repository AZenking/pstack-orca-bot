import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import manage


class Community(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bot = Path(tmp.name).resolve() / "Community test"
        shutil.copytree(manage.ROOT / "share", self.bot)
        (self.bot / "bot.json").write_text(json.dumps({"name": "Community test"}))
        self.skill = self.bot / "skills/pstack-orca/SKILL.md"
        self.config = self.bot / ".pstack-local/config.json"

    def test_bootstrap_pin_and_input(self):
        script = self.skill.read_text().split("```python\n")[1].split("```")[0]
        self.assertIn(manage.digest(manage.ROOT / "manage.py"), script)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-", "install", str(self.bot), "main"],
            text=True,
            input=script,
            capture_output=True,
        )
        self.assertIn("提交号", result.stderr)
        self.assertFalse(self.config.exists())

    def test_import_and_offline_commands(self):
        self.skill.write_text(self.skill.read_text().split("---\n", 2)[2])
        manage.apply("install", self.bot, "Community test")

        def run(*args):
            return subprocess.check_output(
                [sys.executable, "-I", "-B", ".pstack/manage.py", *args, "--bot-dir", "."],
                cwd=self.bot,
                text=True,
            )

        run("configure", "--capacity", "1")
        manage.apply("upgrade", self.bot)
        run("doctor")
        run("uninstall")
        self.assertEqual(json.loads(self.config.read_text())["capacity"], 1)
        self.assertFalse((self.bot / ".pstack").exists())
        self.assertTrue(self.skill.exists())

    def test_custom_skill(self):
        self.skill.write_text(self.skill.read_text() + "custom")
        with self.assertRaisesRegex(ValueError, "自定义"):
            manage.apply("install", self.bot, "sample")

    def test_local_models(self):
        manage.apply("install", self.bot, "sample")
        old = self.config.read_bytes()
        with patch.object(manage, "model_catalog", return_value=["local/test"]):
            for opts in ({"capacity": 0}, {"capacity": 1, "reviewer": "other/test"}):
                with self.assertRaises(ValueError):
                    manage.apply("configure", self.bot, options=opts)
                self.assertEqual(old, self.config.read_bytes())
            manage.apply("configure", self.bot, options={"reviewer": "local/test"})
        self.assertEqual(json.loads(self.config.read_text())["roles"]["reviewer"], "local/test")
        with patch.object(subprocess, "check_output", return_value="1" * 40 + " refs/heads/main"):
            result = json.loads(manage.apply("check-update", self.bot))
            self.assertFalse(result["current"])
            self.assertEqual(result["latest"], "1" * 40)
