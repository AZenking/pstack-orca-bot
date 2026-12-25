import json
from pathlib import Path
import shlex
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import manage


class Install(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bot = Path(temp.name) / "验证 Bot"
        self.bot.mkdir()
        self.soul = self.bot / "SOUL.md"
        self.soul.write_text("original")
        self.local = self.bot / ".pstack-local"
        self.kit = self.bot / ".pstack"

    def install(self):
        manage.apply("install", self.bot, "sample agent", True)

    def test_export(self):
        out = self.bot / "template"
        subprocess.run(
            [sys.executable, "-B", str(ROOT / "manage.py"), "export", "--out", str(out)],
            check=True,
            capture_output=True,
        )
        self.assertEqual(set(manage.hashes(out)), {"SOUL.md", "skills/pstack-orca/SKILL.md"})
        manage.apply("install", out, "Imported")
        manage.apply("uninstall", out)
        self.assertEqual(manage.hashes(out / "skills"), manage.hashes(ROOT / "share/skills"))

    def test_upgrade_restore_reinstall(self):
        with self.assertRaises(ValueError):
            manage.apply("install", self.bot, "sample agent")
        self.assertFalse(self.local.exists())
        self.install()
        self.assertEqual(len(list((self.kit / "skills").glob("*/SKILL.md"))), 60)
        self.assertEqual(len(list((self.kit / "skills/poteto-mode/playbooks").glob("*.md"))), 22)
        self.assertIn(
            "disable-model-invocation: true", (self.kit / "skills/setup-pstack/SKILL.md").read_text()
        )
        self.assertIn(
            "allow_implicit_invocation: false",
            (self.kit / "skills/setup-pstack/agents/openai.yaml").read_text(),
        )
        cfg = self.local / "config.json"
        settings = json.loads(cfg.read_text())
        settings["capacity"] = 1
        cfg.write_text(json.dumps(settings))
        manage.apply("upgrade", self.bot)
        self.assertEqual(json.loads(cfg.read_text()), settings)
        args = shlex.split(manage.apply("watchdog-command", self.bot))
        self.assertIn("--disabled", args)
        self.assertEqual(args[args.index("--bot") + 1], "sample agent")
        run = subprocess.run(shlex.split(args[args.index("--precheck") + 1]), capture_output=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (1, b"[]"))
        manage.apply("doctor", self.bot)
        manage.apply("uninstall", self.bot)
        self.assertEqual(self.soul.read_text(), "original")
        self.assertFalse(self.kit.exists())
        self.install()
        self.assertEqual(json.loads(cfg.read_text()), settings)

    def test_drift_and_links(self):
        self.install()
        extra = self.kit / "notes.txt"
        extra.write_text("custom")
        with self.assertRaises(ValueError):
            manage.apply("upgrade", self.bot)
        self.assertEqual(extra.read_text(), "custom")
        extra.unlink()
        extra.symlink_to(self.soul)
        with self.assertRaises(ValueError):
            manage.apply("uninstall", self.bot)

    def test_active_item(self):
        self.install()
        with closing(sqlite3.connect(self.local / "journal.sqlite3")) as db, db:
            db.execute("CREATE TABLE history(item,version,body)")
            db.execute("INSERT INTO history VALUES (1,1,?)", (json.dumps(dict(mode="active")),))
        with self.assertRaisesRegex(ValueError, "在途"):
            manage.apply("upgrade", self.bot)
        self.assertTrue(self.kit.exists())
