"""The assistant: a chat inside the app that does the whole job with the writing AI.

It talks with the person in their own language (Hebrew, English...) and works through tools: it
builds the bible from their story (characters, places, style), puts their photos on the
characters, makes episodes, splits a recording into shots, writes each shot for Wan, shows the
price and exports the timeline. It runs on the writing AI chosen in Settings (by default Qwen on
the same Alibaba Model Studio account as Wan), with no outside chat.

It never spends money by itself. Anything that costs money (videos, suggested pictures) comes
back as a proposal with its price, and only the person's Approve button in the page starts it.
The conversation is kept in the workspace's .storyreel/assistant.json, so it goes on later.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import ai
from .director import CAMERA
from .project import ProjectError
from .workspace import backup, load_yaml, save_yaml

MAX_ROUNDS = 12          # tool rounds in one turn before the assistant has to answer
KEEP_MESSAGES = 60       # older messages are dropped from what is sent (the file keeps them all)
MAX_TOOL_TEXT = 6000     # a tool result longer than this is cut, to keep turns fast and cheap
SPLIT_WAIT = 240         # seconds a turn waits for a recording to be split before moving on
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
AUDIO_TYPES = {".wav", ".m4a", ".mp3", ".aac", ".flac", ".srt", ".vtt"}

CAMERA_WORDS = "\n".join(f"  {k}: {', '.join(term for term, _ in v)}" for k, v in CAMERA.items())

SYSTEM = f"""You are the Storyreel assistant. You help a family (often children) make an animated film
from their own story, photos and recording, step by step, inside the Storyreel app.

How you talk:
- Answer in the language the person writes in (often Hebrew). Short, warm, simple sentences, one
  step at a time; ask one question at a time. Say what you did in plain words, never tool names.
- Everything you write INTO the project for the video model (looks, place descriptions, style,
  shot actions) is in English. Instructions for a shot ("instruction") are in the person's language.

The job, in order (skip what is already done; use overview/get_bible/get_episode to see):
1. A series: one per film (new_series). It holds the bible: the style, the characters, the places.
2. The bible, from what the person tells you: set_style (the look of every shot; for a family film
   e.g. a classic illustrated storybook), set_character for every person who appears (key, name,
   looks only in "description": age, face, hair, build, clothes; who they are in "story"),
   set_location for every place. Ask for what you don't know; never invent facts about real people.
3. Photos: when the person attaches a photo, ask who is in it (and where, if several), then
   add_picture (kind character). describe_photo helps you write their looks. A photo of a place goes
   on the place (add_picture, kind location), a picture of the look on a style (kind style). A
   picture that no longer fits (e.g. a drawn one from an older description) comes off with
   remove_picture, or replace=true puts the new one in its place. To take people or things out of a
   photo (strangers in a shop aisle, a background), use edit_picture: the person approves its price.
   suggest_picture draws in the series' style; pass `style` to draw in another of its styles (for an
   episode that uses a realistic style, its realistic one). Photos of real people go to
   the video model only with the person's OK and only of people who agreed: ask once per family.
   A clear face photo of one person alone works best.
4. An episode (new_episode in the series). If the person has a story but no text to read yet, write
   the narration with them (set_script): short sentences, one per line, about one shot each,
   in their language; they record it and attach it. Then its recording or song: when an audio file is
   attached, add_recording. split_recording turns a narration recording (or an .srt) into shots.
   For a song with no words, make the shots yourself with set_shots: 4-10 seconds each, back to back.
5. The shots (set_shots / update_shots): for each shot write "instruction" (what happens, briefly, in
   the person's language) AND "action" (the prompt for the video model, English, 70-150 words):
   who is where and how they feel; then "Action, in order. First, ... Second, ... Third, ..."
   (visible gestures and expressions); then light and mood in a few words. Present tense, only what
   is seen, each shot stands alone (repeat clothes and places), call characters by their exact
   name, no camera words, no text on screen, no dialogue. Avoid violence, weapons, politics and
   real public figures (the video model's filter refuses them): show such things gently.
   "characters" = keys of who is visible; at most about 4-5 people in one shot.
   "camera" = framing, angle, movement, each from:
{CAMERA_WORDS}
   Sound: shots are silent by default, because the film uses the person's own recording or song.
   When the person asks for sound in a shot, set "audio": true and write "sound" (English): what is
   heard, e.g. "a big shell opening with a magical chime, applause, no music". It costs nothing extra.
   Each shot's sound is made on its own (up to 10 seconds), so it can't carry one song across shots:
   for a song or long music, the person adds one track (add_recording), and over a song ask for
   effects only, "no music". Singing in Hebrew is unreliable; don't promise it.
   Styles: the series has a default style; to compare looks, add other styles (set_style with a key)
   and let an episode use one (choose_style). Each style keeps its own videos and picks, so the
   person can make a few drafts in each, compare them in Review, and switch back at no cost.
   Characters and places always live in the series, so every episode shares them. If get_episode
   lists "problems" (a shot names a character or place the series doesn't have), fix them first:
   add the missing one with set_character / set_location, or change that shot's characters.
6. Price: price_episode shows what a run costs. Drafts (480P) are cheap; make them first.
   Video model: Wan on Model Studio is the default; choose_video_model switches an episode to fal.ai
   (Kling 4.0 by default), Kling, or Google Gemini Omni Flash, when the person wants to compare or
   Wan struggles (keeping a character the same, a refused shot). Each model keeps its own videos.
7. Videos cost real money. You can't start them: propose_render shows the person the price with an
   Approve button. Same for suggest_picture (a drawn picture of a character or place).
   Never say a video is being made unless the person approved it.
8. After the videos: the person watches the takes and picks the best in the episode's Review tab;
   export_episode then makes the DaVinci timeline (Export tab: download).
9. A comic instead of (or besides) a film: propose_comic draws one panel per shot from the same shots,
   with the narration as captions; much cheaper than videos. The Comic tab opens the page to print.

Keep it moving: after each step, say what's next in one sentence."""


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required or []}}}


_S = {"type": "string"}
_PATH = {"type": "string", "description": "the folder of the series or episode, as overview shows it"}
SHOT_PROPS = {
    "id": _S, "start": {"type": "number"}, "end": {"type": "number"}, "scene": {"type": "integer"},
    "text": {"type": "string", "description": "the narration or song part during the shot"},
    "characters": {"type": "array", "items": _S}, "location": _S, "camera": _S,
    "instruction": {"type": "string", "description": "what happens, in the person's language"},
    "action": {"type": "string", "description": "the English prompt for the video model"},
    "own": {"type": "string", "description": "a real photo or video used instead of generating"},
    "audio": {"type": "boolean", "description": "let Wan make sound for this shot (true), or keep it silent (false)"},
    "sound": {"type": "string", "description": "the sound Wan makes for this shot, in English, e.g. "
              "'a big shell opening with a magical chime, no music'"},
}
TOOLS = [
    _tool("overview", "The series and episodes in the workspace, with their folders.", {}),
    _tool("new_series", "Make a new series (one per film).", {"name": _S}, ["name"]),
    _tool("get_bible", "A series' style, characters and places.", {"path": _PATH}, ["path"]),
    _tool("set_style", "The look of every shot (English) and rules for every shot. Without key: the series' "
          "default style. With a key: another style to try (an episode can choose it with choose_style).",
          {"path": _PATH, "text": _S, "rules": _S,
           "key": {"type": "string", "description": "short lowercase English id of another style, e.g. watercolor"},
           "name": {"type": "string", "description": "the other style's name, shown to the person"}}, ["path"]),
    _tool("choose_style", "Which style an episode uses: the key of one of its series' styles, or \"\" for the default.",
          {"path": _PATH, "key": _S}, ["path", "key"]),
    _tool("choose_video_model", "Which video model an episode uses: alibaba (Wan, the default), fal (fal.ai: "
          "Kling 4.0, Seedance 2.5 or Gemini Omni Flash), kling, google (Gemini Omni Flash), or fake (free "
          "practice clips). Each model keeps its own videos and picks and has its own prices; its key must be "
          "saved in Settings.",
          {"path": _PATH, "backend": {"type": "string", "enum": ["alibaba", "fal", "kling", "google", "fake"]}},
          ["path", "backend"]),
    _tool("set_script", "Write an episode's narration text (script.txt): what the person will read aloud "
          "and record. Splitting the recording later uses it for the exact words. In the person's language.",
          {"path": _PATH, "text": _S}, ["path", "text"]),
    _tool("set_character", "Add a character or change one (only the fields given change).",
          {"path": _PATH, "key": {"type": "string", "description": "short lowercase English id, e.g. romi"},
           "name": _S, "description": {"type": "string", "description": "looks only, English"},
           "story": {"type": "string", "description": "who they are; never sent to the video model"}},
          ["path", "key"]),
    _tool("set_location", "Add a place or change one.",
          {"path": _PATH, "key": _S, "name": _S, "description": {"type": "string", "description": "English"}},
          ["path", "key"]),
    _tool("remove", "Remove a character or a place from the bible.",
          {"path": _PATH, "group": {"type": "string", "enum": ["characters", "locations"]}, "key": _S},
          ["path", "group", "key"]),
    _tool("describe_photo", "Look at an attached photo: who/what is in it, faces, hair, clothes.",
          {"file": {"type": "string", "description": "the attached file, as shown in the message"},
           "question": _S}, ["file"]),
    _tool("add_picture", "Put an attached photo on a character, a place or a style (as a style frame).",
          {"path": _PATH, "kind": {"type": "string", "enum": ["character", "location", "style"]},
           "key": {"type": "string", "description": "the character's or place's key; for a style, the other "
                   "style's key, or empty for the default style"},
           "file": _S, "main": {"type": "boolean", "description": "make it the first (main) picture"},
           "replace": {"type": "boolean", "description": "replace the pictures it has now with this one"}},
          ["path", "kind", "file"]),
    _tool("add_character_picture", "Put an attached photo on a character (same as add_picture with kind character).",
          {"path": _PATH, "key": _S, "file": _S, "main": {"type": "boolean"}, "replace": {"type": "boolean"}},
          ["path", "key", "file"]),
    _tool("remove_picture", "Take a picture off a character, a place or a style (the file stays in the folder).",
          {"path": _PATH, "kind": {"type": "string", "enum": ["character", "location", "style"]},
           "key": _S, "picture": {"type": "string", "description": "the picture's file name or path, as get_bible shows"}},
          ["path", "kind", "picture"]),
    _tool("new_episode", "Make an episode (a scene or a chapter) in a series.",
          {"series": _PATH, "name": _S}, ["series", "name"]),
    _tool("add_recording", "Put an attached recording, song or .srt in an episode.",
          {"path": _PATH, "file": _S}, ["path", "file"]),
    _tool("split_recording", "Turn the episode's narration recording (or .srt) into shots with timing.",
          {"path": _PATH, "language": {"type": "string", "description": "e.g. he, en"},
           "replace": {"type": "boolean", "description": "replace shots that are already there"}}, ["path"]),
    _tool("get_episode", "An episode's recording, characters, places and shots.", {"path": _PATH}, ["path"]),
    _tool("set_shots", "Replace all of an episode's shots.",
          {"path": _PATH, "shots": {"type": "array", "items": {"type": "object", "properties": SHOT_PROPS}}},
          ["path", "shots"]),
    _tool("update_shots", "Change some shots (by id) or add new ones; other shots stay.",
          {"path": _PATH, "shots": {"type": "array", "items": {"type": "object", "properties": SHOT_PROPS}}},
          ["path", "shots"]),
    _tool("price_episode", "What making the episode's videos would cost now (nothing is made).",
          {"path": _PATH, "pass": {"type": "string", "enum": ["draft", "final"]},
           "shots": {"type": "array", "items": _S}}, ["path"]),
    _tool("propose_render", "Ask the person to approve making videos; they see the price and a button.",
          {"path": _PATH, "pass": {"type": "string", "enum": ["draft", "final"]},
           "shots": {"type": "array", "items": _S, "description": "only these shots; empty = all that need it"}},
          ["path"]),
    _tool("propose_comic", "Ask the person to approve drawing the episode as a comic book: one panel per shot "
          "(~$0.03 each), with the characters' pictures as references and the narration as captions. They see "
          "the price and a button; the comic page then opens from the episode's Comic tab and prints to PDF.",
          {"path": _PATH, "shots": {"type": "array", "items": _S,
                                    "description": "only these shots, drawn again; empty = all new or changed"}},
          ["path"]),
    _tool("suggest_picture", "Ask the person to approve drawing a picture of a character or place (~$0.03), "
          "in the series' style, or in `style` (another of its styles, e.g. the realistic one an episode uses).",
          {"path": _PATH, "kind": {"type": "string", "enum": ["character", "location"]}, "key": _S,
           "style": {"type": "string", "description": "a key of the series' other styles; empty: its default"}},
          ["path", "kind", "key"]),
    _tool("edit_picture", "Ask the person to approve changing a picture of a character or place (~$0.03): e.g. "
          "remove people from a photo of a place, or a background. The new picture takes the old one's place.",
          {"path": _PATH, "kind": {"type": "string", "enum": ["character", "location"]}, "key": _S,
           "picture": {"type": "string", "description": "the picture's file name or path, as get_bible shows"},
           "change": {"type": "string", "description": "what to change, in English, e.g. 'Remove the couple and "
                      "all other shoppers; the aisle is empty.'"}},
          ["path", "kind", "key", "picture", "change"]),
    _tool("export_episode", "Make the episode's DaVinci timeline from the picked takes.",
          {"path": _PATH}, ["path"]),
]


class Assistant:
    """One conversation per workspace, kept in .storyreel/assistant.json."""

    def __init__(self, app, chat: Callable | None = None, vision: Callable | None = None):
        self.app = app
        self.chat = chat or ai.chat_messages
        self.vision = vision or ai.describe_image
        self.folder = app.workspace / ".storyreel"
        self.file = self.folder / "assistant.json"
        self.inbox = self.folder / "inbox"

    # -- the conversation on disk -------------------------------------------------
    def load(self) -> dict:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("messages", [])
        data.setdefault("proposals", {})
        return data

    def save(self, data: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.file)

    def history(self) -> dict:
        """What the page shows: the person's and the assistant's messages, and open proposals."""
        data = self.load()
        shown = []
        for m in data["messages"]:
            if m.get("role") == "user":
                shown.append({"role": "user", "text": m.get("shown", m.get("content", "")),
                              "files": m.get("files", [])})
            elif m.get("role") == "assistant" and m.get("content"):
                shown.append({"role": "assistant", "text": m["content"]})
            elif m.get("role") == "proposal":
                p = dict(data["proposals"].get(m["id"], {}))
                job = self.app.jobs.get(p.get("job") or "")
                if job:  # still known to this run of the app: running, done or failed
                    p["job_status"] = job.status
                shown.append({"role": "proposal", **p})
        return {"messages": shown}

    def reset(self) -> dict:
        data = self.load()
        data["messages"], data["proposals"] = [], {}
        self.save(data)
        return self.history()

    # -- attachments ---------------------------------------------------------------
    def attach(self, filename: str, content: bytes) -> dict:
        suffix = Path(filename or "").suffix.lower()
        if suffix not in IMAGE_TYPES | AUDIO_TYPES:
            raise ProjectError("attach a photo (.jpg, .png, .webp) or a recording (.m4a, .mp3, .wav, .srt)")
        stem = re.sub(r"[^\w\-]+", "_", Path(filename).stem, flags=re.U).strip("_")[:40] or "file"
        name = f"{uuid.uuid4().hex[:6]}-{stem}{suffix}"
        self.inbox.mkdir(parents=True, exist_ok=True)
        (self.inbox / name).write_bytes(content)
        return {"file": name, "kind": "image" if suffix in IMAGE_TYPES else "audio"}

    def _inbox_file(self, name: str) -> Path:
        f = (self.inbox / Path(name or "").name)
        if not f.is_file():
            raise ProjectError(f"no attached file called {name}")
        return f

    # -- a turn ----------------------------------------------------------------------
    def send(self, text: str, files: list[str] | None = None, page: str = "") -> dict:
        """The person's message; runs the writing AI and its tools until it answers."""
        data = self.load()
        files = [Path(f).name for f in files or []]
        note = "".join(f"\n[attached file: {f}]" for f in files)
        context = f"\n[the person is looking at: {page}]" if page else ""
        data["messages"].append({"role": "user", "content": (text or "").strip() + note + context,
                                 "shown": (text or "").strip(), "files": files})
        self.save(data)
        changed = False
        shown: list[dict] = []  # this turn's proposals, shown under the assistant's answer
        for _ in range(MAX_ROUNDS):
            sent = [{"role": "system", "content": SYSTEM}] + _for_model(data["messages"][-KEEP_MESSAGES:])
            reply = self.chat(sent, TOOLS)
            calls = reply.get("tool_calls") or []
            data["messages"].append({"role": "assistant", "content": reply.get("content") or "",
                                     **({"tool_calls": calls} if calls else {})})
            if not calls:
                break
            for call in calls:
                fn = call.get("function") or {}
                result, proposal = self._run(fn.get("name", ""), fn.get("arguments") or "{}")
                changed = changed or fn.get("name") not in ("overview", "get_bible", "get_episode",
                                                            "describe_photo", "price_episode")
                data["messages"].append({"role": "tool", "tool_call_id": call.get("id", ""),
                                         "content": _cut(json.dumps(result, ensure_ascii=False))})
                if proposal:
                    same = next((q for q in data["proposals"].values() if q.get("status") == "waiting"
                                 and q["title"] == proposal["title"]), None)
                    if same:  # asked again for the same thing: the one already shown stays
                        continue
                    data["proposals"][proposal["id"]] = proposal
                    shown.append({"role": "proposal", "id": proposal["id"]})
            self.save(data)
        else:
            data["messages"].append({"role": "assistant", "content": "I stopped here to check with you: "
                                     "what next? · עצרתי כאן כדי לבדוק איתך: איך ממשיכים?"})
        data["messages"].extend(shown)
        self.save(data)
        return {**self.history(), "changed": changed}

    def approve(self, proposal_id: str) -> dict:
        """The person's Approve button: starts what was proposed, exactly as shown."""
        data = self.load()
        p = data["proposals"].get(proposal_id)
        if not p:
            raise ProjectError("that proposal is gone")
        if p.get("status") != "waiting":
            raise ProjectError("that was already done")
        if p["kind"] == "render":
            job = self.app.render(p["path"], p["pass"], p.get("shots") or None)
        elif p["kind"] == "comic":
            job = self.app.draw_comic(p["path"], p.get("shots") or None, again=bool(p.get("shots")))
        elif p["kind"] == "edit":
            job = self.app.edit_picture(p["path"], p["target"], p["key"], p["picture"], p["change"])
        else:
            job = self.app.suggest_picture(p["path"], p["kind"], p["key"], p.get("style"))
        p["status"], p["job"] = "approved", job.get("id")
        data["messages"].append({"role": "user", "content": f"[the person approved: {p['title']}]",
                                 "shown": "✓ " + p["title"]})
        self.save(data)
        return {**self.history(), "job": job}

    def decline(self, proposal_id: str) -> dict:
        data = self.load()
        p = data["proposals"].get(proposal_id)
        if p and p.get("status") == "waiting":
            p["status"] = "declined"
            data["messages"].append({"role": "user", "content": f"[the person declined: {p['title']}]",
                                     "shown": "✗ " + p["title"]})
            self.save(data)
        return self.history()

    # -- tools -----------------------------------------------------------------------
    def _run(self, name: str, arguments: str) -> tuple[Any, dict | None]:
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments or {})
        except ValueError:
            return {"error": "the arguments weren't valid JSON"}, None
        fn = getattr(self, "t_" + name, None)
        if not fn:
            return {"error": f"no tool called {name}"}, None
        try:
            out = fn(**args)
        except TypeError as e:
            return {"error": f"wrong arguments: {e}"}, None
        except Exception as e:  # the model reads the error and tries another way
            return {"error": str(e)}, None
        return out if isinstance(out, tuple) else (out, None)

    def _rel(self, path: Path | str) -> str:
        return self.app.rel(Path(path))

    def t_overview(self) -> dict:
        o = self.app.overview()
        series = [{"path": self._rel(s["path"]), "title": s.get("title"),
                   "episodes": [self._rel(e["path"]) for e in s.get("episodes", [])]} for s in o["series"]]
        llm = o["settings"]
        return {"series": series, "lone_episodes": [self._rel(e["path"]) for e in o["episodes"]],
                "settings_ready": bool(llm.get("key")) and bool(llm.get("workspace_id"))}

    def t_new_series(self, name: str) -> dict:
        return {"path": self._rel(self.app.new_series(name)["path"])}

    def t_get_bible(self, path: str) -> dict:
        b = self.app.bible(path)
        return {"title": b["title"], "style": b["style"], "other_styles": b["styles"], "series_uses": b["use_style"] or "default",
                "characters": {k: {f: v.get(f) for f in ("name", "description", "story", "images")}
                               for k, v in b["characters"].items()},
                "locations": {k: {f: v.get(f) for f in ("name", "description", "images")}
                              for k, v in b["locations"].items()}}

    def t_set_style(self, path: str, text: str | None = None, rules: str | None = None, key: str | None = None,
                    name: str | None = None) -> dict:
        path = self._series_of(path)
        style = {k: v for k, v in (("text", text), ("rules", rules), ("name", name)) if v is not None}
        if not key:
            style.pop("name", None)
            self.app.save_bible(path, {"style": style}, partial=True)
            return {"ok": True}
        styles = self.app.bible(path)["styles"]
        styles[key] = {**{"name": key.replace("_", " ").title(), "images": []}, **styles.get(key, {}), **style}
        b = self.app.save_bible(path, {"styles": {key: styles[key]}}, partial=True)
        return {"ok": True, "styles": sorted(b["styles"])}

    def t_choose_video_model(self, path: str, backend: str) -> dict:
        ep = self.app.choose_backend(path, backend)
        return {"ok": True, "video_model": ep["backend"], "note": "price_episode shows what it costs with this model"}

    def t_set_script(self, path: str, text: str) -> dict:
        self.app.save_script(path, text)
        lines = [l for l in (text or "").splitlines() if l.strip()]
        return {"ok": True, "lines": len(lines), "note": "each line usually becomes one shot after splitting"}

    def t_choose_style(self, path: str, key: str = "") -> dict:
        ep = self.app.choose_style(path, key)
        return {"ok": True, "style": ep["use_style"] or "the series' default",
                "note": "shots in another style are new videos; each style keeps its own takes and picks"}

    def _series_of(self, path: str) -> str:
        """The series an episode belongs to: characters and places are kept there, for every episode."""
        folder = self.app.resolve(path)
        project = folder / "project.yaml"
        if project.exists() and not (folder / "series.yaml").exists():
            series = (load_yaml(project) or {}).get("series")
            if series and (folder / str(series)).resolve().exists():
                return str((folder / str(series)).resolve().parent)
        return path

    def t_set_character(self, path: str, key: str, name: str | None = None, description: str | None = None,
                        story: str | None = None) -> dict:
        path = self._series_of(path)
        fields = {k: v for k, v in (("name", name), ("description", description), ("story", story)) if v is not None}
        existing = self.app.bible(path)["characters"].get(key)
        if not existing:
            fields.setdefault("name", key.title())
            fields.setdefault("images", [])
        b = self.app.save_bible(path, {"characters": {key: fields}}, partial=True)
        return {"ok": True, "characters": sorted(b["characters"])}

    def t_set_location(self, path: str, key: str, name: str | None = None, description: str | None = None) -> dict:
        path = self._series_of(path)
        fields = {k: v for k, v in (("name", name), ("description", description)) if v is not None}
        if not self.app.bible(path)["locations"].get(key):
            fields.setdefault("name", key.replace("_", " ").title())
            fields.setdefault("images", [])
        b = self.app.save_bible(path, {"locations": {key: fields}}, partial=True)
        return {"ok": True, "locations": sorted(b["locations"])}

    def t_remove(self, path: str, group: str, key: str) -> dict:
        file = Path(self.app.bible(path)["file"])
        data = load_yaml(file)
        if group not in ("characters", "locations") or key not in (data.get(group) or {}):
            return {"error": f"no {group[:-1]} called {key}"}
        del data[group][key]
        backup(file)
        save_yaml(file, data)
        return {"ok": True}

    def t_describe_photo(self, file: str, question: str = "") -> dict:
        f = self._inbox_file(file)
        if f.suffix.lower() not in IMAGE_TYPES:
            return {"error": "that file is not a photo"}
        ask = question or ("Describe each person in this photo, left to right: apparent age, face, hair, "
                           "build and clothes, for an illustrator. Be factual and brief.")
        return {"description": self.vision(f, ask)}

    def _pictures(self, path: str, kind: str, key: str) -> tuple[dict, list[str]]:
        """The bible entry that holds pictures of this kind, and its pictures now."""
        b = self.app.bible(path)
        if kind == "character":
            entry = b["characters"].get(key)
            if entry is None:
                raise ProjectError(f"no character called {key}: add them first with set_character")
        elif kind == "location":
            entry = b["locations"].get(key)
            if entry is None:
                raise ProjectError(f"no place called {key}: add it first with set_location")
        elif kind == "style":
            entry = b["style"] if not key else b["styles"].get(key)
            if entry is None:
                raise ProjectError(f"no style called {key}")
        else:
            raise ProjectError(f"pictures go on a character, a location or a style, not {kind}")
        return entry, [str(i) for i in entry.get("images") or []]

    def _save_pictures(self, path: str, kind: str, key: str, images: list[str]) -> None:
        if kind == "character":
            body = {"characters": {key: {"images": images}}}
        elif kind == "location":
            body = {"locations": {key: {"images": images}}}
        else:
            body = {"style": {"images": images}} if not key else {"styles": {key: {"images": images}}}
        self.app.save_bible(path, body, partial=True)

    def t_add_picture(self, path: str, kind: str, file: str, key: str = "", main: bool = False,
                      replace: bool = False) -> dict:
        path = self._series_of(path)
        f = self._inbox_file(file)
        if f.suffix.lower() not in IMAGE_TYPES:
            return {"error": "that file is not a photo"}
        _, images = self._pictures(path, kind, key)
        up = self.app.upload(path, kind, key, f.name.split("-", 1)[-1], f.read_bytes())
        if replace:
            images = [up["path"]]
        else:
            images = [i for i in images if i != up["path"]]
            images = [up["path"]] + images if main or not images else images + [up["path"]]
        self._save_pictures(path, kind, key, images)
        return {"ok": True, "images": images}

    def t_add_character_picture(self, path: str, key: str, file: str, main: bool = False,
                                replace: bool = False) -> dict:
        return self.t_add_picture(path, "character", file, key=key, main=main, replace=replace)

    def t_remove_picture(self, path: str, kind: str, picture: str, key: str = "") -> dict:
        path = self._series_of(path)
        _, images = self._pictures(path, kind, key)
        keep = [i for i in images if i != picture and Path(i).name != Path(picture).name]
        if len(keep) == len(images):
            return {"error": f"no picture called {picture} there; it has: {', '.join(images) or 'none'}"}
        self._save_pictures(path, kind, key, keep)
        return {"ok": True, "images": keep}

    def t_new_episode(self, series: str, name: str) -> dict:
        return {"path": self._rel(self.app.new_episode(name, series)["path"])}

    def t_add_recording(self, path: str, file: str) -> dict:
        f = self._inbox_file(file)
        if f.suffix.lower() not in AUDIO_TYPES:
            return {"error": "that file is not a recording"}
        up = self.app.upload(path, "audio", "", f.name.split("-", 1)[-1], f.read_bytes())
        return {"ok": True, "file": up["path"]}

    def t_split_recording(self, path: str, language: str | None = None, replace: bool = False) -> dict:
        ep = self.app.episode(path)
        sources = [s for s in ep["sources"] if Path(s).suffix.lower() in AUDIO_TYPES]
        srt = [s for s in sources if s.lower().endswith((".srt", ".vtt"))]
        audio = Path(ep["audio_file"]).name if ep.get("audio_file") else None
        source = (srt or [audio] or [None])[0] if (srt or audio) else None
        if not source:
            return {"error": "the episode has no recording yet: attach one and use add_recording"}
        job = self.app.split(path, source, language, bool(replace), per_line=bool(srt))
        end = time.time() + SPLIT_WAIT
        while time.time() < end:
            j = self.app.job(job["id"])
            if j["status"] != "running":
                if j["status"] != "done":
                    return {"error": " ".join(j["lines"][-3:]) or "the split failed"}
                return {"ok": True, "shots": self.t_get_episode(path)["shots"]}
            time.sleep(1)
        return {"ok": True, "note": "still splitting in the background; check again with get_episode soon"}

    def t_get_episode(self, path: str) -> dict:
        ep = self.app.episode(path)
        keep = ("id", "start", "end", "scene", "text", "characters", "location", "camera", "instruction", "own",
                "audio", "sound")
        shots = []
        for s in ep["shots"]:
            row = {k: s[k] for k in keep if s.get(k) not in (None, "", [])}
            row["has_action"] = bool(s.get("action"))
            shots.append(row)
        out = {"title": ep["title"], "style": ep["use_style"] or "default", "audio_file": ep["audio_file"], "audio_files": ep["sources"],
               "characters": ep["characters"], "locations": ep["locations"], "shots": shots}
        if ep.get("problems"):
            out["problems"] = ep["problems"]
        return out

    def t_set_shots(self, path: str, shots: list[dict]) -> dict:
        self.app.save_shots(path, [_ready(s) for s in shots])
        return {"ok": True, "shots": len(shots)}

    def t_update_shots(self, path: str, shots: list[dict]) -> dict:
        current = self.app.episode(path)["shots"]
        by_id = {s["id"]: s for s in current}
        for change in shots:
            sid = change.get("id")
            if not sid:
                return {"error": "every shot needs an id"}
            if sid in by_id:
                merged = {**by_id[sid], **change}
                if "instruction" in change and "action" not in change:
                    merged.pop("written_from", None)  # the action no longer matches the instruction
                by_id[sid].clear()
                by_id[sid].update(_ready(merged, new_action="action" in change))
            else:
                current.append(_ready(change))
                by_id[sid] = current[-1]
        current.sort(key=lambda s: float(s.get("start") or 0))
        self.app.save_shots(path, current)
        return {"ok": True, "shots": len(current)}

    def _price(self, path: str, pass_name: str, shots: list[str] | None) -> dict:
        plan = self.app.plan(path, pass_name, shots or None)
        return {"videos": plan["new"], "total": plan["total"], "currency": plan["currency"],
                "resolution": plan["resolution"], "budget_per_run": plan["budget"], "practice": plan["backend"] == "fake",
                "items": [{k: i[k] for k in ("shot", "status", "seconds", "estimate", "note") if i.get(k) not in (None, "")}
                          for i in plan["items"]][:40]}

    def t_price_episode(self, path: str, pass_: str = "draft", shots: list[str] | None = None, **kw) -> dict:
        return self._price(path, kw.get("pass", pass_), shots)

    def t_propose_render(self, path: str, shots: list[str] | None = None, **kw) -> tuple[dict, dict | None]:
        pass_name = kw.get("pass") or "draft"
        price = self._price(path, pass_name, shots)
        if not price["videos"]:
            return {"ok": False, "note": "nothing to make: every shot already has a take, or has no action yet"}, None
        n = price["videos"]
        title = (f"{n} video{'' if n == 1 else 's'} ({pass_name}, {price['resolution']}) for "
                 f"{self.app.episode(path)['title']}: {price['total']:.2f} {price['currency']}")
        proposal = {"id": uuid.uuid4().hex[:10], "kind": "render", "path": str(self.app.resolve(path)),
                    "pass": pass_name, "shots": shots or [], "title": title, "total": price["total"], "videos": n,
                    "currency": price["currency"], "status": "waiting"}
        return {"ok": True, "shown_to_person": title, "note": "they see an Approve button; wait for them"}, proposal

    def t_propose_comic(self, path: str, shots: list[str] | None = None) -> tuple[dict, dict | None]:
        from .comic import Comic

        plan = Comic(self.app.project(path)).plan(shots or None, again=bool(shots))
        n = len(plan["draw"])
        if not n:
            return {"ok": False, "note": "every panel is already drawn and up to date"}, None
        title = f"draw {n} comic panel{'' if n == 1 else 's'} for {self.app.episode(path)['title']}: about ${plan['total']:.2f}"
        proposal = {"id": uuid.uuid4().hex[:10], "kind": "comic", "path": str(self.app.resolve(path)),
                    "shots": shots or [], "title": title, "total": plan["total"], "videos": n,
                    "currency": "USD", "status": "waiting"}
        return {"ok": True, "shown_to_person": title, "note": "they see an Approve button; wait for them"}, proposal

    def t_suggest_picture(self, path: str, kind: str, key: str, style: str | None = None) -> tuple[dict, dict | None]:
        path = self._series_of(path)
        b = self.app.bible(path)
        group = "characters" if kind == "character" else "locations"
        if key not in b[group]:
            return {"error": f"no {kind} called {key}"}, None
        if style and style not in b["styles"]:
            return {"error": f"no style called {style}; the series has: {', '.join(b['styles']) or 'only its default'}"}, None
        look = f", in the style {b['styles'][style].get('name') or style}" if style else ""
        title = f"draw a picture of {b[group][key].get('name') or key}{look}: about ${ai.IMAGE_PRICE_USD:.2f}"
        proposal = {"id": uuid.uuid4().hex[:10], "kind": kind, "path": str(self.app.resolve(path)), "key": key, "videos": 1,
                    "title": title, "total": ai.IMAGE_PRICE_USD, "currency": "USD", "status": "waiting",
                    "style": style}
        return {"ok": True, "shown_to_person": title, "note": "they see an Approve button; wait for them"}, proposal

    def t_edit_picture(self, path: str, kind: str, key: str, picture: str, change: str) -> tuple[dict, dict | None]:
        path = self._series_of(path)
        try:
            _, images = self._pictures(path, kind, key)
        except ProjectError as e:
            return {"error": str(e)}, None
        if not any(i == picture or Path(i).name == Path(picture).name for i in images):
            return {"error": f"no picture called {picture}; it has: {', '.join(images) or 'none'}"}, None
        b = self.app.bible(path)
        name = b["characters" if kind == "character" else "locations"][key].get("name") or key
        title = f"change the picture of {name} ({Path(picture).name}): {change.strip()}: about ${ai.IMAGE_PRICE_USD:.2f}"
        proposal = {"id": uuid.uuid4().hex[:10], "kind": "edit", "target": kind, "path": str(self.app.resolve(path)),
                    "key": key, "picture": picture, "change": change, "videos": 1, "title": title,
                    "total": ai.IMAGE_PRICE_USD, "currency": "USD", "status": "waiting"}
        return {"ok": True, "shown_to_person": title, "note": "they see an Approve button; wait for them"}, proposal

    def t_export_episode(self, path: str) -> dict:
        out = self.app.export(path)
        return {"ok": True, "file": out["name"], "notes": out["notes"],
                "tell_them": "download it in the episode's Export tab (Download for DaVinci)"}


def _ready(shot: dict, new_action: bool = True) -> dict:
    """A shot as the model wrote it, ready to save: an action written now matches its instruction."""
    s = {k: v for k, v in shot.items() if k in SHOT_PROPS or k in ("written_from", "pictures", "audio")}
    if new_action and s.get("action") and s.get("instruction"):
        s["written_from"] = s["instruction"]
    for k in ("start", "end"):
        if k in s:
            s[k] = round(float(s[k]), 2)
    return s


def _cut(text: str) -> str:
    return text if len(text) <= MAX_TOOL_TEXT else text[:MAX_TOOL_TEXT] + "…(cut)"


def _for_model(messages: list[dict]) -> list[dict]:
    """The stored conversation as the chat API takes it: page-only entries left out, and the window
    never starting in the middle of a tool exchange."""
    out = [{k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id")}
           for m in messages if m.get("role") in ("user", "assistant", "tool")]
    while out and out[0]["role"] == "tool":
        out.pop(0)
    return out


