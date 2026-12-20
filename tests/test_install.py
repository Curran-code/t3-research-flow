"""Run the installer in a private throwaway HOME, never the caller's account."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


class InstallerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".rf-install-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "test user's home"
        self.home.mkdir(mode=0o700)
        self.lib = self.home / ".local/lib/research-flow"
        self.bin = self.home / ".local/bin/research-flow"
        self.state = self.home / ".local/state/research-flow"
        self.manifest = self.lib / "installed.json"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"],
                        TMPDIR=str(self.base), LANG="C.UTF-8")
        self.source = SOURCE

    def install(self, *args, success=True):
        result = subprocess.run([sys.executable, "-IB", str(self.source / "install.py"), *args],
                                env=self.env, cwd=self.base, capture_output=True,
                                text=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)
        return result

    def test_install_check_upgrade_uninstall(self):
        self.install("--check", success=False)
        self.assertFalse(self.lib.exists())
        self.source = self.base / "package"
        self.source.mkdir()
        for pattern in ("*.py", "bridge.js", "monitor.html", "GUIDE.md"):
            for file in SOURCE.glob(pattern):
                shutil.copyfile(file, self.source / file.name)
        shutil.copytree(SOURCE / "skills", self.source / "skills")
        self.install()
        self.install("--check")
        self.assertEqual(len(list((self.home / ".codex/skills").glob("*/SKILL.md"))), 8)
        for path in (self.bin, self.state, self.lib):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.manifest.stat().st_mode), 0o600)
        (self.lib / "core.py").chmod(0o644)
        self.install("--check", success=False)
        data = self.state / "existing.sqlite3"
        data.write_bytes(b"test fixture")
        (self.source / "GUIDE.md").write_text("new version")
        self.install()
        self.install()
        self.install("--check")
        self.assertEqual((self.lib / "GUIDE.md").read_text(), "new version")
        demo = subprocess.run([str(self.bin)], input='{"op":"demo"}', env=self.env,
                              cwd=self.base, timeout=10, capture_output=True, text=True)
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertGreater(json.loads(demo.stdout)["rows"], 0)
        self.install("--uninstall")
        self.install("--uninstall")
        self.assertFalse(self.bin.exists())
        self.assertFalse(self.lib.exists())
        self.assertFalse((self.home / ".codex/skills/research-join").exists())
        self.assertEqual(data.read_bytes(), b"test fixture")

    def test_custom_codex_home_and_user_edits(self):
        codex = self.home / "my codex"
        self.env["CODEX_HOME"] = str(codex)
        self.install()
        skill = codex / "skills/research-new/SKILL.md"
        self.assertTrue(skill.is_file())
        self.assertFalse((self.home / ".codex").exists())
        skill.write_text("local edit")
        extra = self.lib / "unrelated.txt"
        extra.write_text("user file")
        self.install("--check", success=False)
        self.install(success=False)
        self.install("--uninstall")
        self.assertEqual(skill.read_text(), "local edit")
        self.assertEqual(extra.read_text(), "user file")
        self.assertFalse(self.bin.exists())
        self.assertFalse(self.manifest.exists())

    def test_preflight_rejects_conflicts_and_links(self):
        outside = self.base / "outside"
        outside.mkdir()
        for bad_home in (outside, self.home / ".." / "outside"):
            self.env["CODEX_HOME"] = str(bad_home)
            self.install(success=False)
        self.env.pop("CODEX_HOME")
        codex = self.home / ".codex"
        codex.symlink_to(outside)
        self.install(success=False)
        self.assertFalse(self.lib.exists())
        self.assertFalse(list(outside.iterdir()))
        codex.unlink()
        self.bin.parent.mkdir(parents=True)
        self.bin.write_text("existing command")
        self.install(success=False)
        self.assertEqual(self.bin.read_text(), "existing command")
        self.assertFalse(self.lib.exists())
        self.bin.unlink()
        self.install()
        target = outside / "unrelated"
        target.write_text("do not overwrite")
        skill = codex / "skills/research-join/SKILL.md"
        skill.unlink()
        skill.symlink_to(target)
        self.install(success=False)
        self.install("--uninstall", success=False)
        self.assertTrue(self.bin.exists())
        self.assertEqual(target.read_text(), "do not overwrite")

    def test_manifest_cannot_redirect_uninstall(self):
        self.install()
        data = self.state / "project.sqlite3"
        data.write_bytes(b"keep")
        record = json.loads(self.manifest.read_text())
        record["files"][str(data.relative_to(self.home))] = "0" * 64
        self.manifest.write_text(json.dumps(record))
        self.install("--uninstall", success=False)
        self.assertTrue(self.bin.exists())
        self.assertEqual(data.read_bytes(), b"keep")

    def test_exact_legacy_list_and_symlink_are_migrated(self):
        self.install()
        entries = json.loads(self.manifest.read_text())["files"]
        self.manifest.write_text(json.dumps(
            [str(self.home / key) for key in entries if self.home / key != self.bin]))
        self.bin.unlink()
        self.bin.symlink_to(self.lib / "cli.py")
        guide = self.lib / "GUIDE.md"
        guide.write_text("unknown legacy contents")
        self.install(success=False)
        self.assertEqual(guide.read_text(), "unknown legacy contents")
        guide.unlink()
        self.install()
        self.assertFalse(self.bin.is_symlink())
        self.assertEqual(json.loads(self.manifest.read_text())["format"], 2)
        self.install("--check")
