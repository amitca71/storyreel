"""What the local app can do, as plain functions over a workspace folder.

Every path the browser sends is checked to be inside the workspace. The server in
server.py only turns HTTP requests into these calls; the tests call them directly.
"""

from __future__ import annotations

import io
import re
import threading
import time
import traceback
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from .. import __version__
from ..project import PROJECT_FILE, SHOTS_FILE, Project, ProjectError, Shot
from ..director import CAMERA
from ..workspace import (REGIONS, SERIES_FILE, backup, create_episode, create_series, doctor, find_projects,
                         load_yaml, masked, merge_into, read_settings, save_settings, save_yaml, update_into)

SCRIPT_FILE = "script.txt"  # the text read in the episode's recording
VIDEO_KEYS = {"FAL_KEY": "fal.ai", "KLING_API_KEY": "Kling AI", "GEMINI_API_KEY": "Google Gemini"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
AUDIO_TYPES = {".wav", ".m4a", ".mp3", ".aac", ".flac", ".srt", ".vtt"}


class AppError(Exception):
    """A problem to show the person using the app, in plain words."""


def _backends() -> dict[str, str]:
    from ..wan import BACKENDS

    return dict(BACKENDS)


def _picture_error(e: Exception, text: str) -> str:
    """A failed picture, in plain words; a content-filter refusal says what to reword."""
    from .. import ai
    from ..render import is_content_refusal

    return ai.refusal_message(str(e), text) if is_content_refusal(str(e)) else str(e)


def _slug(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]+", " ", (name or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        raise AppError("give it a name")
    return name


def _key(name: str) -> str:
    key = re.sub(r"[^a-z0-9_]+", "_", (name or "").strip().lower()).strip("_")
    if not key:
        raise AppError("use letters or digits in the name (in English) for the character's key")
    return key


class Job:
    def __init__(self, kind: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.status = "running"
        self.lines: list[str] = []
        self.result: Any = None
        self.started = time.time()
        self.stop = None  # set for jobs that can be stopped (renders)

    def log(self, msg: str) -> None:
        self.lines.extend(str(msg).splitlines() or [""])

    def as_dict(self, since: int = 0) -> dict:
        return {"id": self.id, "kind": self.kind, "status": self.status, "lines": self.lines[since:],
                "next": len(self.lines), "result": self.result}


class App:
    def __init__(self, workspace: Path, hosted: bool = False):
        self.hosted = hosted  # on a server (e.g. a Hugging Face Space): files come and go as .zip downloads
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self._busy: dict[str, str] = {}  # project folder -> running job id
        self._lock = threading.Lock()

    # -- paths ---------------------------------------------------------------
    def resolve(self, path: str | None) -> Path:
        if not path:
            raise AppError("no folder given")
        p = Path(path).expanduser()
        p = (p if p.is_absolute() else self.workspace / p).resolve()
        if p != self.workspace and self.workspace not in p.parents:
            raise AppError("that folder is outside the workspace")
        return p

    def project(self, path: str, strict: bool = True) -> Project:
        """An episode. strict=False (for showing and editing it) lists a shot that names a missing
        character or place in `problems` instead of refusing to open the episode."""
        folder = self.resolve(path)
        if not (folder / PROJECT_FILE).exists():
            raise AppError("that folder is not an episode")
        try:
            return Project(folder, strict=strict)
        except ProjectError as e:
            raise AppError(str(e)) from e

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.workspace))

    # -- home ----------------------------------------------------------------
    def overview(self) -> dict:
        found = find_projects(self.workspace)
        for s in found["series"]:
            s["episodes"] = [e for e in found["episodes"] if e["series"] == s["file"]]
        lone = [e for e in found["episodes"] if not any(e["series"] == s["file"] for s in found["series"])]
        return {"workspace": str(self.workspace), "series": found["series"], "episodes": lone,
                "settings": self.settings(), "doctor": doctor(), "regions": REGIONS, "version": __version__,
                "hosted": self.hosted}

    def settings(self) -> dict:
        from .. import ai

        s = read_settings()
        llm = ai.llm_settings()
        return {"key": masked(s.get("DASHSCOPE_API_KEY", "")), "workspace_id": s.get("WAN_WORKSPACE_ID", ""),
                "region": s.get("WAN_REGION", ""), "llm_provider": llm["provider"], "llm_model": llm["model"],
                "openai_key": masked(s.get("OPENAI_API_KEY", "")), "llm_providers": ai.LLM_PROVIDERS,
                "llm_keys": {p: masked(s.get(env, "")) for p, env in ai.LLM_KEYS.items()},
                "llm_models": ai.LLM_MODELS, "picture_price": ai.IMAGE_PRICE_USD,
                "video_keys": {k: masked(s.get(k, "")) for k in VIDEO_KEYS}}

    def save_settings(self, data: dict) -> dict:
        from .. import ai

        region = data.get("region") or ""
        if region and region not in REGIONS:
            raise AppError(f"unknown region {region}")
        provider = data.get("llm_provider") or ""
        if provider and provider not in ai.LLM_PROVIDERS:
            raise AppError(f"unknown writing AI {provider}")
        save_settings({"DASHSCOPE_API_KEY": data.get("key", ""), "WAN_WORKSPACE_ID": data.get("workspace_id", ""),
                       "WAN_REGION": region, "STORYREEL_LLM_PROVIDER": provider,
                       "STORYREEL_LLM_MODEL": data.get("llm_model", ""), "OPENAI_API_KEY": data.get("openai_key", ""),
                       **({ai.LLM_KEYS[provider]: data["llm_key"]} if provider in ai.LLM_KEYS and data.get("llm_key") else {}),
                       **{k: (data.get("video_keys") or {}).get(k, "") for k in VIDEO_KEYS}})
        return self.settings()

    def test_llm(self) -> dict:
        from .. import ai

        try:
            reply = ai.chat("You answer with one word.", "Say OK.", timeout=60)
        except ProjectError as e:
            raise AppError(str(e)) from e
        return {"ok": True, "reply": reply.strip()[:80], "model": ai.llm_settings()["model"]}

    def new_series(self, name: str) -> dict:
        root = self.workspace / _slug(name)
        if (root / SERIES_FILE).exists():
            raise AppError(f"a series called {root.name} already exists")
        create_series(root)
        data = load_yaml(root / SERIES_FILE)
        data["title"] = name.strip()
        save_yaml(root / SERIES_FILE, data)
        return {"path": str(root)}

    def new_episode(self, name: str, series: str | None) -> dict:
        series_file = None
        if series:
            series_dir = self.resolve(series)
            series_file = series_dir / SERIES_FILE
            if not series_file.exists():
                raise AppError("that series has no series.yaml")
            root = series_dir / _slug(name)
        else:
            root = self.workspace / _slug(name)
        if (root / PROJECT_FILE).exists():
            raise AppError(f"an episode called {root.name} already exists there")
        create_episode(root, series_file)
        data = load_yaml(root / PROJECT_FILE)
        data["title"] = name.strip()
        save_yaml(root / PROJECT_FILE, data)
        return {"path": str(root)}

    # -- the bible: style, characters, locations -------------------------------
    def _bible_file(self, path: str) -> Path:
        folder = self.resolve(path)
        for name in (SERIES_FILE, PROJECT_FILE):
            if (folder / name).exists():
                return folder / name
        raise AppError("no series.yaml or project.yaml in that folder")

    def bible(self, path: str) -> dict:
        file = self._bible_file(path)
        data = load_yaml(file) or {}
        plain = _plain(data)
        return {"file": str(file), "folder": str(file.parent), "kind": "series" if file.name == SERIES_FILE else "episode",
                "title": plain.get("title") or file.parent.name,
                "style": plain.get("style") or {"text": "", "rules": "", "images": []},
                "styles": plain.get("styles") or {}, "use_style": plain.get("use_style") or "",
                "characters": plain.get("characters") or {}, "locations": plain.get("locations") or {}}

    @staticmethod
    def _style_references(folder: Path, bible: dict, group: str, key: str, count: int = 3) -> list[Path]:
        """Pictures that show the series' style, for a new picture of `key`: the main pictures of other
        characters (cut-outs first: no backgrounds to copy), or for a place, other places' pictures and
        the style frames."""
        found: list[Path] = []
        if group == "characters":
            mains = [(v.get("images") or [None])[0] for k, v in bible["characters"].items() if k != key]
        else:
            mains = [(v.get("images") or [None])[0] for k, v in bible["locations"].items() if k != key]
            mains += list(bible["style"].get("images") or [])
        mains = [m for m in mains if m]
        mains.sort(key=lambda m: "cutout" not in str(m))  # cut-outs first, otherwise in the bible's order
        for m in mains:
            p = (folder / str(m)).resolve()
            if p.is_file() and p.suffix.lower() in IMAGE_TYPES:
                found.append(p)
            if len(found) == count:
                break
        return found

    def save_bible(self, path: str, body: dict, partial: bool = False) -> dict:
        """Saves the bible's sections from `body`. The page sends whole sections (what it doesn't send is
        removed); partial=True changes only the entries and fields given (the assistant, one character
        at a time) and never removes anything. The file is read from disk right before writing, a dated
        copy is kept first, and a save that would remove more than one character or place at once is
        refused."""
        file = self._bible_file(path)
        data = load_yaml(file) or {}
        before = {g: list((data.get(g) or {}).keys()) for g in ("characters", "locations")}
        for section in ("style", "styles", "characters", "locations"):
            if section not in body:
                continue
            value = body[section] or {}
            if section == "styles":
                value = {_key(k): v for k, v in value.items()}
                for item in value.values():
                    if "images" in item:
                        item["images"] = [str(i) for i in (item["images"] or []) if str(i).strip()]
                if not value and section not in data:
                    continue  # no other styles: the file stays as it was
            if section in ("characters", "locations"):
                value = {_key(k): v for k, v in value.items()}
                for item in value.values():
                    for field in ("images", "style_images"):
                        if field in item:
                            item[field] = [str(i) for i in (item[field] or []) if str(i).strip()]
            if section in data and isinstance(data[section], dict):
                (update_into if partial else merge_into)(data[section], value)
            else:
                data[section] = value
        if body.get("title"):
            data["title"] = str(body["title"]).strip()
        if data.get("use_style") and data["use_style"] not in (data.get("styles") or {}):
            del data["use_style"]  # its style was deleted: the default is the series' style again
        for group, keys in before.items():
            gone = [k for k in keys if k not in (data.get(group) or {})]
            if len(gone) > 1:
                raise AppError(f"this save would remove {len(gone)} {group} at once ({', '.join(gone)}), so "
                               "nothing was saved. Delete them one at a time if that's what you want.")
        backup(file)
        save_yaml(file, data)
        return self.bible(path)

    def choose_style(self, path: str, key: str) -> dict:
        """An episode's look: one of its series' styles, or "" for the series' default. Takes and picks
        made in each style are kept, so switching back brings them back."""
        p = self.project(path, strict=False)
        file = p.root / PROJECT_FILE
        data = load_yaml(file) or {}
        if key:
            key = _key(key)
            if key not in (p.config.get("styles") or {}):
                raise AppError(f"no style called {key} in the series")
            data["use_style"] = key
        else:
            data.pop("use_style", None)
        save_yaml(file, data)
        return self.episode(path)

    def choose_backend(self, path: str, backend: str) -> dict:
        """An episode's video service (wan.backend in its project.yaml); "" goes back to the series'.
        Each service's videos are kept apart, so switching back brings its takes and picks back."""
        from ..wan import BACKENDS

        p = self.project(path, strict=False)
        file = p.root / PROJECT_FILE
        data = load_yaml(file) or {}
        if backend and backend not in BACKENDS:
            raise AppError(f"unknown video service {backend}")
        wan = data.get("wan") or {}
        if backend:
            wan["backend"] = backend
        else:
            wan.pop("backend", None)
        if wan:
            data["wan"] = wan
        else:
            data.pop("wan", None)
        save_yaml(file, data)
        return self.episode(path)

    def extract(self, path: str, story: str) -> dict:
        """Suggested characters and places from a story; saved only when the person adds them."""
        from .. import ai

        file = self._bible_file(path)
        b = self.bible(path)
        (file.parent / "story.txt").write_text(story or "", encoding="utf-8")  # kept for the next time
        try:
            return ai.extract_bible(story, b["characters"], b["locations"])
        except ProjectError as e:
            raise AppError(str(e)) from e

    def story(self, path: str) -> dict:
        file = self._bible_file(path).parent / "story.txt"
        return {"story": file.read_text(encoding="utf-8") if file.exists() else ""}

    def _picture_style(self, b: dict, folder: Path, style: str | None) -> tuple[str, list[Path] | None]:
        """The style a picture is drawn in: `style` (a key of the series' other styles, or "" for the
        default), else the one the series uses. For another style, its own frames show the look (the
        other pictures in the series are in the default style); None = use the series' pictures."""
        key = b.get("use_style") or "" if style is None else style
        if not key:
            return (b["style"].get("text") or "").strip(), None
        chosen = (b.get("styles") or {}).get(key)
        if not chosen:
            raise AppError(f"no style called {key}")
        frames = [folder / str(i) for i in chosen.get("images") or []]
        return (chosen.get("text") or "").strip(), [f for f in frames if f.is_file()][:3]

    def suggest_picture(self, path: str, kind: str, key: str, style: str | None = None,
                        match_others: bool = True) -> dict:
        """Starts drawing a reference picture for a character or place, in the series' style (or `style`:
        another of its styles); it's added to its photos when done. match_others=False draws from the text
        alone, without the other characters' pictures as style references: nothing of theirs (a prop, a
        build, proportions) leaks into the new one."""
        from .. import ai

        file = self._bible_file(path)
        b = self.bible(path)
        group = {"character": "characters", "location": "locations"}.get(kind)
        if not group or key not in b[group]:
            raise AppError(f"no {kind} called {key}")
        item = b[group][key]
        text = item.get("description") or ""
        if len(text.strip()) < 10:
            raise AppError("describe it first (a sentence about how it looks), then ask for a picture")
        style, style_refs = self._picture_style(b, file.parent, style)
        name = item.get("name") or key
        if style_refs is not None:
            refs = style_refs  # another style: its own frames show the look
        else:
            refs = self._style_references(file.parent, b, group, key) if match_others else []
        if kind == "character":
            prompt = ai.character_picture_prompt(style, name, text, with_references=bool(refs))
            rel = Path("refs/characters") / key / f"suggested_{int(time.time())}.png"
        else:
            prompt = ai.place_picture_prompt(style, name, text, with_references=bool(refs))
            rel = Path("refs/locations") / f"{key}_suggested_{int(time.time())}.png"
        job = Job("picture")
        self.jobs[job.id] = job
        job.log(f"Drawing a picture of {name} (about {ai.IMAGE_PRICE_USD:.2f} USD)"
                + (f", in the style of {len(refs)} of the series' pictures…" if refs else "…"))

        def run() -> None:
            try:
                ai.generate_picture(prompt, file.parent / rel, portrait=kind == "character", references=refs,
                                    negative=ai.picture_negative(style))
                data = load_yaml(file)
                entry = data[group][key]
                images = entry.get("images")
                if images is None:
                    entry["images"] = images = []
                images.append(str(rel))
                backup(file)
                save_yaml(file, data)
                job.result = {"path": str(rel)}
                job.log("Done: added to the photos. Keep it, or remove it and ask again.")
                job.status = "done"
            except Exception as e:
                job.log(f"error: {_picture_error(e, text)}")
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def picture_from_photo(self, path: str, key: str, photo: str, style: str | None = None) -> dict:
        """Starts drawing a character from a photo of the real person, in the series' style (or `style`).
        The drawing becomes the main picture; the photo leaves the character's pictures (it stays in the
        folder), so only the drawing goes with the shots. The photo goes to Alibaba once, for this picture:
        the app asks for the person's OK first. About IMAGE_PRICE_USD."""
        from .. import ai

        file = self._bible_file(path)
        b = self.bible(path)
        if key not in b["characters"]:
            raise AppError(f"no character called {key}")
        source = (file.parent / str(photo or "")).resolve()
        if file.parent.resolve() not in source.parents or not source.is_file():
            raise AppError("that photo isn't in this series' folder: add it first")
        if source.suffix.lower() not in IMAGE_TYPES:
            raise AppError("use a .png, .jpg or .webp photo")
        item = b["characters"][key]
        name = item.get("name") or key
        style_text, _ = self._picture_style(b, file.parent, style)
        looks = item.get("description") or ""
        prompt = ai.photo_picture_prompt(style_text, name, looks)
        rel = Path("refs/characters") / key / f"from_photo_{int(time.time())}.png"
        photo_rel = str(source.relative_to(file.parent.resolve()))
        job = Job("picture")
        self.jobs[job.id] = job
        job.log(f"Drawing {name} from {source.name} (about {ai.IMAGE_PRICE_USD:.2f} USD)…")

        def run() -> None:
            try:
                ai.generate_picture(prompt, file.parent / rel, portrait=True, references=[source],
                                    negative=ai.picture_negative(style_text))
                data = load_yaml(file)
                entry = data["characters"][key]
                images = [str(i) for i in entry.get("images") or [] if str(i) != photo_rel]
                entry["images"] = [str(rel)] + images
                backup(file)
                save_yaml(file, data)
                job.result = {"path": str(rel)}
                job.log("Done: the drawing is now the main picture. The photo stays in the folder but isn't sent "
                        "with the shots.")
                job.status = "done"
            except Exception as e:
                job.log(f"error: {_picture_error(e, looks)}")
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def edit_picture(self, path: str, kind: str, key: str, picture: str, change: str) -> dict:
        """Starts changing a picture of a character or place as asked ("remove the couple and the other
        shoppers"), with the image model; the new picture takes the old one's place in its photos, and
        the old file stays in the folder. About IMAGE_PRICE_USD."""
        from .. import ai

        file = self._bible_file(path)
        b = self.bible(path)
        group = {"character": "characters", "location": "locations"}.get(kind)
        if not group or key not in b[group]:
            raise AppError(f"no {kind} called {key}")
        images = [str(i) for i in b[group][key].get("images") or []]
        old = next((i for i in images if i == picture or Path(i).name == Path(picture).name), None)
        if not old:
            raise AppError(f"{key} has no picture called {picture}")
        if len((change or "").strip()) < 5:
            raise AppError("say what to change in the picture")
        source = file.parent / old
        rel = Path(old).with_name(f"{Path(old).stem}_edited_{int(time.time())}.png")
        job = Job("picture")
        self.jobs[job.id] = job
        job.log(f"Changing {Path(old).name}: {change.strip()} (about {ai.IMAGE_PRICE_USD:.2f} USD)…")
        portrait = kind == "character"

        def run() -> None:
            try:
                ai.generate_picture(ai.EDIT_LEAD.format(change=change.strip().rstrip(".") + "."), file.parent / rel,
                                    portrait=portrait, references=[source], negative="")
                data = load_yaml(file)
                entry = data[group][key]
                pics = [str(i) for i in entry.get("images") or []]
                entry["images"] = [str(rel) if i == old else i for i in pics] if old in pics else pics + [str(rel)]
                backup(file)
                save_yaml(file, data)
                job.result = {"path": str(rel)}
                job.log(f"Done: {rel.name} is in its place (the old picture is still in the folder).")
                job.status = "done"
            except Exception as e:  # shown in the app instead of a crash
                job.log(f"error: {_picture_error(e, change)}")
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def upload(self, path: str, kind: str, key: str, filename: str, content: bytes) -> dict:
        """Saves a photo or a recording; returns its path relative to the bible or episode file."""
        folder = self.resolve(path)
        suffix = Path(filename or "").suffix.lower()
        name = _slug(Path(filename or "file").stem) + suffix
        if kind == "audio":
            if suffix not in AUDIO_TYPES:
                raise AppError("use a .wav, .m4a, .mp3, .aac or .flac recording, or an .srt subtitle file")
            dest = folder / "audio" / name
        else:
            if suffix not in IMAGE_TYPES:
                raise AppError("use a .png, .jpg or .webp image")
            if kind == "character":
                sub = f"refs/characters/{_key(key)}"
            elif kind == "location":
                sub = "refs/locations"
            elif kind == "style":  # the default style's frames, or another style's in its own folder
                sub = f"refs/style/{_key(key)}" if (key or "").strip() else "refs/style"
            else:
                raise AppError(f"unknown upload kind {kind}")
            dest = folder / sub / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        rel = str(dest.relative_to(folder))
        if kind == "audio" and suffix not in (".srt", ".vtt") and (folder / PROJECT_FILE).exists():
            data = load_yaml(folder / PROJECT_FILE)
            data["audio_file"] = rel
            save_yaml(folder / PROJECT_FILE, data)
        return {"path": rel, "full": str(dest)}

    # -- an episode ------------------------------------------------------------
    def episode(self, path: str) -> dict:
        p = self.project(path, strict=False)
        chars = {k: (v.get("name") or k) for k, v in p.config["characters"].items()}
        pictures = {k: [{"name": Path(str(i)).name, "path": str(p.path(str(i)))} for i in v.get("images") or []]
                    for k, v in p.config["characters"].items()}
        locs = {k: (v.get("name") or k) for k, v in p.config["locations"].items()}
        audio_dir = p.root / "audio"
        sources = sorted(f.name for f in audio_dir.iterdir()) if audio_dir.exists() else []
        return {"path": str(p.root), "title": p.config.get("title"), "audio_file": p.config.get("audio_file"),
                "ratio": p.config.get("ratio") or "16:9",
                "audio_url": str(p.path(p.config["audio_file"])) if p.config.get("audio_file") else None,
                "series": str(p.series_path.parent.resolve()) if p.series_path else None,
                "characters": chars, "locations": locs, "sources": sources, "pictures": pictures,
                "character_pictures": p.config.get("character_pictures") or "main",
                "camera_options": CAMERA, "running": self.running(p), "script": self._script(p),
                "shots": [s.to_dict() for s in p.shots], "passes": list(p.config["passes"]),
                "styles": {k: (v.get("name") or k) for k, v in (p.config.get("styles") or {}).items() if isinstance(v, dict)},
                "use_style": p.style_name or "", "problems": p.problems,
                "backend": p.config["wan"].get("backend", "alibaba"), "backends": _backends()}

    def save_shots(self, path: str, shots: list[dict]) -> dict:
        p = self.project(path, strict=False)  # saving is how a shot with a problem gets fixed
        clean = []
        for raw in shots:
            data = {k: v for k, v in raw.items() if v not in (None, "", [])}
            try:
                clean.append(Shot.from_dict(data))
            except (ProjectError, TypeError, ValueError) as e:
                raise AppError(f"shot {raw.get('id', '?')}: {e}") from e
        ids = [s.id for s in clean]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise AppError(f"two shots share the id {', '.join(dupes)}")
        for s in clean:
            for c in s.characters:
                if c not in p.config["characters"]:
                    raise AppError(f"shot {s.id}: no character called {c}")
            if s.location and s.location not in p.config["locations"]:
                raise AppError(f"shot {s.id}: no location called {s.location}")
        file = p.root / SHOTS_FILE
        data = load_yaml(file) if file.exists() else None
        if not isinstance(data, dict):
            data = {}
        data["shots"] = [s.to_dict() for s in clean]
        save_yaml(file, data)
        return self.episode(path)

    def split(self, path: str, source: str, language: str | None, force: bool, per_line: bool = False) -> dict:
        from .. import split

        p = self.project(path, strict=False)
        if p.shots and not force:
            raise AppError(f"this episode already has {len(p.shots)} shots; replacing them starts over")
        src = (p.root / "audio" / Path(source).name)
        if not src.exists():
            raise AppError(f"no file {source} in the episode's audio folder")
        # Transcribing takes minutes: it runs in the background and the page follows its progress.
        job = self._start(p, "split")

        text = self._script(p)

        def run() -> None:
            try:
                if src.suffix.lower() in (".srt", ".vtt"):
                    cues = split.parse_subtitles(src.read_text(encoding="utf-8-sig"))
                elif text.strip():
                    job.log("Using your text for the narration lines, and the recording for their timing.")
                    cues = split.split_script(text, src, "small", language or None, progress=job.log)
                else:
                    cues = split.transcribe(src, "small", language or None, progress=job.log)
                cfg = p.config["split"]
                if per_line and src.suffix.lower() in (".srt", ".vtt"):
                    groups, long_lines = split.per_line(cues, float(cfg["max_seconds"]))
                    if long_lines:
                        job.log(f"Subtitle line(s) {', '.join(map(str, long_lines))} ran over "
                                f"{float(cfg['max_seconds']):g} seconds and were cut into parts.")
                else:
                    groups = split.group(cues, float(cfg["min_seconds"]), float(cfg["max_seconds"]))
                p.shots = split.to_shots(groups)
                p.save_shots()
                job.log(f"Made {len(p.shots)} shots.")
                job.result = {"shots": len(p.shots)}
                job.status = "done"
            except Exception as e:  # shown in the app instead of a crash
                job.log(str(e))
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    # -- planning with an outside AI chat ----------------------------------------
    def _subtitles(self, p: Project, source: str):
        from .. import split

        src = p.root / "audio" / Path(source or "").name
        if src.suffix.lower() not in (".srt", ".vtt") or not src.exists():
            raise AppError("add an .srt subtitle file of the recording first, and choose it")
        return split.parse_subtitles(src.read_text(encoding="utf-8-sig"))

    def outside_instructions(self, path: str, source: str) -> dict:
        """The message to paste into ChatGPT, Claude, Gemini...: the series, the lines and the rules."""
        from .. import outside

        p = self.project(path, strict=False)
        try:
            return {"text": outside.instructions(p, self._subtitles(p, source))}
        except ProjectError as e:
            raise AppError(str(e)) from e

    def outside_import(self, path: str, source: str, answer: str) -> dict:
        """Shots from the outside AI's answer (replacing the episode's shots)."""
        from .. import outside

        p = self.project(path, strict=False)
        try:
            shots, notes = outside.plan_shots(p, self._subtitles(p, source), answer)
        except ProjectError as e:
            raise AppError(str(e)) from e
        p.shots = shots
        p.save_shots()
        return {"notes": notes, **self.episode(path)}

    @staticmethod
    def _script(p: Project) -> str:
        f = p.root / SCRIPT_FILE
        return f.read_text(encoding="utf-8") if f.exists() else ""

    def save_script(self, path: str, text: str) -> dict:
        """The text read in the recording; splitting uses it for the narration lines."""
        p = self.project(path, strict=False)
        f = p.root / SCRIPT_FILE
        if (text or "").strip():
            f.write_text(text.strip() + "\n", encoding="utf-8")
        elif f.exists():
            f.unlink()
        return self.episode(path)

    def _start(self, p: Project, kind: str) -> Job:
        """A background job for an episode; one at a time, so a second press can't start another."""
        key = str(p.root)
        with self._lock:
            running = self._busy.get(key)
            if running and self.jobs[running].status == "running":
                what = {"split": "splitting the recording into shots", "render": "making videos",
                        "movie": "making the video file", "comic": "drawing comic panels"}
                raise AppError(f"this episode is busy {what.get(self.jobs[running].kind, 'working')}: "
                               "wait until it finishes")
            job = Job(kind)
            self.jobs[job.id] = job
            self._busy[key] = job.id
        return job

    def running(self, p: Project) -> dict | None:
        job_id = self._busy.get(str(p.root))
        job = self.jobs.get(job_id) if job_id else None
        return {"id": job.id, "kind": job.kind} if job and job.status == "running" else None

    def direct(self, path: str, overwrite: bool) -> dict:
        from .. import director

        p = self.project(path)
        try:
            changed = director.direct(p, overwrite=overwrite)
        except (ProjectError, RuntimeError) as e:
            raise AppError(str(e)) from e
        return {"changed": changed, **self.episode(path)}

    def write_prompts(self, path: str, shots: list[str] | None, again: bool) -> dict:
        """Wan's prompts from the shots' instructions, now instead of at render time."""
        from .. import director

        p = self.project(path)
        try:
            done = director.write_prompts(p, shots or None, again=again and bool(shots))
        except (ProjectError, RuntimeError) as e:
            raise AppError(str(e)) from e
        return {"changed": done, **self.episode(path)}

    # -- comics mode ---------------------------------------------------------------
    def comic(self, path: str) -> dict:
        """The episode as a comic: its panels (one per shot), what drawing the missing ones costs,
        and the comic page once there is one."""
        from ..comic import Comic

        p = self.project(path)
        c = Comic(p)
        try:
            plan = c.plan()
        except ProjectError as e:
            raise AppError(str(e)) from e
        state = c.state()
        panels = [{"id": s.id, "text": s.text, "instruction": s.instruction,
                   "file": str(c.panel_file(s)) if c.panel_file(s).exists() else None,
                   "redraw": s.id in plan["draw"] and s.id in state}
                  for s in c.shots()]
        page = c.folder / "comic.html"
        return {**plan, "panels_list": panels, "page": str(page) if page.exists() else None,
                "running": self.running(p)}

    def draw_comic(self, path: str, shots: list[str] | None = None, again: bool = False) -> dict:
        """Draws the comic's panels that are missing or changed (or `shots` again): about $0.03 each.
        The app shows the price first and starts this only after the person's yes."""
        from .. import ai
        from ..comic import Comic

        p = self.project(path)
        c = Comic(p)
        plan = c.plan(shots or None, again)
        if not plan["draw"]:
            raise AppError("every panel is already drawn: change a shot, or ask for some again")
        job = self._start(p, "comic")
        job.log(f"Drawing {len(plan['draw'])} panel(s), about {plan['total']:.2f} USD "
                f"({ai.IMAGE_PRICE_USD:.2f} each)…")

        def run() -> None:
            try:
                out = c.draw(shots or None, again, log=job.log)
                job.result = out
                if out["failed"]:
                    job.log(f"{len(out['failed'])} panel(s) weren't drawn: {', '.join(out['failed'])}. "
                            "Refused ones aren't charged; reword their shot and draw them again.")
                job.log(f"Done: {len(out['made'])} panel(s), {out['spent']:.2f} USD.")
                job.status = "done"
            except Exception as e:
                job.log(f"error: {e}")
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def comic_page(self, path: str) -> dict:
        """Builds the comic page again from the panels there are (e.g. after changing the narration)."""
        from ..comic import Comic

        try:
            page = Comic(self.project(path)).build_page()
        except ProjectError as e:
            raise AppError(str(e)) from e
        return {"page": str(page)}

    # -- price and render --------------------------------------------------------
    def plan(self, path: str, pass_name: str = "draft", shots: list[str] | None = None, takes: int | None = None,
             resolution: str | None = None, ratio: str | None = None) -> dict:
        from ..render import Renderer

        p = self.project(path)
        try:
            r = Renderer(p, pass_name, takes=takes, shot_ids=shots or None, log=lambda m: None,
                         resolution=resolution or None, ratio=ratio or None)
        except ProjectError as e:
            raise AppError(str(e)) from e
        from ..prompts import request_duration

        pad = float(p.config["wan"].get("duration_pad") or 0)
        items = [{"shot": i.shot.id, "take": i.take, "status": i.status, "estimate": round(i.estimate, 2),
                  "seconds": i.request.duration if i.request else request_duration(i.shot, pad), "note": i.note,
                  "prompt": i.request.prompt if i.request else None} for i in r.plan()]
        items += [{"shot": s.id, "take": "", "status": "own", "estimate": 0, "seconds": round(s.duration, 2),
                   "note": "your own photo or video: not generated, it goes on the timeline at Export ({})".format(s.own), "prompt": None} for s in r.own_shots]
        items.sort(key=lambda i: next(n for n, s in enumerate(p.shots) if s.id == i["shot"]))
        new = [i for i in items if i["status"] in ("new", "waits")]
        return {"items": items, "new": len(new), "total": round(sum(i["estimate"] for i in new), 2),
                "currency": r.currency, "budget": p.config["budget"].get("max_per_run", 0), "backend": r.backend,
                "resolution": r.resolution, "ratio": r.ratio or p.config.get("ratio"),
                "own": len(r.own_shots)}

    def render(self, path: str, pass_name: str = "draft", shots: list[str] | None = None,
               takes: int | None = None, resolution: str | None = None, ratio: str | None = None) -> dict:
        from ..render import Renderer

        p = self.project(path)
        job = self._start(p, "render")
        try:
            renderer = Renderer(p, pass_name, takes=takes, shot_ids=shots or None, log=job.log,
                                resolution=resolution or None, ratio=ratio or None)
        except ProjectError as e:
            job.status = "error"
            raise AppError(str(e)) from e

        job.stop = renderer.cancel

        def run() -> None:
            try:
                job.result = renderer.run()
                job.log(f"\n{job.result['ok']} ready, {job.result['failed']} failed, skipped or stopped. "
                        f"Spent: {job.result['spent']:.2f} {job.result['currency']}")
                job.status = "stopped" if renderer.cancelled else "done"
            except Exception as e:  # shown in the app instead of a crash
                job.log(f"error: {e}")
                job.log(traceback.format_exc(limit=3))
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def stop(self, job_id: str) -> dict:
        """Stop button: a render sends nothing more and cancels what still waits in Alibaba's queue."""
        job = self.jobs.get(job_id)
        if not job or job.status != "running" or not getattr(job, "stop", None):
            raise AppError("nothing to stop")
        job.stop()
        return {"ok": True}

    def busy(self) -> list[str]:
        """What is still running (renders, splits, pictures), which a restart would cut off."""
        return sorted({j.kind for j in self.jobs.values() if j.status == "running"})

    def job(self, job_id: str, since: int = 0) -> dict:
        job = self.jobs.get(job_id)
        if not job:
            raise AppError("no such job")
        return job.as_dict(since)

    # -- review and export -------------------------------------------------------
    def takes(self, path: str, pass_name: str = "draft", resolution: str | None = None, ratio: str | None = None) -> dict:
        from ..render import current_choice, current_takes, track_name

        p = self.project(path)
        resolution, ratio = resolution or None, ratio or None
        track = track_name(p, pass_name, resolution, ratio)
        out = []
        for s in p.shots:
            takes = current_takes(p, s, pass_name, resolution, ratio)
            chosen = current_choice(p, s, pass_name, resolution, ratio)
            older = len([j for j in p.state.succeeded(s.id, pass_name) if j.get("track", pass_name) == track]) - len(takes)
            last = max((j for j in p.state.jobs.values() if j.get("shot") == s.id and j.get("pass") == pass_name),
                       key=lambda j: j.get("submitted") or 0, default=None)
            error = last.get("message") if last and last.get("status") == "FAILED" else None
            out.append({"id": s.id, "start": s.start, "end": s.end, "text": s.text, "action": s.action,
                        "picked": p.state.picked_key(s.id, track), "chosen": chosen["key"] if chosen else None,
                        "older": older, "error": error,
                        "takes": [{"key": j["key"], "take": j.get("take", 1), "seed": j.get("seed"),
                                   "number": p.state.render_number(j),
                                   "file": str(p.path(j["file"]))} for j in takes]})
        return {"pass": pass_name, "track": track, "shots": out}

    def pick(self, path: str, shot: str, pass_name: str, key: str, resolution: str | None = None,
             ratio: str | None = None) -> dict:
        from ..render import track_name

        p = self.project(path)
        job = p.state.get_job(key)
        if not job or job.get("shot") != shot or job.get("pass") != pass_name:
            raise AppError("unknown take")
        from ..export import update_edit_clip

        p.state.pick(shot, track_name(p, pass_name, resolution or None, ratio or None), key)
        # The shot's clip in the DaVinci folder (edit/S03.mp4) becomes this take right away.
        edit = update_edit_clip(p, shot, resolution or None, ratio or None)
        return {"ok": True, "edit_file": p.rel(edit) if edit else None}

    # -- zips in and out (for Storyreel on a server) ----------------------------
    def import_zip(self, filename: str, content: bytes) -> dict:
        """A zipped series or episode folder from your computer becomes a folder in the workspace."""
        from .bundle import BundleError, import_zip

        if not filename.lower().endswith(".zip"):
            raise AppError("choose a .zip file")
        try:
            folder = import_zip(content, self.workspace, filename)
        except BundleError as e:
            raise AppError(str(e)) from e
        found = find_projects(folder)
        return {"path": str(folder), "series": len(found["series"]), "episodes": len(found["episodes"])}

    def download(self, path: str, out) -> str:
        """Writes the folder (everything in it: files, renders, picks) as a .zip to `out`; returns its name."""
        from .bundle import zip_folder

        folder = self.resolve(path)
        if not folder.is_dir() or folder == self.workspace:
            raise AppError("choose a series or an episode folder")
        zip_folder(folder, out)
        return f"{folder.name}.zip"

    def davinci_download(self, path: str, out, use: str = "best", resolution: str | None = None,
                         ratio: str | None = None) -> str:
        """Exports the timeline and writes it with every clip and sound it uses as a .zip to `out`."""
        from ..export import export_fcpxml
        from .bundle import davinci_zip

        p = self.project(path)
        with redirect_stdout(io.StringIO()):
            timeline, _ = export_fcpxml(p, use=use, resolution=resolution or None, ratio=ratio or None)
        davinci_zip(timeline, p.root, out)
        return f"{p.root.name} - DaVinci.zip"

    def show_edit_folder(self, path: str, resolution: str | None = None, ratio: str | None = None) -> dict:
        """Opens the episode's DaVinci clip folder in Finder (or the file manager)."""
        import platform
        import subprocess

        from ..export import edit_folder

        folder = edit_folder(self.project(path), resolution or None, ratio or None)
        folder.mkdir(parents=True, exist_ok=True)
        opener = {"Darwin": ["open"], "Windows": ["explorer"]}.get(platform.system(), ["xdg-open"])
        try:
            subprocess.Popen(opener + [str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise AppError(f"couldn't open the folder ({e}); it is {folder}") from e
        return {"folder": str(folder)}

    def keep(self, path: str, shots: list[str], resolution: str | None = None, ratio: str | None = None) -> dict:
        from ..render import keep_take

        p = self.project(path)
        try:
            selected = p.select(shots)
        except ProjectError as e:
            raise AppError(str(e)) from e
        kept = [s.id for s in selected if keep_take(p, s, "draft", resolution or None, ratio or None)]
        return {"kept": kept}

    def movie(self, path: str, use: str = "best", resolution: str | None = None, ratio: str | None = None,
              subtitles: bool = False) -> dict:
        """Makes the finished video file in the background; the page follows its progress."""
        from ..export import make_movie

        p = self.project(path)
        job = self._start(p, "movie")

        def run() -> None:
            try:
                out, notes = make_movie(p, use=use, resolution=resolution or None, ratio=ratio or None,
                                        subtitles=bool(subtitles), log=job.log)
                for n in notes:
                    job.log(f"note: {n}")
                job.result = {"file": str(out), "name": out.name, "notes": notes}
                job.status = "done"
            except Exception as e:  # shown in the app instead of a crash
                job.log(str(e))
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return {"id": job.id}

    # -- save to GitHub: one button for people who don't use git --------------------
    def git_status(self, path: str) -> dict:
        from .. import gitsave

        try:
            return gitsave.status(self.resolve(path), self.workspace)
        except gitsave.GitError as e:
            return {"repo": False, "error": str(e)}

    def git_save(self, path: str, message: str = "", force: bool = False) -> dict:
        from .. import gitsave

        if self.busy():
            raise AppError("wait until " + " and ".join(self.busy()) + " finishes, then save")
        try:
            return gitsave.save(self.resolve(path), self.workspace, message, force)
        except gitsave.GitError as e:
            raise AppError(str(e)) from e

    # -- the assistant: a chat that does the whole job with the writing AI -----------
    @property
    def assistant(self):
        from ..assistant import Assistant

        if getattr(self, "_assistant", None) is None:
            self._assistant = Assistant(self)
        return self._assistant

    def _assist(self, fn, *args):
        try:
            return fn(*args)
        except ProjectError as e:
            raise AppError(str(e)) from e

    def assistant_history(self) -> dict:
        return self.assistant.history()

    def assistant_send(self, text: str, files: list[str] | None = None, page: str = "") -> dict:
        if not (text or "").strip() and not files:
            raise AppError("write something first")
        return self._assist(self.assistant.send, text, files or [], page)

    def assistant_attach(self, filename: str, content: bytes) -> dict:
        return self._assist(self.assistant.attach, filename, content)

    def assistant_approve(self, proposal_id: str) -> dict:
        return self._assist(self.assistant.approve, proposal_id)

    def assistant_decline(self, proposal_id: str) -> dict:
        return self._assist(self.assistant.decline, proposal_id)

    def assistant_reset(self) -> dict:
        return self.assistant.reset()

    def export(self, path: str, use: str = "best", resolution: str | None = None, ratio: str | None = None) -> dict:
        from ..export import export_fcpxml

        p = self.project(path)
        with redirect_stdout(io.StringIO()):
            out, notes = export_fcpxml(p, use=use, resolution=resolution or None, ratio=ratio or None)
        return {"file": str(out), "name": out.name, "notes": notes}


def _plain(value: Any) -> Any:
    """Round-trip YAML (with comments) as plain dicts and lists for JSON."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)
