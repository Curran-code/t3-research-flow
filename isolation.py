"""Private Git workspaces and pinned, training-ready snapshots. No network operations."""

import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


def _git(root, *args, data=None, index=None, optional=False):
    # Never inherit a caller's alternative repo, index, or command-line Git config.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="Research Flow", GIT_AUTHOR_EMAIL="research@localhost",
               GIT_COMMITTER_NAME="Research Flow", GIT_COMMITTER_EMAIL="research@localhost")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    p = subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null",
         "-c", "core.fsmonitor=", "-c", "submodule.recurse=false", "-c", "commit.gpgSign=false",
         *args], cwd=root, input=data, env=env, capture_output=True)
    if p.returncode:
        if optional:
            return b""
        raise RuntimeError(os.fsdecode(p.stderr).strip() or f"Git failed: {args[0]}")
    return p.stdout


def _owned(path):
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise ValueError(f"Expected an owned path without redirection: {path}")
    return path


def _repo(root):
    root = _owned(Path(root).resolve(strict=True))
    _owned(root / ".git")
    roots = _git(root, "rev-parse", "--show-toplevel",
                 "--absolute-git-dir", "--git-common-dir")
    # Git may return a relative common directory. Its base is the child process cwd.
    top, metadata, common = (root / name for name in os.fsdecode(roots).splitlines())
    if root != top.resolve():
        raise ValueError("The repository root is required.")
    for directory in {metadata, common}:
        _owned(directory)
        for entry in ("HEAD", "index", "config", "commondir", "objects", "refs", "worktrees"):
            child = directory / entry
            if os.path.lexists(child):
                _owned(child)
    return root


def _commit(root, spec):
    if not isinstance(spec, str) or not spec or spec.startswith("-") or "\0" in spec:
        raise ValueError("Specify a local branch, tag or commit.")
    return _git(root, "rev-parse", "--verify", "--end-of-options",
                spec + "^{commit}").decode().strip()


def resolve_base(root, ref):
    """Resolve a local ref without fetching or switching branches."""
    return _commit(_repo(root), ref)


def _check_branch(root, branch):
    if not isinstance(branch, str) or not branch or branch.startswith("-") or branch == "HEAD":
        raise ValueError("Invalid experiment branch.")
    _git(root, "check-ref-format", "refs/heads/" + branch)


def verify_workspace(root, work, branch):
    """Check both directions of Git's linked-worktree registration, then its branch."""
    root, work = _repo(root), _repo(work)
    _check_branch(root, branch)
    if work == root or not (work / ".git").is_file():
        raise ValueError("Expected a distinct linked Git worktree.")
    common = (root / os.fsdecode(_git(root, "rev-parse", "--git-common-dir")).rstrip("\n")).resolve()
    names = _git(work, "rev-parse", "--absolute-git-dir", "--git-common-dir")
    metadata, work_common = (work / name for name in os.fsdecode(names).splitlines())
    if work_common.resolve() != common or metadata.resolve().parent != common / "worktrees":
        raise ValueError("Unrelated Git repository or unregistered worktree.")
    backlink = _owned(metadata / "gitdir").read_bytes().rstrip(b"\n")
    if (metadata / os.fsdecode(backlink)).resolve() != work / ".git":
        raise ValueError("Worktree registration does not reference this directory.")
    full_ref = os.fsencode("refs/heads/" + branch)
    if _git(work, "symbolic-ref", "--quiet", "HEAD", optional=True).strip() != full_ref:
        raise ValueError("Worktree is on a different branch or detached HEAD.")
    records = _git(root, "worktree", "list", "--porcelain").splitlines()
    if records.count(b"branch " + full_ref) != 1:
        raise ValueError("This branch must belong to exactly one worktree.")
    return dict(path=str(work), branch=branch, head=_commit(work, "HEAD"))


def inspect_repo(root):
    root = _repo(root)
    head = _commit(root, "HEAD")
    default = _git(root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD",
                   optional=True).decode(errors="surrogateescape").strip()
    for name in (default, "refs/remotes/origin/main", "refs/remotes/origin/master",
                 "refs/heads/main", "refs/heads/master"):
        if name and _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options",
                         name + "^{commit}", optional=True):
            base = name.removeprefix("refs/remotes/").removeprefix("refs/heads/")
            break
    else:
        base = head
    dirty = bool(_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal"))
    return dict(root=str(root), head=head, dirty=dirty, default_base=base)


def _new_target(target):
    dest = Path(target).expanduser().absolute()
    parent = dest.parent.resolve()
    if dest.name in ("", "..", ".git") or ".git" in parent.parts:
        raise ValueError("Invalid workspace destination.")
    missing = []
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    _owned(parent)
    for p in reversed(missing):
        p.mkdir(mode=0o700, exist_ok=True)
        _owned(p)
    path = dest.parent.resolve() / dest.name
    path.mkdir(mode=0o700)  # exclusive, including for empty directories or dangling links
    return path


def _check_links(links):
    """Check links in a virtual tree, accounting for chained links and '..'."""
    for file, link in links.items():
        pending = list(reversed(Path(link).parts))
        parts = list(file.parent.parts)
        traversals = 0
        while pending:
            part = pending.pop()
            if part == "..":
                if not parts:
                    raise ValueError(f"Symlink leaves workspace: {file}")
                parts.pop()
            elif part in ("/", "//", ".git"):
                raise ValueError(f"Unsafe symlink: {file}")
            elif (p := Path(*parts, part)) in links:
                traversals += 1
                if traversals >= 40:
                    raise ValueError(f"Cyclic or excessive symlink chain: {file}")
                pending.extend(reversed(Path(links[p]).parts))
            else:
                parts.append(part)


def _entries(raw):
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        path = Path(os.fsdecode(name))
        if path.is_absolute() or set(path.parts) & {"..", ".git"}:
            raise ValueError(f"Unexpected Git path: {path}")
        if meta.startswith(b"160000 "):
            raise ValueError(f"Submodule requires a separately pinned checkout: {path}")
        yield meta.split(), path


def create_workspace(root, target, branch, base):
    """Create a fresh branch from a locally available revision without changing root."""
    root = _repo(root)
    _check_branch(root, branch)
    head = _commit(root, base)
    entries = _entries(_git(root, "ls-tree", "-rz", head))
    links = {p: os.fsdecode(_git(root, "cat-file", "blob", sha.decode()))
             for (mode, _, sha), p in entries if mode == b"120000"}
    _check_links(links)
    path = _new_target(target)
    try:
        _git(root, "worktree", "add", "-b", branch, "--", str(path), head)
    except Exception:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
        raise
    return dict(path=str(path), head=head, branch=branch)


def _selection(root, extras):
    files = set()
    for (_, _, stage), p in _entries(_git(root, "ls-files", "--stage", "-z")):
        if stage != b"0":
            raise ValueError(f"Resolve unmerged files first: {p}")
        files.add(p)
    if isinstance(extras, (str, bytes, Path)):
        raise ValueError("extras must be a sequence of relative paths.")
    for extra in extras:
        p = Path(extra)
        if p.is_absolute() or not p.parts or set(p.parts) & {"..", ".git"}:
            raise ValueError(f"Invalid extra path: {p}")
        names = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", str(p))
        if not names and p not in files:
            raise ValueError(f"Missing, ignored, or empty extra: {p}")
        for name in names.split(b"\0"):
            if name:
                files.add(Path(os.fsdecode(name)))
    return files


def _copy(root, path, files):
    included, links = [], {}
    for p in sorted(files):
        src, dst = root / p, path / p
        if any((root / d).is_symlink() for d in p.parents):
            raise ValueError(f"Refusing symlink parent: {p}")
        try:
            info = src.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # an unstaged deletion
        if info.st_uid != os.getuid():
            raise ValueError(f"Expected files owned by this user: {p}")
        mode = info.st_mode
        dst.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(mode):
            links[p] = os.readlink(src)
        elif stat.S_ISREG(mode):
            shutil.copyfile(src, dst)
            dst.chmod(0o700 if mode & stat.S_IXUSR else 0o600)
        else:
            raise ValueError(f"Not a regular file or safe link: {p}")
        included.append(os.fsencode(p))
    _check_links(links)
    for p, link in links.items():
        (path / p).symlink_to(link)
    return included


def snapshot(worktree, target, extras=()):
    """Freeze current tracked bytes and named, non-ignored extras in a fresh directory.

    Pin a commit via a private ref so Git GC cannot prune it. The original branch,
    checkout, and index are never switched, staged or committed.
    """
    root = _repo(worktree)
    head = _commit(root, "HEAD")
    files = _selection(root, extras)
    path = _new_target(target)
    try:
        included = _copy(root, path, files)
        with tempfile.TemporaryDirectory(dir=path.parent) as d:
            index = Path(d) / "index"
            _git(root, "read-tree", "--empty", index=index)
            if included:
                _git(root, "--work-tree=" + str(path), "update-index", "--add", "-z", "--stdin",
                     index=index, data=b"\0".join(included) + b"\0")
            tree = _git(root, "write-tree", index=index).decode().strip()
        dirty = tree != _git(root, "rev-parse", head + "^{tree}").decode().strip()
        commit = (_git(root, "commit-tree", tree, "-p", head, "-m", "Experiment code snapshot")
                  .decode().strip() if dirty else head)
        ref = "refs/research-flow/snapshots/" + commit
        _git(root, "update-ref", "--no-deref", ref, commit)
        return dict(path=str(path), head=head, dirty=dirty, commit=commit,
                    ref=ref, files=len(included))
    except Exception:
        shutil.rmtree(path)
        raise
