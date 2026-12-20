"""Install, verify or remove Research Flow for the current Linux user."""
import argparse
from contextlib import ExitStack, closing, suppress
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile


BASE = Path(__file__).resolve().parent
RUNTIME = ("bridge.js", "cli.py", "core.py", "isolation.py", "memory.py", "panel.py",
           "runs.py", "GUIDE.md", "live_data.py", "monitor_app.py", "monitor.html",
           "monitor_terminal.py")
SKILLS = ("init", "join", "memory", "monitor", "new", "report", "run", "sync")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def prerequisites():
    output = subprocess.check_output(["git", "--version"], text=True, timeout=10)
    version = re.search(r"(\d+)\.(\d+)", output)
    require(version and tuple(map(int, version.groups())) >= (2, 28), "Git 2.28+ is required.")
    import sqlite3
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("SELECT row_number() OVER ()")
    except sqlite3.Error as exc:
        raise ValueError("SQLite with window functions is required.") from exc


def check_directory(path, home):
    require(path.is_relative_to(home) and ".." not in path.parts, f"Outside HOME: {path}")
    for directory in (path, *path.parents):
        if os.path.lexists(directory):
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid(),
                    f"Expected an owned directory without symlinks: {directory}")
        if directory == home:
            break


def read_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1,
            f"Expected an owned file without links: {path}")
    return path.read_bytes()


def publish(payloads, executables):
    # Finish all copies before replacing any existing file. Each rename is
    # local to its directory, including on systems with multiple filesystems.
    with ExitStack() as cleanup:
        staged = {}
        for path, data in payloads.items():
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                cleanup.callback(Path(tmp.name).unlink, missing_ok=True)
                tmp.write(data)
                os.fchmod(tmp.fileno(), 0o700 if path in executables else 0o600)
                staged[path] = tmp.name
        for path, temporary in staged.items():
            os.replace(temporary, path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_manifest(manifest, home, sources, command):
    if not os.path.lexists(manifest):
        return {}, False
    record = json.loads(read_file(manifest))
    if isinstance(record, list):
        # The original installer recorded absolute paths but no digests. Only
        # adopt files which match the distributed copy and the exact old link.
        require(all(isinstance(path, str) for path in record) and
                sorted(record) == sorted(str(p) for p in sources),
                "Unrecognized legacy manifest. Check HOME and CODEX_HOME.")
        return {p: digest(src.read_bytes()) for p, src in sources.items()}, True
    require(isinstance(record, dict) and record.get("format") == 2 and
            isinstance(record.get("files"), dict), "Invalid installation manifest.")
    files = record["files"]
    allowed = {str(p.relative_to(home)): p for p in (*sources, command)}
    require(files.keys() == allowed.keys() and all(
        isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in files.values()),
        "Unexpected manifest paths or hashes. Check HOME and CODEX_HOME.")
    return {allowed[key]: value for key, value in files.items()}, False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="verify the current installation")
    action.add_argument("--uninstall", action="store_true",
                        help="remove unchanged managed files and keep project data")
    args = parser.parse_args()
    require(sys.version_info >= (3, 10), "Python 3.10+ is required.")
    require(sys.platform == "linux" and os.geteuid() == os.getuid() and
            os.environ.get("SUDO_UID", str(os.getuid())) == str(os.getuid()),
            "Run as your own Linux account without sudo.")
    os.umask(0o077)
    home = Path.home()
    require(home.is_absolute() and home != Path("/") and home.is_dir() and
            home.resolve() == home, "HOME must be an absolute directory without symlinks.")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
    lib = home / ".local/lib/research-flow"
    command = home / ".local/bin/research-flow"
    executables = {command, lib / "cli.py"}
    state = home / ".local/state/research-flow"
    manifest = lib / "installed.json"
    sources = {lib / name: BASE / name for name in RUNTIME}
    for skill in SKILLS:
        for name in ("SKILL.md", "agents/openai.yaml"):
            relative = Path("skills") / f"research-{skill}" / name
            sources[codex / relative] = BASE / relative
    for folder in {p.parent for p in sources} | {command.parent, state}:
        check_directory(folder, home)

    owned, legacy = load_manifest(manifest, home, sources, command)
    if not owned and args.uninstall:
        print("No managed installation found.")
        return
    if args.check:
        require(owned, "Not installed. Run python3 install.py first.")

    present, modified = set(), []
    old_link = (legacy and command.is_symlink() and command.lstat().st_uid == os.getuid()
                and command.readlink() == lib / "cli.py")
    for path in (*sources, command):
        if not os.path.lexists(path):
            require(not args.check, f"Missing file: {path}")
            continue
        if path == command and old_link:
            present.add(path)
            continue
        require(path in owned, f"Unmanaged file already exists: {path}")
        if digest(read_file(path)) == owned[path]:
            present.add(path)
        else:
            modified.append(path)

    if args.uninstall:
        for path in modified:
            print(f"Keeping modified file: {path}")
        for path in present:
            path.unlink()
        manifest.unlink()
        # rmdir never removes additional user files or any project state.
        for folder in sorted({p.parent for p in sources} |
                             {p.parent.parent for p in sources if p.name == "openai.yaml"},
                             key=lambda p: len(p.parts), reverse=True):
            with suppress(OSError):
                folder.rmdir()
        print(f"Uninstalled. Project data retained at {state}")
        return

    require(not modified, "Move modified or unverified files aside before installing:\n" +
            "\n".join(map(str, modified)))
    prerequisites()
    if args.check:
        private_dirs = {lib, state}
        require(state.is_dir() and all(
                stat.S_IMODE(p.stat().st_mode) == (0o700 if p in executables | private_dirs else 0o600)
                for p in present | private_dirs | {manifest}),
                "Check permissions or run python3 install.py to repair the installation.")
        subprocess.run([str(command), "--help"], stdout=subprocess.DEVNULL,
                       timeout=15, check=True)
        print(f"Installation verified. Command: {command}")
        return

    payloads = {}
    for path, src in sources.items():
        require(src.is_file() and src.resolve() == src, f"Missing or linked release file: {src}")
        payloads[path] = src.read_bytes()
    # A shell launcher supports Python paths containing spaces and virtualenvs.
    launch = shlex.join([sys.executable, "-IB", str(lib / "cli.py")])
    payloads[command] = f'#!/bin/sh\nexec {launch} "$@"\n'.encode()
    files = {str(p.relative_to(home)): digest(data) for p, data in payloads.items()}
    for folder in {p.parent for p in payloads} | {state}:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (lib, state):
        folder.chmod(0o700)
    payloads[manifest] = json.dumps({"format": 2, "files": files}, indent=2).encode()
    publish(payloads, executables)
    print(f"Installed {len(SKILLS)} skills under {codex / 'skills'}")
    print(f"Command: {command}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, ImportError, subprocess.SubprocessError) as exc:
        sys.exit(f"Research Flow: {exc}")
