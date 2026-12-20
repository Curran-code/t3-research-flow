"""Use only local throwaway repos. Does not need a real project or a GPU."""

import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolation import create_workspace, inspect_repo, resolve_base, snapshot, verify_workspace


class IsolationTests(unittest.TestCase):
    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@localhost",
             "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
            cwd=cwd or self.root, env={k: v for k, v in os.environ.items()
                                      if not k.startswith("GIT_")})

    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".rf-git-test-")
        self.addCleanup(d.cleanup)
        self.base = Path(d.name)
        self.root = self.base / "test repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.root / "train.py").write_text("print(1)")
        (self.root / "old").write_text("old")
        (self.root / ".gitignore").write_text("ignore_me\n")
        self.git("add", ".")
        self.git("commit", "-qm", "init")
        self.head = self.git("rev-parse", "HEAD").decode().strip()
        hooks = self.root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for h in ("post-checkout", "reference-transaction", "post-index-change"):
            file = hooks / h
            file.write_text(f"#!/bin/sh\ntouch '{self.base / 'hook-ran'}'\n")
            file.chmod(0o700)

    def test_dirty_and_index_snapshot_then_inherit(self):
        root = self.root
        self.assertFalse(inspect_repo(root)["dirty"])
        (root / "train.py").write_text("staged")
        (root / "extra-staged").write_text("part of snapshot")
        self.git("add", "train.py", "extra-staged")
        (root / "train.py").write_text("unstaged")
        (root / "old").unlink()
        (root / "unrelated").write_text("should not be in snapshot")
        extra = root / "extra"
        extra.mkdir()
        (extra / "new name.txt").write_text("x")
        (extra / "ignore_me").write_text("omitted")
        (extra / "link").symlink_to("../train.py")
        (root / "train.py").chmod(0o700)
        saved_index = (root / ".git" / "index").read_bytes()
        self.assertTrue(inspect_repo(root)["dirty"])
        snap = self.base / "run-1"
        result = snapshot(root, snap, ["extra"])
        self.assertTrue(result["dirty"])
        self.assertEqual(result["head"], self.head)
        self.assertNotEqual(result["commit"], self.head)
        self.assertEqual(self.git("rev-parse", result["ref"]).decode().strip(), result["commit"])
        (root / "train.py").write_text("later change")
        child = self.base / "exps" / "exp-02"
        branch = create_workspace(root, child, "exp/02", result["commit"])
        self.assertEqual(branch["head"], result["commit"])
        for path in (snap, child):
            self.assertFalse((path / "old").exists())
            self.assertFalse((path / "unrelated").exists())
            self.assertTrue((path / "train.py").stat().st_mode & 0o100)
            self.assertEqual((path / "extra" / "link").read_text(), "unstaged")
            self.assertEqual((path / "extra-staged").read_text(), "part of snapshot")
            self.assertEqual((path / "extra" / "new name.txt").read_text(), "x")
            self.assertFalse((path / "extra" / "ignore_me").exists())
        self.assertEqual((root / ".git" / "index").read_bytes(), saved_index)
        self.assertEqual(self.git("show", ":train.py"), b"staged")
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.head)
        self.assertFalse((self.base / "hook-ran").exists())

    def test_concurrent_worktrees_and_snapshots(self):
        def make(i):
            path = self.base / "workspaces" / str(i)
            create_workspace(self.root, path, f"experiment/e{i}", self.head)
            (path / "train.py").write_text(str(i))
            result = snapshot(path, self.base / "run" / str(i))
            return self.git("show", result["commit"] + ":train.py")

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(make, range(3))), [b"0", b"1", b"2"])
        self.assertEqual((self.root / "train.py").read_text(), "print(1)")
        self.assertFalse(inspect_repo(self.root)["dirty"])
        self.assertFalse((self.base / "hook-ran").exists())

    def test_clean_snapshot_and_default_base(self):
        self.assertEqual(inspect_repo(self.root)["default_base"], "main")
        self.git("update-ref", "refs/remotes/origin/trunk", self.head)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        info = inspect_repo(self.root)
        self.assertEqual(info["default_base"], "origin/trunk")
        info = snapshot(self.root, self.base / "clean")
        self.assertFalse(info["dirty"])
        self.assertEqual(info["commit"], self.head)

    def test_adopt_existing_worktree(self):
        root, path = self.root, self.base / "experimental worktree"
        self.git("worktree", "add", "-q", "-b", "experiment/t3", str(path))
        self.assertEqual(resolve_base(root, "experiment/t3"), self.head)
        linked = verify_workspace(root, path, "experiment/t3")
        self.assertEqual(linked, dict(head=self.head, path=str(path), branch="experiment/t3"))
        with self.assertRaises(ValueError):
            verify_workspace(root, path, "main")
        with self.assertRaises(ValueError):
            verify_workspace(root, root, "main")
        with self.assertRaises(ValueError):
            verify_workspace(path, root, "main")
        other = self.base / "unrelated"
        self.git("init", "-q", "-b", "main", str(other))
        with self.assertRaises(ValueError):
            verify_workspace(other, path, "experiment/t3")
        impostor = self.base / "impostor"
        impostor.mkdir()
        (impostor / ".git").write_bytes((path / ".git").read_bytes())
        with self.assertRaises(ValueError):
            verify_workspace(root, impostor, "experiment/t3")
        self.git("worktree", "add", "-q", "--force", str(self.base / "dup"), "experiment/t3")
        with self.assertRaises(ValueError):
            verify_workspace(root, path, "experiment/t3")

    def test_no_escape_collisions_or_inherited_repo(self):
        with patch.dict(os.environ, GIT_DIR="/does-not-exist", GIT_INDEX_FILE="/bad-index"):
            self.assertEqual(inspect_repo(self.root)["head"], self.head)
        with patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(ValueError):
            inspect_repo(self.root)
        dest = self.base / "existing"
        dest.mkdir()
        with self.assertRaises(FileExistsError):
            create_workspace(self.root, dest, "exp/no", self.head)
        with self.assertRaises(FileExistsError):
            snapshot(self.root, dest)
        with self.assertRaises(ValueError):
            create_workspace(self.root, self.base / "new", "exp/no", "--help")
        with self.assertRaises(ValueError):
            create_workspace(self.root, self.base / "new", "--help", self.head)
        (self.root / "ignore_me").write_text("ignore")
        for name in ("../b", "/etc/passwd", ".git", "ignore_me", "."):
            with self.assertRaises(ValueError):
                snapshot(self.root, self.base / "new", [name])
        self.assertFalse((self.base / "new").exists())

    def test_link_escapes_rejected_before_checkout(self):
        (self.root / "train.py").unlink()
        (self.root / "train.py").symlink_to("x/../outside")
        (self.root / "x").symlink_to(".")
        self.git("add", "train.py", "x")
        with self.assertRaises(ValueError):
            snapshot(self.root, self.base / "unsafe")
        self.git("commit", "-qm", "unsafe link")
        with self.assertRaises(ValueError):
            create_workspace(self.root, self.base / "unsafe", "exp/link", "main")
        self.assertFalse((self.base / "unsafe").exists())


if __name__ == "__main__":
    unittest.main()
