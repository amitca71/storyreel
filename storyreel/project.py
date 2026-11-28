"""Project files: project.yaml (the show bible + settings), shots.yaml and the render state."""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROJECT_FILE = "project.yaml"
SHOTS_FILE = "shots.yaml"
STATE_DIR = ".storyreel"
OLD_STATE_DIR = ".wanstudio"  # its name before the tool was called Storyreel
STATE_FILE = f"{STATE_DIR}/state.json"

MODES = ("auto", "refs", "keyframe", "chain", "text")

DEFAULTS: dict[str, Any] = {
    "title": "Untitled",
    "fps": 30,
    "ratio": "16:9",
    "audio_file": None,
    "music_file": None,  # one music track under the whole film in the DaVinci export
    # How the prompt for Wan is laid out: "prose" reads like a director's shot description (style
    # and place, who is in the shot, the action in beats, camera); "labelled" is the older
    # "Style: / Characters: / Setting: / Action:" list. New series use prose.
    "prompt_format": "labelled",
    # Which pictures of each character go with a shot: "main" = the first one, "all" = every one.
    # A shot can choose others with `pictures:`.
    "character_pictures": "main",
    "wan": {
        "backend": "alibaba",  # "alibaba", "fal", "kling", "google", or "fake" (free local placeholder videos)
        "region": "",
        "workspace_id": "",
        "base_url": "",
        "api_key_env": "DASHSCOPE_API_KEY",
        "model": "wan3.0-video",
        "concurrency": 4,
        "poll_seconds": 15,
        "max_retries": 2,
        "prompt_extend": False,
        "generate_audio": False,
        "watermark": False,
        "negative_prompt": "",
        "duration_pad": 0.0,
        # The other video services: keys are saved in Settings (FAL_KEY, KLING_API_KEY, GEMINI_API_KEY).
        "fal": {"model": "kling/v4/reference-to-video"},  # or bytedance/seedance-2.5/reference-to-video, ...
        "kling": {"endpoint": "omni-video/kling-4.0", "base_url": "https://api-singapore.klingai.com"},
        "google": {"model": "gemini-omni-1.2-flash"},
    },
    "passes": {
        "draft": {"resolution": "480P", "takes": 1},
        "final": {"resolution": "1080P", "takes": 1, "seed_from": "draft"},
    },
    "pricing": {
        "currency": "CNY", "480P": 0.3, "720P": 0.6, "1080P": 1.2,
        # Model Studio charges more in some regions (wan3.0-video list prices, CNY per second).
        "by_region": {"ap-southeast-1": {"480P": 0.37471, "720P": 0.74942, "1080P": 1.49884}},
    },
    "budget": {"max_per_run": 0},
    "split": {"min_seconds": 4.0, "max_seconds": 10.0},
    "llm": {
        "base_url": "https://api.openai.com/v1",
        "model": "",
        "api_key_env": "OPENAI_API_KEY",
    },
    "style": {"text": "", "images": [], "rules": ""},
    "characters": {},
    "locations": {},
}


class ProjectError(Exception):
    """A problem with the project files that the user has to fix."""


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass
class Shot:
    id: str
    start: float
    end: float
    scene: Any = 1
    text: str = ""
    characters: list[str] = field(default_factory=list)
    location: str | None = None
    action: str = ""
    camera: str = ""
    mode: str = "auto"
    keyframe: str | None = None
    last_frame: str | None = None
    refs: list[str] = field(default_factory=list)
    seed: int | None = None
    notes: str = ""
    audio: bool | None = None  # let Wan generate sound for this shot (default: wan.generate_audio)
    sound: str = ""  # what that sound should be: music, singing, effects
    pictures: dict = field(default_factory=dict)  # character -> the pictures to send instead of the default
    instruction: str = ""  # what should happen, in any language; the AI turns it into `action` for Wan
    written_from: str | None = None  # the instruction the current `action` was written from
    own: str | None = None  # your own photo or video for this shot: put on the timeline as it is, not generated

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)

    @classmethod
    def from_dict(cls, data: dict) -> "Shot":
        known = set(cls.__dataclass_fields__)
        unknown = set(data) - known
        if unknown:
            raise ProjectError(f"shot {data.get('id', '?')}: unknown field(s) {sorted(unknown)}")
        for required in ("id", "start", "end"):
            if required not in data:
                raise ProjectError(f"shot {data.get('id', '?')}: missing '{required}'")
        shot = cls(**data)
        shot.id = str(shot.id)
        shot.start, shot.end = float(shot.start), float(shot.end)
        shot.characters = list(shot.characters or [])
        shot.refs = list(shot.refs or [])
        shot.text = shot.text or ""
        shot.action = shot.action or ""
        shot.camera = shot.camera or ""
        shot.sound = shot.sound or ""
        shot.instruction = shot.instruction or ""
        shot.mode = shot.mode or "auto"
        if not isinstance(shot.pictures or {}, dict):
            raise ProjectError(f"shot {shot.id}: pictures must map a character to picture names, e.g. {{mira: [profile.png]}}")
        shot.pictures = {str(k): [str(p) for p in (v if isinstance(v, list) else [v])] for k, v in (shot.pictures or {}).items() if v}
        if shot.end <= shot.start:
            raise ProjectError(f"shot {shot.id}: end must be after start")
        if shot.mode not in MODES:
            raise ProjectError(f"shot {shot.id}: mode must be one of {', '.join(MODES)}")
        return shot

    @property
    def needs_prompt(self) -> bool:
        """True when the shot has an instruction that its Wan prompt (`action`) wasn't written from."""
        return bool(self.instruction.strip()) and self.written_from != self.instruction

    def to_dict(self) -> dict:
        data = asdict(self)
        # Keep shots.yaml short: drop empty optional fields.
        return {k: v for k, v in data.items() if v not in (None, "", [], {}) or k in ("id", "start", "end")}


class State:
    """Render jobs, picks and spend, saved to .storyreel/state.json after every change.

    Saving task IDs as soon as a task is created is what lets an interrupted run
    resume polling instead of paying for the same video again.
    """

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"jobs": {}, "picks": {}}
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
            self.data.setdefault("jobs", {})
            self.data.setdefault("picks", {})

    @property
    def jobs(self) -> dict[str, dict]:
        return self.data["jobs"]

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def update_job(self, key: str, **fields: Any) -> dict:
        with self.lock:
            job = self.jobs.setdefault(key, {"key": key, "created": time.time()})
            job.update(fields)
            job["updated"] = time.time()
            self.save()
            return dict(job)

    def get_job(self, key: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(key)
            return dict(job) if job else None

    def succeeded(self, shot_id: str, pass_name: str) -> list[dict]:
        with self.lock:
            return [
                dict(j)
                for j in self.jobs.values()
                if j.get("shot") == shot_id and j.get("pass") == pass_name and j.get("status") == "SUCCEEDED"
                and j.get("file")  # a finished task whose download failed has no file yet
            ]

    def remove_job(self, key: str) -> dict | None:
        """Forgets a job (its file stays on disk) and any pick of it."""
        with self.lock:
            job = self.jobs.pop(key, None)
            for picks in self.data["picks"].values():
                for shot_id in [s for s, k in picks.items() if k == key]:
                    picks.pop(shot_id)
            self.save()
            return job

    def pick(self, shot_id: str, pass_name: str, key: str | None) -> None:
        with self.lock:
            picks = self.data["picks"].setdefault(pass_name, {})
            if key is None:
                picks.pop(shot_id, None)
            else:
                picks[shot_id] = key
            self.save()

    def render_number(self, job: dict) -> int:
        """Each shot's renders are numbered 1, 2, 3... in the order they were made (per pass), whatever
        their take; older renders made before numbering get theirs from that order."""
        if job.get("number"):
            return int(job["number"])
        made = sorted((j for j in self.jobs.values() if j.get("shot") == job.get("shot")
                       and j.get("pass") == job.get("pass") and (j.get("file") or j.get("number"))),
                      key=lambda j: (j.get("submitted") or j.get("created") or 0))
        for i, j in enumerate(made, 1):
            if j.get("key") == job.get("key"):
                return i
        return len(made) + 1

    def next_number(self, shot_id: str, pass_name: str) -> int:
        """The number for a shot's next render."""
        with self.lock:
            mine = [j for j in self.jobs.values() if j.get("shot") == shot_id and j.get("pass") == pass_name
                    and (j.get("file") or j.get("number"))]
            return 1 + max((self.render_number(j) for j in mine), default=0)

    def picked_key(self, shot_id: str, pass_name: str) -> str | None:
        with self.lock:
            return self.data["picks"].get(pass_name, {}).get(shot_id)

    def chosen(self, shot_id: str, track: str) -> dict | None:
        """The take used downstream: the explicit pick, else the newest take 1, else the newest take.

        `track` is a pass ("draft") or a pass in another format ("draft@720P@9:16")."""
        with self.lock:
            key = self.picked_key(shot_id, track)
            if key and self.jobs.get(key, {}).get("status") == "SUCCEEDED" and self.jobs[key].get("file"):
                return dict(self.jobs[key])
            pass_name = track.split("@")[0]
            done = [j for j in self.succeeded(shot_id, pass_name) if j.get("track", pass_name) == track]
            if not done:
                return None
            done.sort(key=lambda j: (j.get("take") != 1, -j.get("created", 0)))
            return done[0]


class Project:
    def __init__(self, root: Path, strict: bool = True):
        """strict=False opens an episode whose shots name a character, place or picture that the bible
        doesn't have: they are listed in `problems` instead, so the app can show it and the shot can be
        fixed. Rendering and exporting always open it strictly."""
        self.root = Path(root).resolve()
        project_path = self.root / PROJECT_FILE
        if not project_path.exists():
            raise ProjectError(f"no {PROJECT_FILE} in {self.root} (run `storyreel init` first)")
        old_state = self.root / OLD_STATE_DIR
        if old_state.is_dir() and not (self.root / STATE_DIR).exists():
            old_state.rename(self.root / STATE_DIR)  # keeps the takes, picks and spending made before the rename
        load_dotenv(self.root / ".env")
        raw = yaml.safe_load(project_path.read_text(encoding="utf-8")) or {}
        base = DEFAULTS
        self.series_path: Path | None = None
        if raw.get("series"):
            # A shared series bible (style, characters, locations, settings) that every
            # episode builds on; the episode's own project.yaml overrides or adds to it.
            series_path = self.path(raw["series"])
            if not series_path.exists():
                raise ProjectError(f"series file not found: {raw['series']}")
            load_dotenv(series_path.parent / ".env")
            series = yaml.safe_load(series_path.read_text(encoding="utf-8")) or {}
            _absolute_images(series, series_path.parent)
            base = deep_merge(DEFAULTS, series)
            self.series_path = series_path
        load_dotenv(user_env_file())
        self.config = deep_merge(base, raw)
        wan = self.config["wan"]
        if not wan.get("workspace_id"):
            wan["workspace_id"] = os.environ.get("WAN_WORKSPACE_ID", "")
        if os.environ.get("WAN_REGION") and not wan.get("region"):
            wan["region"] = os.environ["WAN_REGION"]
        wan["region"] = wan.get("region") or "ap-southeast-1"
        self.problems: list[str] = []
        self._choose_style()
        self.shots = self._load_shots()
        self.state = State(self.root / STATE_FILE)
        self._validate()
        if strict and self.problems:
            raise ProjectError(self.problems[0])

    def _choose_style(self) -> None:
        """`styles` holds other looks next to the default `style`; `use_style: <key>` (in an episode's
        project.yaml, or in series.yaml for the whole series) makes one of them the style of the shots.
        Its rules fall back to the default's; its style frames don't (they show another look)."""
        self.style_name: str | None = None
        key = self.config.get("use_style")
        if not key:
            return
        styles = self.config.get("styles") or {}
        chosen = styles.get(key)
        if not isinstance(chosen, dict):
            where = self.rel(self.series_path) if self.series_path else PROJECT_FILE
            self.problems.append(f"the style '{key}' this episode uses isn't under `styles` in {where}; "
                                 "the default style is used until it's chosen again")
            return
        default = self.config.get("style") or {}
        self.config["style"] = {"text": chosen.get("text") or "", "images": list(chosen.get("images") or []),
                                "rules": chosen["rules"] if chosen.get("rules") else default.get("rules", "")}
        self.style_name = str(key)

    # -- paths -------------------------------------------------------------
    def path(self, rel: str | os.PathLike) -> Path:
        p = Path(rel).expanduser()
        return p if p.is_absolute() else self.root / p

    def rel(self, path: Path) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.root))
        except ValueError:
            return str(path)

    # -- shots -------------------------------------------------------------
    def _load_shots(self) -> list[Shot]:
        shots_path = self.root / SHOTS_FILE
        if not shots_path.exists():
            return []
        raw = yaml.safe_load(shots_path.read_text(encoding="utf-8")) or {}
        shots = [Shot.from_dict(s) for s in raw.get("shots", [])]
        ids = [s.id for s in shots]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ProjectError(f"duplicate shot id(s): {sorted(dupes)}")
        return shots

    def save_shots(self) -> None:
        data = {"shots": [s.to_dict() for s in self.shots]}
        (self.root / SHOTS_FILE).write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100), encoding="utf-8"
        )

    def shot(self, shot_id: str) -> Shot:
        for s in self.shots:
            if s.id == shot_id:
                return s
        raise ProjectError(f"no shot with id {shot_id}")

    def previous_in_scene(self, shot: Shot) -> Shot | None:
        idx = self.shots.index(shot)
        if idx == 0:
            return None
        prev = self.shots[idx - 1]
        return prev if prev.scene == shot.scene else None

    def select(self, ids: list[str] | None) -> list[Shot]:
        if not ids:
            return list(self.shots)
        wanted = set(ids)
        missing = wanted - {s.id for s in self.shots}
        if missing:
            raise ProjectError(f"unknown shot id(s): {sorted(missing)}")
        return [s for s in self.shots if s.id in wanted]

    # -- config helpers ----------------------------------------------------
    def pass_config(self, pass_name: str) -> dict:
        passes = self.config["passes"]
        if pass_name not in passes:
            raise ProjectError(f"unknown pass '{pass_name}' (defined: {', '.join(passes)})")
        return passes[pass_name]

    def price_per_second(self, resolution: str, backend: str | None = None) -> float:
        pricing = self.config["pricing"]
        backend = backend or self.config["wan"].get("backend", "alibaba")
        if backend not in ("alibaba", "fake"):  # another service: its own prices, in its own currency
            from .wan import default_price

            own = (pricing.get("by_backend") or {}).get(backend) or {}
            price = own.get(resolution, default_price(self.config["wan"], backend, resolution))
            if price is None:
                raise ProjectError(f"no price for {backend} at {resolution}: set pricing.by_backend.{backend}."
                                   f"{resolution} in {PROJECT_FILE} or the series file")
            return float(price)
        regional = (pricing.get("by_region") or {}).get(self.config["wan"].get("region") or "", {})
        price = regional.get(resolution, pricing.get(resolution))
        if price is None:
            raise ProjectError(f"no price for resolution {resolution} under `pricing` in {PROJECT_FILE}")
        return float(price)

    def currency(self, backend: str | None = None) -> str:
        backend = backend or self.config["wan"].get("backend", "alibaba")
        if backend not in ("alibaba", "fake"):
            return ((self.config["pricing"].get("by_backend") or {}).get(backend) or {}).get("currency", "USD")
        return self.config["pricing"].get("currency", "")

    def _validate(self) -> None:
        chars, locs = self.config["characters"], self.config["locations"]
        where = f"{PROJECT_FILE} or {self.rel(self.series_path)}" if self.series_path else PROJECT_FILE
        hint = (" (is your series file older than this episode? update it, e.g. `git pull` in the series folder)"
                if self.series_path else "")
        problem = self.problems.append
        for s in self.shots:
            for c in s.characters:
                if c not in chars:
                    problem(f"shot {s.id}: character '{c}' is not defined in {where}{hint}")
            if s.location and s.location not in locs:
                problem(f"shot {s.id}: location '{s.location}' is not defined in {where}{hint}")
            for c, names in s.pictures.items():
                if c not in chars:
                    problem(f"shot {s.id}: pictures are chosen for '{c}', who is not defined in {where}")
                    continue
                images = [str(p) for p in chars[c].get("images") or []]
                for name in names:
                    if not any(p == name or Path(p).name == name for p in images):
                        problem(f"shot {s.id}: {c} has no picture called {name}")
        if self.config.get("character_pictures") not in ("main", "all"):
            raise ProjectError("character_pictures must be main (each character's first picture) or all")


def _absolute_images(config: dict, folder: Path) -> None:
    """Image paths in a series file are relative to that file, not to the episode."""

    def fix(paths):
        out = []
        for p in paths or []:
            q = Path(p).expanduser()
            out.append(p if str(p).startswith(("http://", "https://", "data:")) or q.is_absolute() else str(folder / q))
        return out

    for style in [config.get("style") or {}] + list((config.get("styles") or {}).values()):
        if isinstance(style, dict) and "images" in style:
            style["images"] = fix(style["images"])
    for group in ("characters", "locations"):
        for item in (config.get(group) or {}).values():
            if isinstance(item, dict):
                for key in ("images", "style_images"):
                    if key in item:
                        item[key] = fix(item[key])


def user_env_file() -> Path:
    """Settings saved once for this computer by `storyreel setup` (API key, workspace, region).

    Settings saved before the tool was called Storyreel (~/.wanstudio.env) are copied over once."""
    path = Path.home() / ".storyreel.env"
    old = Path.home() / ".wanstudio.env"
    if not path.exists() and old.is_file():
        path.write_text(old.read_text(encoding="utf-8").replace("WANSTUDIO_", "STORYREEL_"), encoding="utf-8")
        path.chmod(0o600)
    return path


ENV_SOURCES: dict[str, str] = {}  # setting name -> the .env file it was read from


def env_source(key: str) -> str:
    """Where a setting in os.environ came from, for error messages."""
    if key in ENV_SOURCES:
        return ENV_SOURCES[key]
    return "your terminal (an `export` line, e.g. in ~/.zshrc)" if os.environ.get(key) else "nowhere"


def load_dotenv(path: Path) -> None:
    """Minimal .env support so API keys don't have to be exported in every terminal.

    The first non-empty value wins, so a project's .env can override the computer-wide
    settings, and an empty `KEY=` line never hides them."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if value and not os.environ.get(key):
            os.environ[key] = value
            ENV_SOURCES[key] = str(path)
