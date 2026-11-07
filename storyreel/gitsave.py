"""Save to GitHub: one button that keeps the changes made in the app, for people who don't use git.

The series folder is usually a git repository (e.g. made from the storyreel-series template).
Saving commits everything git doesn't ignore and pushes it:
- on main (or master), it first makes a new branch, so main only changes through a merge;
- on any other branch, it commits and pushes to that branch.
GitHub then has the changes, and they can be merged into main there.
Videos (made in the app, or your own) and files over GitHub's size limit are left out, and named:
they stay on the computer.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

MAIN_BRANCHES = ("main", "master")
MAX_FILE = 95 * 1024 * 1024  # GitHub refuses files over 100 MB
VIDEOS = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}  # finished videos stay on the computer


class GitError(Exception):
    """What went wrong, in plain words."""


def _git(root: Path, *args: str, timeout: int = 120, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}  # never wait for a password prompt
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout,
                           env=env, stdin=subprocess.DEVNULL)
    except FileNotFoundError as e:
        raise GitError("git isn't installed on this computer") from e
    except subprocess.TimeoutExpired as e:
        raise GitError("GitHub didn't answer in time; check the internet connection and try again") from e
    if check and r.returncode != 0:
        raise GitError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else
                       f"git {args[0]} failed")
    return r


def repo_root(folder: Path, workspace: Path) -> Path | None:
    """The git repository the folder is in, if it is inside the workspace (never a repo around it)."""
    r = _git(folder, "rev-parse", "--show-toplevel", check=False)
    if r.returncode != 0:
        return None
    root = Path(r.stdout.strip()).resolve()
    workspace = workspace.resolve()
    return root if root == workspace or workspace in root.parents else None


def _changes(root: Path) -> list[str]:
    """Changed files, as plain paths: -z keeps names in Hebrew or with spaces exactly as they are
    (without it git quotes them with octal escapes, which git add then doesn't recognise)."""
    out = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    items, paths = out.split("\0"), []
    i = 0
    while i < len(items):
        entry = items[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":  # a rename or copy: the old name follows, and its removal is part of the change
            paths.append(items[i])
            i += 1
    return paths


def _stays_here(file: Path) -> bool:
    """A video, or a file too big for GitHub: never sent."""
    return file.is_file() and (file.suffix.lower() in VIDEOS or file.stat().st_size > MAX_FILE)


def _branch(root: Path) -> str:
    return _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def _ahead(root: Path, branch: str) -> int | None:
    """Commits not on GitHub yet; None when the branch isn't on GitHub at all."""
    r = _git(root, "rev-list", "--count", f"origin/{branch}..HEAD", check=False)
    return int(r.stdout.strip()) if r.returncode == 0 else None


def web_url(root: Path, branch: str) -> str | None:
    url = _git(root, "remote", "get-url", "origin", check=False).stdout.strip()
    m = re.match(r"(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return f"https://github.com/{m.group(1)}/tree/{branch}" if m else None


def status(folder: Path, workspace: Path) -> dict:
    root = repo_root(folder, workspace)
    if not root:
        return {"repo": False}
    branch = _branch(root)
    has_remote = bool(_git(root, "remote", check=False).stdout.strip())
    ahead = _ahead(root, branch)
    return {"repo": True, "root": str(root), "branch": branch,
            "changes": len([c for c in _changes(root) if not _stays_here(root / c)]),
            "unpushed": ahead if ahead is not None else (1 if branch not in MAIN_BRANCHES else 0),
            "remote": has_remote, "on_main": branch in MAIN_BRANCHES}


def _lost_entries(root: Path, changes: list[str]) -> list[str]:
    """Bible files about to lose more than one character or place against the last commit: a sign of
    a broken save, which shouldn't reach GitHub unnoticed."""
    import yaml

    lost = []
    for rel in changes:
        if Path(rel).name not in ("series.yaml", "project.yaml") or not (root / rel).is_file():
            continue
        old = _git(root, "show", f"HEAD:{rel}", check=False)
        if old.returncode != 0:
            continue
        try:
            before = yaml.safe_load(old.stdout) or {}
            now = yaml.safe_load((root / rel).read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        for group in ("characters", "locations"):
            gone = [k for k in (before.get(group) or {}) if k not in (now.get(group) or {})]
            if len(gone) > 1:
                lost.append(f"{len(gone)} {group} from {rel}: {', '.join(map(str, gone))}")
    return lost


def save(folder: Path, workspace: Path, message: str = "", force: bool = False) -> dict:
    """Commit the changes and push them: to a new branch when on main, else to the current branch.
    A save that would delete several characters or places is stopped first, unless force."""
    root = repo_root(folder, workspace)
    if not root:
        raise GitError("this folder isn't saved with git (it has no GitHub repository)")
    if not _git(root, "remote", check=False).stdout.strip():
        raise GitError("this repository isn't connected to GitHub (it has no remote)")
    if _git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0 or \
            (root / ".git" / "rebase-merge").exists() or (root / ".git" / "rebase-apply").exists():
        raise GitError("git is in the middle of a merge; finish it in the Terminal first")

    changes = _changes(root)
    lost = [] if force else _lost_entries(root, changes)
    if lost:
        raise GitError("Saving would delete " + "; and ".join(lost) + ". Nothing was sent. If that's not "
                       "meant, the earlier versions are in the folder's .storyreel/backups.")
    skipped = [c for c in changes if _stays_here(root / c)]
    branch = _branch(root)
    if not [c for c in changes if c not in skipped] and _ahead(root, branch) == 0:
        return {"saved": False, "branch": branch, "note": "nothing new to save", "skipped": skipped,
                "url": web_url(root, branch)}

    created = False
    if branch in MAIN_BRANCHES:
        branch = "storyreel/" + time.strftime("%Y-%m-%d-%H%M")
        _git(root, "switch", "-c", branch)
        created = True

    committed = None
    to_add = [c for c in changes if c not in skipped]
    if to_add:
        _git(root, "add", "-A", "--", *to_add)
        names = sorted({Path(c).parts[0] for c in to_add})
        msg = (message or "").strip() or ("Changes from the Storyreel app: " + ", ".join(names[:6])
                                         + ("…" if len(names) > 6 else ""))
        who = []
        if not _git(root, "config", "user.name", check=False).stdout.strip():
            who = ["-c", "user.name=Storyreel", "-c", "user.email=storyreel@users.noreply.github.com"]
        r = _git(root, *who, "commit", "-m", msg, check=False)
        if r.returncode != 0:
            raise GitError((r.stderr or r.stdout).strip().splitlines()[-1])
        committed = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()

    push = _git(root, "push", "-u", "origin", branch, check=False)
    if push.returncode != 0 and re.search(r"rejected|fetch first|non-fast-forward", push.stderr):
        # GitHub has newer changes on this branch (saved from another computer): take them, then push.
        pull = _git(root, "pull", "--rebase", "origin", branch, check=False)
        if pull.returncode != 0:
            _git(root, "rebase", "--abort", check=False)
            raise GitError("GitHub has other changes to the same files on this branch; your changes are kept "
                           "here (saved, not sent). Ask for help to combine them.")
        push = _git(root, "push", "-u", "origin", branch, check=False)
    if push.returncode != 0:
        text = push.stderr.strip()
        if re.search(r"could not read Username|Authentication failed|Permission denied|403", text):
            raise GitError("GitHub needs you to log in on this computer first (your changes are saved here, "
                           "not sent yet)")
        raise GitError(text.splitlines()[-1] if text else "the push to GitHub failed")
    return {"saved": True, "branch": branch, "created": created, "commit": committed, "files": len(to_add),
            "skipped": skipped, "url": web_url(root, branch)}
