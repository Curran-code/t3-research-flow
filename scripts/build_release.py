"""Create reproducible source packages from an explicit list of public files."""
import gzip
import hashlib
import io
from pathlib import Path
import re
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = """
.gitignore README.md GUIDE.md VERSION
bridge.js cli.py core.py install.py isolation.py live_data.py memory.py
monitor.html monitor_app.py monitor_terminal.py panel.py runs.py
examples/cpu_demo.py scripts/build_release.py
tests/bridge.test.cjs tests/monitor-search.test.cjs tests/test_flow.py
tests/test_install.py tests/test_isolation.py tests/test_live_data.py
tests/test_memory.py tests/test_monitor_app.py tests/test_monitor_terminal.py
tests/test_panel.py tests/test_release.py
""".split()
for skill in "init join memory monitor new report run sync".split():
    for name in ("SKILL.md", "agents/openai.yaml"):
        FILES.append(f"skills/research-{skill}/{name}")


def build(root, out):
    files = {}
    for name in sorted(FILES):
        path = root / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Missing or redirected source: {name}")
        files[name] = path.read_bytes()
    version = files["VERSION"].decode("ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid VERSION")
    stem = "t3-research-flow-" + version
    out.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        raise ValueError("Refusing redirected output")
    tar_path, zip_path = out / (stem + ".tar.gz"), out / (stem + ".zip")
    sums = out / "SHA256SUMS"
    for f in (tar_path, zip_path, sums):
        if f.is_symlink() or (f.exists() and f.stat().st_nlink != 1):
            raise ValueError(f"Refusing linked output: {f.name}")
    with tar_path.open("wb") as fd, gzip.GzipFile(filename="", fileobj=fd, mode="wb", mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w") as tar, zipfile.ZipFile(zip_path, "w") as archive:
        for name, data in files.items():
            mode = 0o755 if name == "cli.py" else 0o644
            entry = tarfile.TarInfo(stem + "/" + name)
            entry.mode, entry.size = mode, len(data)
            tar.addfile(entry, io.BytesIO(data))
            z = zipfile.ZipInfo(entry.name)
            z.create_system = 3
            z.external_attr = (0o100000 | mode) << 16
            archive.writestr(z, data, compress_type=zipfile.ZIP_DEFLATED)
    sums.write_text("".join(
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
        for f in (tar_path, zip_path)), encoding="ascii")
    return tar_path, zip_path, sums


if __name__ == "__main__":
    for file in build(ROOT, ROOT / "dist"):
        print(file)
