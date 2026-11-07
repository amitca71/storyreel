"""Fills in each shot's action and camera with an LLM that sees the whole film at once.

Works with any OpenAI-compatible chat endpoint (OpenAI, Qwen on Model Studio, ...).
Because every shot is written in one call, with the bible and the full narration,
the descriptions stay consistent from shot to shot.
"""

from __future__ import annotations

import json
import os
import re

import requests

from .project import Project, ProjectError

# The camera choices in the app's dropdowns; the writing AI picks from the same words, so its
# choices show up there. A shot's camera is "framing, angle, movement" (any of them may be left out).
CAMERA = {
    "framing": [
        ("extreme close-up", "an eye, a hand, a detail"),
        ("close-up", "a face fills the screen"),
        ("medium close-up", "head and shoulders"),
        ("medium shot", "from the waist up"),
        ("medium-wide shot", "from the knees up, room around them"),
        ("wide shot", "whole people and the place around them"),
        ("extreme wide shot", "the place, people small in it"),
        ("over-the-shoulder shot", "past one person, at the other"),
    ],
    "angle": [
        ("eye level", "neutral"),
        ("low angle", "looking up: the person looks strong"),
        ("high angle", "looking down: the person looks small"),
        ("top-down view", "straight down from above"),
        ("dutch angle", "tilted: unease"),
    ],
    "movement": [
        ("static", "the camera doesn't move: most reliable"),
        ("slow push-in", "moves closer: tension, emphasis"),
        ("slow pull-out", "moves away: reveals the place"),
        ("slow pan left", "turns left"),
        ("slow pan right", "turns right"),
        ("slow tilt up", "looks up"),
        ("slow tilt down", "looks down"),
        ("tracking shot", "follows someone moving"),
        ("handheld", "slightly shaky, documentary feel"),
    ],
}
# How the AI writes a shot's action: a director's description for the video model, in beats.
ACTION_RULE = (
    '- "action": a director\'s description of the shot for the video model, in English, present\n'
    '  tense, 70-150 words. First who is where (foreground, background), their state and emotion;\n'
    '  then "Action, in order. First, ... Second, ... Third, ..." with concrete gestures, facial\n'
    '  expressions and props, fitting the shot\'s length; then what anyone in the background does;\n'
    '  and the light and mood of this moment. Call the cast by their names. Describe only this shot\n'
    '  (the model sees no other). No dialogue, no on-screen text, no camera words.\n'
)
CAMERA_RULE = (
    '- "camera": framing, angle and movement, comma-separated, in that order, each from these lists:\n'
    + "".join(f"  {k}: {', '.join(term for term, _ in v)}\n" for k, v in CAMERA.items())
    + '  e.g. "medium shot, eye level, static" or "close-up, low angle, slow push-in".\n'
)

SYSTEM = """You are the storyboard director of a short adult-animation film.
You turn narration into shot descriptions for an image-to-video model that has no
memory between shots, so every description must stand on its own.

Rules:
{action}{camera}- "characters": keys from the cast list who are visible. [] if nobody is visible.
- "location": a key from the location list, or null.
- "scene": an integer; increase it when the place or time changes.
- Keep continuity: clothes, props, lighting and positions carry over within a scene.
- The narration can be in any language; write the descriptions in English.
- A shot may have an "instruction" from the film's director, in any language. It says what
  must be on screen: follow it closely and turn it into the English action.
Reply with JSON only: {"shots": [{"id": ..., "scene": ..., "characters": [...],
"location": ..., "action": ..., "camera": ...}, ...]} covering every shot given.""".replace("{camera}", CAMERA_RULE).replace("{action}", ACTION_RULE)


def _bible(project: Project) -> str:
    cfg = project.config
    def entry(k: str, v: dict) -> str:
        line = f"- {k}: {v.get('name') or k}. Looks: {(v.get('description') or '').strip()}"
        story = " ".join((v.get("story") or "").split())
        return f"{line} Story: {story}" if story else line

    # `story` (who the character is) is for the writer only; Wan only ever sees `description`.
    cast = "\n".join(entry(k, v) for k, v in cfg["characters"].items()) or "- (none defined)"
    locs = "\n".join(
        f"- {k}: {v.get('description') or v.get('name') or ''}".strip() for k, v in cfg["locations"].items()
    ) or "- (none defined)"
    return f"Film: {cfg['title']}\nStyle: {cfg['style'].get('text') or ''}\n\nCast:\n{cast}\n\nLocations:\n{locs}"


def _shots_payload(project: Project) -> str:
    rows = []
    for s in project.shots:
        rows.append({
            "id": s.id, "seconds": s.duration, "narration": s.text, "scene": s.scene,
            "characters": s.characters, "location": s.location, "action": s.action,
            "camera": s.camera, "notes": s.notes, **({"instruction": s.instruction} if s.instruction else {}),
        })
    return json.dumps(rows, ensure_ascii=False, indent=1)


def _parse(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ProjectError(f"the model did not return JSON: {text[:300]}")
    return json.loads(m.group(0)).get("shots", [])


def llm_target(project: Project) -> tuple[str, str, str]:
    """(chat completions URL, API key, model) for the prompt-writing AI.

    The writing AI chosen in the app's Settings wins; otherwise the project's `llm`
    section; and with neither, Qwen on the same Model Studio account as Wan."""
    from . import ai

    llm = project.config["llm"]
    if os.environ.get("STORYREEL_LLM_PROVIDER") or not llm.get("model"):
        return ai.llm_target()
    key = os.environ.get(llm.get("api_key_env") or "OPENAI_API_KEY", "")
    if not key:
        raise ProjectError(f"set the {llm.get('api_key_env')} environment variable, or run `storyreel setup`")
    wan = project.config["wan"]
    base_url = llm["base_url"]
    if "{workspace_id}" in base_url or "{region}" in base_url:
        workspace = wan.get("workspace_id") or os.environ.get("WAN_WORKSPACE_ID", "")
        if not workspace:
            raise ProjectError("no workspace ID: run `storyreel setup` (it's also used for the prompt-writing AI)")
        base_url = base_url.replace("{workspace_id}", workspace).replace("{region}", wan.get("region", ""))
    return base_url.rstrip("/") + "/chat/completions", key, llm["model"]


def _chat(project: Project, system: str, user: str) -> str:
    url, key, model = llm_target(project)
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        timeout=300,
    )
    if r.status_code >= 400:
        raise ProjectError(f"LLM call failed: HTTP {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def write_prompts(project: Project, shot_ids: list[str] | None = None, again: bool = False,
                  log=None) -> list[str]:
    """Writes Wan's prompt (`action`) from each shot's instruction.

    Without `again`, only shots whose instruction has no prompt yet, or changed since its prompt
    was written. With `again` (the app's Generate button), the named shots are written anew, from
    their instruction or, without one, from the narration. The whole film goes along as context."""
    wanted = set(shot_ids) if shot_ids else None
    targets = [s for s in project.shots if (wanted is None or s.id in wanted)
               and (s.needs_prompt or (again and wanted is not None))]
    if not targets:
        return []
    ids = [s.id for s in targets]
    if log:
        log(f"Writing Wan's prompt for {', '.join(ids)} from your instructions…")
    user = (f"{_bible(project)}\n\nShots of the film (for context):\n{_shots_payload(project)}\n\n"
            f"Write \"action\" and \"camera\" for these shots only: {', '.join(ids)}. Follow each one's "
            "instruction where it has one. Reply with JSON for those shots only.")
    rows = {str(row.get("id")): row for row in _parse(_chat(project, SYSTEM, user))}
    chars, locs = project.config["characters"], project.config["locations"]
    for shot in targets:
        row = rows.get(shot.id)
        if not row or not (row.get("action") or "").strip():
            raise ProjectError(f"the writing AI didn't write a prompt for {shot.id}; try again")
        shot.action = row["action"].strip()
        shot.written_from = shot.instruction or None
        if not shot.camera:
            shot.camera = (row.get("camera") or "").strip()
        if not shot.characters:
            shot.characters = [c for c in row.get("characters") or [] if c in chars]
        if not shot.location and row.get("location") in locs:
            shot.location = row["location"]
    project.save_shots()
    return ids


def direct(project: Project, overwrite: bool = False, shot_ids: list[str] | None = None) -> list[str]:
    user = (
        f"{_bible(project)}\n\nShots (fields already filled are the director's choices; keep them unless they "
        f"contradict the narration):\n{_shots_payload(project)}"
    )
    rows = {str(row.get("id")): row for row in _parse(_chat(project, SYSTEM, user))}

    wanted = set(shot_ids) if shot_ids else None
    chars, locs = project.config["characters"], project.config["locations"]
    changed = []
    for shot in project.shots:
        row = rows.get(shot.id)
        if not row or (wanted and shot.id not in wanted):
            continue
        before = shot.to_dict()
        if overwrite or not shot.action:
            shot.action = (row.get("action") or "").strip()
            if shot.instruction:
                shot.written_from = shot.instruction
        if overwrite or not shot.camera:
            shot.camera = (row.get("camera") or "").strip()
        if overwrite or not shot.characters:
            shot.characters = [c for c in row.get("characters") or [] if c in chars]
        if overwrite or not shot.location:
            loc = row.get("location")
            shot.location = loc if loc in locs else None
        if (overwrite or shot.scene in (None, 1)) and isinstance(row.get("scene"), int):
            shot.scene = row["scene"]
        if shot.to_dict() != before:
            changed.append(shot.id)
    project.save_shots()
    return changed


SCENE_SYSTEM = """You are the director of an adult animated series. The user describes a
situation, often in Hebrew. You turn it into shots for an image-to-video model that has
no memory, so each shot must stand on its own. The series' visual style and the
characters' looks are added automatically, so don't repeat them: describe only what
happens in this shot.

For each shot return:
- "characters": keys from the cast list who are visible ([] if none). Use only listed keys.
- "location": a key from the location list, or null if none fits (then describe the place
  briefly at the start of "action").
{action}{camera}Keep continuity between the shots: clothes, props, positions and lighting carry over.
Reply with JSON only: {"shots": [{"characters": [...], "location": ..., "action": ..., "camera": ...}]}
with exactly the number of shots asked for.""".replace("{camera}", CAMERA_RULE).replace("{action}", ACTION_RULE)


def write_shots(project: Project, situation: str, count: int = 1, characters: list[str] | None = None) -> list[dict]:
    """Asks the AI to turn a free-text situation into `count` shots that fit the series bible."""
    chars, locs = project.config["characters"], project.config["locations"]
    recent = [
        {"characters": s.characters, "location": s.location, "action": s.action}
        for s in project.shots[-3:] if s.action
    ]
    parts = [_bible(project), f"\nSituation: {situation.strip()}", f"Number of shots: {count}"]
    if characters:
        parts.append(f"These characters must appear: {', '.join(characters)}")
    if recent:
        parts.append("Previous shots, for continuity:\n" + json.dumps(recent, ensure_ascii=False))
    rows = _parse(_chat(project, SCENE_SYSTEM, "\n".join(parts)))
    if not rows:
        raise ProjectError("the AI returned no shots; try describing the situation in more detail")
    out = []
    for row in rows[:count]:
        cast = [c for c in row.get("characters") or [] if c in chars]
        for c in characters or []:
            if c not in cast:
                cast.append(c)
        loc = row.get("location")
        out.append({
            "characters": cast,
            "location": loc if loc in locs else None,
            "action": (row.get("action") or "").strip(),
            "camera": (row.get("camera") or "").strip(),
        })
    return out
