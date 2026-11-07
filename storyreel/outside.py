"""Planning an episode's shots with an AI chat of the user's choice (ChatGPT, Claude, Gemini, ...).

Storyreel writes the instructions: the series' characters and places, the episode's subtitle lines
with their times, the rules and the exact answer format. The user pastes them into the chat, and
pastes the answer back; Storyreel checks it and turns it into shots. The subtitle lines keep their
timing: the AI only decides which lines make a shot, and what is seen in it.
"""

from __future__ import annotations

import json
import math
import re

from .director import CAMERA, _bible
from .project import Project, ProjectError, Shot
from .split import Cue, per_line, to_shots

ANSWER_EXAMPLE = {"shots": [
    {"lines": [1, 2], "scene": 1, "characters": ["me"], "location": "cell",
     "camera": "medium shot, eye level, static",
     "instruction": "What is seen on screen: who does what, where, and the mood."},
]}


def _lines(cues: list[Cue]) -> list[Cue]:
    """The subtitle lines as shots would cover them: silences joined to the line before, nothing cut."""
    return per_line(cues, max_s=math.inf)[0]


def instructions(project: Project, cues: list[Cue]) -> str:
    """The message to paste into an AI chat."""
    lines = _lines(cues)
    if not lines:
        raise ProjectError("the subtitle file has no lines")
    split = project.config["split"]
    lo, hi = float(split["min_seconds"]), float(split["max_seconds"])
    camera = "\n".join(f"  {k}: {', '.join(term for term, _ in v)}" for k, v in CAMERA.items())
    rows = "\n".join(f"{i}. [{c.start:.1f}–{c.end:.1f} s, {c.end - c.start:.1f} s] {c.text}"
                     for i, c in enumerate(lines, 1))
    style = (project.config["style"].get("text") or "").strip()
    rules = (project.config["style"].get("rules") or "").strip()
    return f"""You are the storyboard director of an animated episode. I recorded the narration; below are its
subtitle lines with their times. Plan the episode's shots for an AI video model (Wan) that makes
one short clip per shot and remembers nothing between clips.

THE SERIES
{_bible(project)}
{f"(The look of the series, for context: {style})" if style else ""}
{f"Rules of the series that every shot must respect: {rules}" if rules else ""}

THE SUBTITLE LINES
{rows}

WHAT TO DO
1. Group the lines into shots. Each shot is ONE line or SEVERAL CONSECUTIVE lines. Use every line
   exactly once, in order. A shot should last {lo:g}–{hi:g} seconds (add up the lines' durations); a
   single line may be shorter or longer when it can't be helped.
2. "scene": a number starting at 1; increase it when the place or the time changes.
3. "characters": the keys (from the Cast list above, e.g. "me") of the characters VISIBLE in the
   shot. [] when no one from the cast is visible; describe anyone else in the instruction.
4. "location": a key from the Locations list, or null.
5. "camera": framing, angle and movement, comma-separated, each from these lists:
{camera}
6. "instruction": what is SEEN on screen, concretely, in 1–3 sentences: who does what, where,
   expressions, lighting, mood. Write it in the language of the narration. No camera words (they
   go in "camera"), no on-screen text, no quotes of dialogue. Be gentle with violence, weapons,
   drugs and politics: the video model's content filter refuses them, so show them indirectly.
   Keep continuity: clothes, props and positions carry over within a scene.

THE ANSWER
Reply with JSON only, in exactly this form (one object per shot, in order):
{{"shots": [
  {json.dumps(ANSWER_EXAMPLE["shots"][0], ensure_ascii=False)},
  ...
]}}
"""


def _json(text: str) -> dict:
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (text or "").strip())
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ProjectError("the answer has no JSON in it: paste the AI's whole answer")
    try:
        data = json.loads(m.group(0))
    except ValueError as e:
        raise ProjectError(f"the answer's JSON couldn't be read ({e}): ask the AI to reply with the JSON only") from e
    if not isinstance(data, dict) or not isinstance(data.get("shots"), list) or not data["shots"]:
        raise ProjectError('the answer should look like {"shots": [...]}')
    return data


def plan_shots(project: Project, cues: list[Cue], answer: str) -> tuple[list[Shot], list[str]]:
    """The shots from the AI's answer, and notes about anything that was fixed or dropped."""
    lines = _lines(cues)
    data = _json(answer)
    chars, locs = project.config["characters"], project.config["locations"]
    camera_terms = {term for v in CAMERA.values() for term, _ in v}
    notes: list[str] = []
    expected = 1
    shots: list[Shot] = []
    groups = []
    for n, item in enumerate(data["shots"], 1):
        if not isinstance(item, dict):
            raise ProjectError(f"shot {n} in the answer isn't an object")
        raw = item.get("lines")
        nums = [raw] if isinstance(raw, int) else raw
        if not isinstance(nums, list) or not nums or not all(isinstance(x, int) for x in nums):
            raise ProjectError(f"shot {n} in the answer has no line numbers")
        nums = sorted(nums)
        if nums != list(range(expected, expected + len(nums))):
            raise ProjectError(f"shot {n} in the answer has lines {nums}, but line {expected} comes next: "
                               "every line must be used once, in order")
        if nums[-1] > len(lines):
            raise ProjectError(f"shot {n} in the answer uses line {nums[-1]}, but there are only {len(lines)} lines")
        expected = nums[-1] + 1
        groups.append((nums, item))
    if expected <= len(lines):
        raise ProjectError(f"the answer stops at line {expected - 1} of {len(lines)}: ask the AI for the rest")

    for nums, item in groups:
        part = [lines[i - 1] for i in nums]
        shot = to_shots([Cue(part[0].start, part[-1].end, " ".join(c.text for c in part))])[0]
        shot.id = f"S{len(shots) + 1:02d}"
        try:
            shot.scene = int(item.get("scene") or (shots[-1].scene if shots else 1))
        except (TypeError, ValueError):
            shot.scene = shots[-1].scene if shots else 1
        wanted = [str(c) for c in item.get("characters") or []]
        unknown = [c for c in wanted if c not in chars]
        if unknown:
            notes.append(f"{shot.id}: left out {', '.join(unknown)} (not in the series' cast)")
        shot.characters = [c for c in wanted if c in chars]
        loc = item.get("location")
        if loc and loc not in locs:
            notes.append(f"{shot.id}: place {loc} isn't in the series, left empty")
            loc = None
        shot.location = loc or None
        cam = str(item.get("camera") or "").strip()
        if cam and not all(p.strip().lower() in camera_terms for p in cam.split(",")):
            notes.append(f"{shot.id}: camera '{cam}' isn't from the lists; kept as written")
        shot.camera = cam
        shot.instruction = str(item.get("instruction") or "").strip()
        if not shot.instruction:
            notes.append(f"{shot.id}: no instruction")
        if shot.duration > float(project.config["split"]["max_seconds"]) + 0.5:
            notes.append(f"{shot.id}: {shot.duration:.1f} s, longer than Wan's clips; consider splitting it")
        shots.append(shot)
    width = max(2, len(str(len(shots))))
    for i, s in enumerate(shots, 1):
        s.id = f"S{str(i).zfill(width)}"
    return shots, notes
