"""Builds the Wan request for a shot from the show bible.

Wan keeps no memory between calls, so every request carries the full context:
the fixed style block, the cast in the shot, the location, the action, the camera
move and a continuity note from the previous shot. Only the action and camera
change from shot to shot, which is what keeps the look consistent.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import media
from .project import Project, ProjectError, Shot

MAX_REFERENCE_IMAGES = 10
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MIN_DURATION, MAX_DURATION = 2, 30


@dataclass
class Request:
    shot_id: str
    pass_name: str
    take: int
    mode: str
    seed: int
    resolution: str
    duration: int
    prompt: str
    body: dict
    key: str
    images: list[str] = field(default_factory=list)  # source image paths, for display
    warnings: list[str] = field(default_factory=list)


# Words Alibaba's content filter ("Green net") has refused, or is very likely to refuse,
# whatever the context. Checked before anything is sent, so a shot is fixed up front.
RISKY_WORDS = ("nazi", "hitler", "violent", "violence", "murder", "murdered", "kill", "killed",
               "killing", "terror", "terrorist", "rape")


def risky_words(text: str) -> list[str]:
    # "nazi" also inside other words (e.g. in a nickname, but not in "Ashkenazi"); the rest only as whole words.
    return [w for w in RISKY_WORDS
            if re.search(r"(?<!ashke)nazi" if w == "nazi" else rf"\b{w}\b", text, re.IGNORECASE)]


def base_seed(shot: Shot) -> int:
    if shot.seed is not None:
        return int(shot.seed)
    return int(hashlib.sha256(shot.id.encode()).hexdigest()[:8], 16) % 2_000_000_000


def request_duration(shot: Shot, pad: float = 0.0) -> int:
    """Wan takes whole seconds; generate just enough to cover the shot."""
    return max(MIN_DURATION, min(MAX_DURATION, math.ceil(shot.duration + pad - 1e-6)))


def generates_audio(project: Project, shot: Shot) -> bool:
    if shot.audio is not None:
        return bool(shot.audio)
    return bool(project.config["wan"].get("generate_audio"))


def resolve_mode(project: Project, shot: Shot) -> str:
    if shot.mode != "auto":
        return shot.mode
    if shot.keyframe:
        return "keyframe"
    if reference_images(project, shot):
        return "refs"
    return "text"


def character_pictures(project: Project, shot: Shot, key: str) -> list[str]:
    """The pictures of one character that go with a shot: the ones the shot chose (by file
    name), else the character's main (first) picture, or all of them with `character_pictures: all`."""
    images = [str(p) for p in project.config["characters"][key].get("images") or []]
    chosen = shot.pictures.get(key)
    if chosen:
        return [next(p for p in images if p == name or Path(p).name == name) for name in chosen]
    return images if project.config.get("character_pictures") == "all" else images[:1]


def reference_images(project: Project, shot: Shot) -> list[tuple[str, str]]:
    """(label, path) pairs in priority order: shot refs, cast, location, style."""
    cfg = project.config
    out: list[tuple[str, str]] = []
    for path in shot.refs:
        out.append(("shot", path))
    for key in shot.characters:
        for path in character_pictures(project, shot, key):
            out.append((f"char:{key}", path))
    location = cfg["locations"][shot.location] if shot.location else {}
    for path in location.get("images", []) or []:
        out.append(("location", path))
    # A location can replace the style frames, e.g. when one of them shows a scene that
    # Wan keeps copying into that place.
    style_images = location["style_images"] if "style_images" in location else cfg["style"].get("images")
    for path in style_images or []:
        out.append(("style", path))
    return out


MIN_IMAGE_SIDE, MAX_IMAGE_SIDE = 240, 8000
_sizes: dict[tuple[str, float], tuple[int, int]] = {}


def big_enough(project: Project, p: Path) -> Path:
    """Wan rejects images under 240 px on a side; send an enlarged copy of small ones."""
    key = (str(p), p.stat().st_mtime)
    if key not in _sizes:
        info = media.probe(p)
        _sizes[key] = (info.get("width", 0), info.get("height", 0))
    w, h = _sizes[key]
    if not w or not h:
        raise ProjectError(f"can't read image size: {p}")
    if max(w, h) / min(w, h) > 8:
        raise ProjectError(f"image is too long and thin for Wan (max 8:1): {p}")
    if min(w, h) >= MIN_IMAGE_SIDE:
        return p
    scale = MIN_IMAGE_SIDE / min(w, h)
    nw, nh = (math.ceil(w * scale / 2) * 2, math.ceil(h * scale / 2) * 2)
    if max(nw, nh) > MAX_IMAGE_SIDE:
        raise ProjectError(f"image can't be enlarged to Wan's 240 px minimum: {p}")
    digest = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    out = project.path(f".storyreel/resized/{digest}_{nw}x{nh}{p.suffix.lower() or '.png'}")
    if not out.exists():
        media.resize(p, out, nw, nh)
    return out


_data_urls: dict[tuple[str, float, int], str] = {}


def image_url(project: Project, path: str) -> str:
    """Public URLs are passed through; local images are sent inline as Base64.

    The encoding is kept per file version, because review, export and status rebuild every
    shot's request to recognise its current takes."""
    if path.startswith(("http://", "https://", "data:")):
        return path
    p = project.path(path)
    if not p.exists():
        raise ProjectError(f"image not found: {path}")
    st = p.stat()
    key = (str(p.resolve()), st.st_mtime, st.st_size)
    if key not in _data_urls:
        q = big_enough(project, p)
        data = q.read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            raise ProjectError(f"image over 20 MB: {path}")
        mime = mimetypes.guess_type(q.name)[0] or "image/png"
        _data_urls[key] = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    return _data_urls[key]


def _character_line(project: Project, key: str) -> str:
    c = project.config["characters"][key]
    name = c.get("name") or key
    desc = (c.get("description") or "").strip()
    return f"{name}: {desc}" if desc else name


def _location_line(project: Project, key: str) -> str:
    loc = project.config["locations"][key]
    return (loc.get("description") or loc.get("name") or key).strip()


def name_variants(name: str, aliases: list[str] | None = None) -> list[str]:
    """Ways a character may be called in an action: "Me (the narrator)" -> "the narrator",
    "My sister" -> "sister", "Uncle Jonas" -> "Jonas", "The ferryman" -> "ferryman"."""
    out = [name]
    base = re.sub(r"\s*\(.*?\)", "", name).strip()
    out += [base] + re.findall(r"\((.*?)\)", name)
    for prefix in ("my ", "the ", "uncle ", "aunt ", "judge "):
        if base.lower().startswith(prefix):
            out.append(base[len(prefix):])
    out += list(aliases or [])
    seen, variants = set(), []
    for v in sorted((v.strip() for v in out), key=len, reverse=True):
        if len(v) >= 3 and v.lower() not in seen and v.lower() not in ("me", "the"):
            seen.add(v.lower())
            variants.append(v)
    return variants


def link_characters(project: Project, shot: Shot, action: str, image_numbers) -> str:
    """Point the first mention of each character in the action at their reference images,
    e.g. "Mira dances" -> "Mira (Image 5) dances", so Wan knows who is who."""
    for key in shot.characters:
        ref = image_numbers(f"char:{key}")
        if not ref:
            continue
        c = project.config["characters"][key]
        for variant in name_variants(c.get("name") or key, c.get("aliases")):
            m = re.search(rf"(?<![\w(]){re.escape(variant)}(?![\w)])", action, re.IGNORECASE)
            if m:
                action = f"{action[:m.end()]} ({ref}){action[m.end():]}"
                break
    return action


NO_SENTENCE = re.compile(r"(?i)^(no|never|without)\b")


def split_negatives(text: str) -> tuple[str, list[str]]:
    """The text without its "No photorealism, no 3D." sentences, and those as negative-prompt items:
    a "no X" inside a prompt tends to bring X, a negative prompt keeps it out."""
    keep, negatives = [], []
    for sentence in re.split(r"(?<=[.!?])\s+", " ".join((text or "").split())):
        if NO_SENTENCE.match(sentence) and ";" in sentence:
            # "No text on screen; book pages show only symbols.": only the part before the semicolon is
            # a "no", the rest is something that should be there.
            sentence, rest = (x.strip() for x in sentence.split(";", 1))
            if rest:
                keep.append(rest[0].upper() + rest[1:])
        if NO_SENTENCE.match(sentence):
            for part in re.split(r",|\bor\b|\band\b", sentence.rstrip(".!")):
                item = NO_SENTENCE.sub("", part.strip()).strip(" .:;")
                if item:
                    negatives.append(item)
        elif sentence:
            keep.append(sentence)
    return " ".join(keep), negatives


def negative_prompt(project: Project) -> str:
    """The series' negative prompt, plus its style's and rules' "No ..." items when prompts are prose."""
    cfg = project.config
    items = [x.strip() for x in str(cfg["wan"].get("negative_prompt") or "").split(",") if x.strip()]
    if cfg.get("prompt_format") == "prose":
        items += split_negatives(cfg["style"].get("text") or "")[1]
        items += split_negatives(cfg["style"].get("rules") or "")[1]
    seen, out = set(), []
    for item in items:
        if item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return ", ".join(out)[:500]


def _sentence(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


def build_prose_prompt(project: Project, shot: Shot, mode: str, labels: list[str]) -> str:
    """The prompt as a director's shot description, in paragraphs: the look and the place (with its
    light and atmosphere), who is in the shot, the action, then the camera and the series' rules.
    No "previous shot" line: Wan tends to draw what it reads, so each shot describes only itself."""
    cfg = project.config

    def image_numbers(label: str) -> str:
        nums = [str(i + 1) for i, l in enumerate(labels) if l == label]
        if not nums:
            return ""
        return f"Image {nums[0]}" if len(nums) == 1 else f"Images {', '.join(nums[:-1])} and {nums[-1]}"

    paragraphs: list[str] = []
    style = split_negatives(cfg["style"].get("text") or "")[0]
    place = ""
    if shot.location:
        ref = image_numbers("location") if mode == "refs" else ""
        place = _sentence(_location_line(project, shot.location)) + (f" (The place as in {ref}.)" if ref else "")
    if style or place:
        paragraphs.append(" ".join(p for p in (_sentence(style), place) if p))

    if shot.characters:
        who = []
        for key in shot.characters:
            ref = image_numbers(f"char:{key}") if mode == "refs" else ""
            who.append(_sentence(_character_line(project, key)) + (f" (As in {ref}.)" if ref else ""))
        lead = "In the shot: " if len(who) == 1 else "In the shot, each appearing once: "
        paragraphs.append(lead + " ".join(who))
    elif mode in ("refs", "text"):
        paragraphs.append("None of the series' recurring characters is in the shot; anyone on screen is described below.")

    notes = []
    if mode == "refs":
        style_ref = image_numbers("style")
        if style_ref:
            notes.append(f"{style_ref} only shows the style: match its look, not its content.")
        shot_ref = image_numbers("shot")
        if shot_ref:
            notes.append(f"{shot_ref} shows the composition of this shot.")
    elif mode == "keyframe":
        notes.append("The video starts exactly from the given first frame; keep its characters, setting and style.")
    elif mode == "chain":
        notes.append("The video continues directly from the given first frame, the last frame of the previous shot.")
    if notes:
        paragraphs.append(" ".join(notes))

    if shot.action:
        action = shot.action.strip()
        if mode == "refs":
            action = link_characters(project, shot, action, image_numbers)
        paragraphs.append(action)
    if shot.sound and generates_audio(project, shot):
        paragraphs.append(_sentence(f"Sound: {shot.sound.strip()}"))

    closing = []
    if shot.camera:
        closing.append(_sentence(shot.camera))
    rules = split_negatives(cfg["style"].get("rules") or "")[0]
    if rules:
        closing.append(rules)
    if closing:
        paragraphs.append(" ".join(closing))
    return "\n\n".join(paragraphs)


def build_prompt(project: Project, shot: Shot, mode: str, labels: list[str]) -> str:
    """labels: the label of each reference image in the order sent (refs mode only)."""
    cfg = project.config
    if cfg.get("prompt_format") == "prose":
        return build_prose_prompt(project, shot, mode, labels)
    parts: list[str] = []
    style = (cfg["style"].get("text") or "").strip()
    if style:
        parts.append(f"Style: {style}")

    def image_numbers(label: str) -> str:
        nums = [str(i + 1) for i, l in enumerate(labels) if l == label]
        if not nums:
            return ""
        if len(nums) == 1:
            return f"Image {nums[0]}"
        return f"Images {', '.join(nums[:-1])} and {nums[-1]}"

    if shot.characters:
        lines = []
        for key in shot.characters:
            ref = image_numbers(f"char:{key}") if mode == "refs" else ""
            line = _character_line(project, key)
            lines.append(f"{line} (as shown in {ref})" if ref else line)
        parts.append("Characters: " + " | ".join(lines))
    elif mode in ("refs", "text"):
        parts.append("Characters: none of the recurring cast; anyone on screen is described in the action.")

    if shot.location:
        ref = image_numbers("location") if mode == "refs" else ""
        loc = _location_line(project, shot.location)
        parts.append(f"Setting: {loc}" + (f" (as shown in {ref})" if ref else ""))

    if mode == "refs":
        style_ref = image_numbers("style")
        if style_ref:
            parts.append(f"{style_ref}: style reference only. Match the look, not the content.")
        shot_ref = image_numbers("shot")
        if shot_ref:
            parts.append(f"{shot_ref}: composition reference for this shot.")
    elif mode == "keyframe":
        parts.append("The video starts exactly from the given first frame; keep its characters, setting and style.")
    elif mode == "chain":
        parts.append("The video continues directly from the given first frame, which is the last frame of the previous shot.")

    if shot.action:
        action = shot.action.strip()
        if mode == "refs":
            action = link_characters(project, shot, action, image_numbers)
        parts.append(f"Action: {action}")
    if shot.camera:
        parts.append(f"Camera: {shot.camera.strip()}")
    if shot.sound and generates_audio(project, shot):
        parts.append(f"Sound: {shot.sound.strip()}")

    prev = project.previous_in_scene(shot)
    if prev and prev.action and mode != "chain":
        parts.append(f"Continuity: the previous shot showed: {prev.action.strip()}")

    rules = (cfg["style"].get("rules") or "").strip()
    if rules:
        parts.append(rules)
    return "\n".join(parts)


def build_request(
    project: Project,
    shot: Shot,
    pass_name: str,
    take: int,
    *,
    first_frame: str | None = None,
    seed: int | None = None,
    backend: str | None = None,
    resolution: str | None = None,
    ratio: str | None = None,
) -> Request:
    """first_frame: image path to start from (chain mode passes the previous shot's last frame).

    resolution and ratio override the pass and the project for this one generation, so the same
    shots can be made e.g. 16:9 for YouTube and 9:16 for Reels without touching the episode."""
    cfg = project.config
    wan = cfg["wan"]
    pass_cfg = project.pass_config(pass_name)
    mode = resolve_mode(project, shot)
    resolution = resolution or pass_cfg["resolution"]
    duration = request_duration(shot, float(wan.get("duration_pad") or 0))
    seed = (base_seed(shot) + take - 1) if seed is None else seed
    warnings: list[str] = []

    media: list[dict] = []
    labels: list[str] = []
    images: list[str] = []
    if mode == "refs":
        refs = reference_images(project, shot)
        if len(refs) > MAX_REFERENCE_IMAGES:
            warnings.append(f"{len(refs)} reference images, only the first {MAX_REFERENCE_IMAGES} are sent")
            refs = refs[:MAX_REFERENCE_IMAGES]
        for label, path in refs:
            media.append({"type": "reference_image", "url": image_url(project, path)})
            labels.append(label)
            images.append(path)
    elif mode == "keyframe":
        if not shot.keyframe:
            raise ProjectError(f"shot {shot.id}: mode keyframe needs a `keyframe` image")
        media.append({"type": "first_frame", "url": image_url(project, shot.keyframe)})
        images.append(shot.keyframe)
    elif mode == "chain":
        if not first_frame:
            raise ProjectError(f"shot {shot.id}: chain mode needs the previous shot rendered first")
        media.append({"type": "first_frame", "url": image_url(project, first_frame)})
        images.append(first_frame)
    if shot.last_frame and mode in ("keyframe", "chain"):
        media.append({"type": "last_frame", "url": image_url(project, shot.last_frame)})
        images.append(shot.last_frame)
    elif shot.last_frame:
        warnings.append("last_frame is ignored outside keyframe/chain mode (Wan can't mix it with references)")

    if shot.sound and not generates_audio(project, shot):
        warnings.append("`sound` is ignored because sound generation is off (set `audio: true` on the shot)")
    prompt = build_prompt(project, shot, mode, labels)
    risky = risky_words(prompt)
    if risky:
        warnings.append(
            f"contains {', '.join(repr(w) for w in risky)}, which Alibaba's content filter usually refuses; "
            "reword it in shots.yaml or the character's name/description"
        )
    body_input: dict = {"prompt": prompt}
    if media:
        body_input["media"] = media
    negative = negative_prompt(project)
    if negative:
        body_input["negative_prompt"] = negative
    ratio = ratio or cfg.get("ratio") or "adaptive"
    if mode in ("keyframe", "chain"):
        ratio = "adaptive"  # follow the first frame
    body = {
        "model": wan["model"],
        "input": body_input,
        "parameters": {
            "resolution": resolution,
            "ratio": ratio,
            "duration": duration,
            "seed": seed,
            "audio": generates_audio(project, shot),
            "prompt_extend": bool(wan.get("prompt_extend")),
            "watermark": bool(wan.get("watermark")),
        },
    }
    backend = backend or wan.get("backend", "alibaba")
    fingerprint: dict = {"backend": backend, "body": body}
    from .wan import backend_model

    if backend_model(wan, backend):  # another service's model makes another video
        fingerprint["model"] = backend_model(wan, backend)
    key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    return Request(
        shot_id=shot.id,
        pass_name=pass_name,
        take=take,
        mode=mode,
        seed=seed,
        resolution=resolution,
        duration=duration,
        prompt=prompt,
        body=body,
        key=key,
        images=images,
        warnings=warnings,
    )
