"""Build both formats, then deploy the archive and complete a small CPU run."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

from scripts.build_release import FILES, ROOT, build


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home(), prefix=".rf-package-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.out = self.base / "dist"
        self.tar, self.zip, self.sums = build(ROOT, self.out)
        self.folder = self.zip.stem

    def test_both_formats_are_reproducible_and_include_only_sources(self):
        files = {self.folder + "/" + name: (ROOT / name).read_bytes() for name in FILES}
        self.assertEqual(len(FILES), len(files))
        with tarfile.open(self.tar) as archive:
            self.assertTrue(all(entry.isfile() for entry in archive))
            self.assertEqual({entry.name: archive.extractfile(entry).read()
                              for entry in archive}, files)
        with zipfile.ZipFile(self.zip) as archive:
            self.assertEqual({name: archive.read(name) for name in archive.namelist()}, files)
        for line in self.sums.read_text().splitlines():
            checksum, name = line.split()
            self.assertEqual(checksum, hashlib.sha256((self.out / name).read_bytes()).hexdigest())
        again = build(ROOT, self.base / "second")
        for path in again:
            self.assertEqual(path.read_bytes(), (self.out / path.name).read_bytes())

    def test_install_from_zip_and_run_cpu_example(self):
        with zipfile.ZipFile(self.zip) as archive:
            archive.extractall(self.base)
        source = self.base / self.folder
        home = self.base / "用户's home"
        repo = home / "demo project"
        repo.mkdir(parents=True)
        env = dict(HOME=str(home), TMPDIR=str(home), PATH=os.environ["PATH"],
                   LANG="C.UTF-8", CUDA_VISIBLE_DEVICES="")

        def execute(*args, data=None):
            r = subprocess.run(args, cwd=repo, env=env, input=data, capture_output=True,
                               text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            return r.stdout

        def call(role, op, **kwargs):
            request = dict(op=op, project="demo", thread=role, link="fixture/" + role, **kwargs)
            return json.loads(execute(home / ".local/bin/research-flow", data=json.dumps(request)))

        installer = source / "install.py"
        execute(sys.executable, "-IB", installer)
        execute(sys.executable, "-IB", installer, "--check")
        shutil.copyfile(source / "examples/cpu_demo.py", repo / "cpu_demo.py")
        execute("git", "init", "-q", "-b", "main")
        execute("git", "add", "cpu_demo.py")
        execute("git", "-c", "user.name=Demo", "-c", "user.email=demo@localhost",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Demo")
        call("lead", "init", root=str(repo))
        call("monitor", "monitor", explicit=True)
        call("experiment", "join", explicit=True, title="CPU baseline")
        batch = call("experiment", "batch", title="MSE", total=1)
        job = call("experiment", "launch", gpu="cpu",
                   argv=[sys.executable, "cpu_demo.py", "--delay", "0"])
        done = call("experiment", "watch", run=job["run"], seconds=8)
        self.assertEqual(done["state"], "ok")
        row = call("monitor", "board")["experiments"][0]
        self.assertLess(row["metrics"]["mse"], 0.01)
        self.assertEqual(row["run_progress"], 100)
        msg = call("experiment", "report", batch=batch["id"], summary="CPU run",
                   detail=json.dumps(row["metrics"]))
        note = call("lead", "receive", id=msg["id"])["progressNote"]
        self.assertEqual(note["summary"], "CPU run")
        self.assertEqual(call("monitor", "board")["experiments"][0]["status"], "completed")
        execute(sys.executable, "-IB", installer, "--uninstall")
        self.assertTrue((Path(job["folder"]) / "output/metrics.json").is_file())
