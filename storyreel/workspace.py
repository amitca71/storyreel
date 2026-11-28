"""Shared actions for the command line and the local app: settings, new series and episodes,
finding projects in a folder, checking the computer, and editing YAML without losing comments."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from .project import PROJECT_FILE, SHOTS_FILE, ProjectError, user_env_file

SERIES_FILE = "series.yaml"
SETTING_KEYS = ("DASHSCOPE_API_KEY", "WAN_WORKSPACE_ID", "WAN_REGION", "FAL_KEY", "KLING_API_KEY", "GEMINI_API_KEY",
                "ANTHROPIC_API_KEY")
REGIONS = {
    "ap-southeast-1": "Singapore",
    "eu-central-1": "Germany (Frankfurt)",
    "us-east-1": "US (Virginia)",
    "ap-northeast-1": "Japan (Tokyo)",
    "cn-hongkong": "Hong Kong",
    "cn-beijing": "China (Beijing)",
}


# -- settings saved once per computer --------------------------------------
def read_settings() -> dict[str, str]:
    path = user_env_file()
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip()
    return values


def save_settings(updates: dict[str, str]) -> Path:
    """Merges the non-empty values into ~/.storyreel.env; empty values keep what was there."""
    values = read_settings()
    for k, v in updates.items():
        if v and v.strip():
            values[k] = v.strip()
            os.environ[k] = v.strip()  # this running process uses them right away
    path = user_env_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Storyreel settings for this computer (written by `storyreel setup`)\n"
                    + "".join(f"{k}={v}\n" for k, v in values.items() if v), encoding="utf-8")
    path.chmod(0o600)
    return path


def masked(key: str) -> str:
    return key[:5] + "…" + key[-4:] if len(key) > 12 else ("set" if key else "")


# -- new series and episodes -------------------------------------------------
def _template(name: str) -> str:
    return (resources.files("storyreel") / "templates" / name).read_text(encoding="utf-8")


def create_series(root: Path) -> Path:
    root = Path(root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    dest = root / SERIES_FILE
    if not dest.exists():
        dest.write_text(_template("series.yaml"), encoding="utf-8")
    for folder in ("refs/characters", "refs/locations", "refs/style"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    return dest


def create_episode(root: Path, series_file: Path | None = None) -> Path:
    root = Path(root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    project = _template("project.yaml")
    shots = _template("shots.yaml")
    if series_file:
        series = Path(series_file).expanduser().resolve()
        if not series.exists():
            raise ProjectError(f"series file not found: {series}")
        try:
            ref = os.path.relpath(series, root.resolve())
        except ValueError:
            ref = str(series)
        project = _template("episode.yaml").format(title=root.name, series=ref)
        shots = "# Add shots with `storyreel split`, in the app, or by hand.\nshots: []\n"
    for name, text in ((PROJECT_FILE, project), (SHOTS_FILE, shots)):
        dest = root / name
        if not dest.exists():
            dest.write_text(text, encoding="utf-8")
    folders = ("refs/shots", "audio") if series_file else ("refs/characters", "refs/locations", "refs/style",
                                                           "refs/shots", "audio")
    for folder in folders:
        (root / folder).mkdir(parents=True, exist_ok=True)
    return root / PROJECT_FILE


def find_projects(workspace: Path, depth: int = 3) -> dict[str, list[dict]]:
    """Series files and episode folders under `workspace`."""
    workspace = Path(workspace).expanduser().resolve()
    series, episodes = [], []
    skip = {".git", ".storyreel", "renders", "refs", "audio", "node_modules", ".venv"}

    def walk(folder: Path, level: int) -> None:
        if level > depth:
            return
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        if (folder / SERIES_FILE).exists():
            series.append({"path": str(folder), "file": str(folder / SERIES_FILE),
                           "title": _title(folder / SERIES_FILE, folder.name)})
        if (folder / PROJECT_FILE).exists():
            episodes.append({"path": str(folder), "title": _title(folder / PROJECT_FILE, folder.name),
                             "series": _series_of(folder)})
        for entry in entries:
            if entry.is_dir() and entry.name not in skip and not entry.name.startswith("."):
                walk(entry, level + 1)

    walk(workspace, 0)
    return {"series": series, "episodes": episodes}


def _title(path: Path, fallback: str) -> str:
    try:
        data = load_yaml(path) or {}
    except Exception:
        return fallback
    return str(data.get("title") or fallback)


def _series_of(folder: Path) -> str | None:
    try:
        ref = (load_yaml(folder / PROJECT_FILE) or {}).get("series")
    except Exception:
        return None
    return str((folder / ref).resolve()) if ref else None


# -- YAML that keeps its comments ---------------------------------------------
def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 100
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def load_yaml(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return _yaml().load(f)


def save_yaml(path: Path, data: Any) -> None:
    tmp = Path(path).with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        _yaml().dump(data, f)
    os.replace(tmp, path)


def merge_into(target: Any, values: Any) -> Any:
    """Writes `values` into the round-trip `target`, keeping comments on keys that stay."""
    if isinstance(target, dict) and isinstance(values, dict):
        for key in [k for k in target if k not in values]:
            del target[key]
        for key, value in values.items():
            if key in target and isinstance(target[key], dict) and isinstance(value, dict):
                merge_into(target[key], value)
            else:
                target[key] = value
        return target
    return values


def update_into(target: Any, values: Any) -> Any:
    """Writes `values` into `target` without removing anything: keys not in `values` stay as they are.
    For saving one character, one place or one field (merge_into replaces whole sections)."""
    if isinstance(target, dict) and isinstance(values, dict):
        for key, value in values.items():
            if key in target and isinstance(target[key], dict) and isinstance(value, dict):
                update_into(target[key], value)
            else:
                target[key] = value
        return target
    return values


def backup(file: Path, keep: int = 50) -> Path | None:
    """A dated copy of a bible file in its folder's .storyreel/backups (kept out of git), before it's
    written; the oldest go once there are more than `keep`."""
    file = Path(file)
    if not file.exists():
        return None
    folder = file.parent / ".storyreel" / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")  # sorts in the order the saves were made
    copy = folder / f"{file.stem}-{stamp}{file.suffix}"
    shutil.copy2(file, copy)
    for old in sorted(folder.glob(f"{file.stem}-*{file.suffix}"))[:-keep]:
        old.unlink()
    return copy


# -- checking the computer -----------------------------------------------------
def doctor() -> list[dict]:
    """Checks what Storyreel needs; each item: name, ok, detail, fix."""
    checks = []

    def add(name: str, ok: bool, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "fix": "" if ok else fix})

    from . import __version__

    add("Storyreel", True, __version__)
    add("Python", sys.version_info >= (3, 10), platform.python_version(),
        "Install Python 3.10 or newer from python.org")
    for tool in ("ffmpeg", "ffprobe"):
        where = shutil.which(tool)
        add(tool, bool(where), where or "not found",
            "Run the installer again, or install ffmpeg and make sure it's on your PATH")
    settings = {**read_settings(), **{k: v for k, v in os.environ.items() if k in SETTING_KEYS and v}}
    key = settings.get("DASHSCOPE_API_KEY", "")
    add("API key", bool(key), masked(key) or "not set", "Save your Model Studio API key in the app's Settings, or run `storyreel setup`")
    add("Workspace ID", bool(settings.get("WAN_WORKSPACE_ID")), settings.get("WAN_WORKSPACE_ID") or "not set",
        "Copy the workspace ID from the Model Studio console into Settings (or `storyreel setup`)")
    region = settings.get("WAN_REGION", "")
    add("Region", region in REGIONS, REGIONS.get(region, region or "not set"),
        "Choose the region your key was created in")
    try:
        import faster_whisper  # noqa: F401
        add("Transcription", True, "faster-whisper installed")
    except ImportError:
        add("Transcription", False, "not installed",
            "Optional: install it to split a recording into shots (or use an .srt file)")
    return checks
