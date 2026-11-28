"""Comics mode: an episode as a comic book instead of a film.

Each shot becomes one drawn panel, made by the picture AI (Wan's image model on Model Studio) from the
shot's action, with the characters' main pictures, the place's picture and the style frames as
references, so the cast stays the same from panel to panel. The narration of the shot is its caption;
Storyreel sets the captions itself (image models write Hebrew badly), in a page that prints to PDF.

Panels live in <episode>/comic/panels/, one per shot, with comic/panels.json remembering what each
was drawn from: a shot whose text, cast or pictures changed is drawn again, the others are kept.
A panel costs about ai.IMAGE_PRICE_USD; nothing is drawn without a yes (the app's button, or
`storyreel comic` asking first).
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ai
from .project import Project, ProjectError, Shot
from .prompts import character_pictures

COMIC_DIR = "comic"
PANELS_PER_PAGE = 6
MAX_REFERENCES = 4  # the image model takes up to four pictures

PANEL_LEAD = ("A single comic-book panel. The reference pictures show the characters and the look: keep "
              "each character's face, hair, build and clothes exactly as in their picture, and draw in the "
              "same style. ")
NO_TEXT = ", speech bubble, speech balloon, caption box, lettering, sound effect words, panel border text"


def panel_refs(project: Project, shot: Shot) -> list[Path]:
    """The pictures that go with a panel: each character's main picture first, then the place's,
    then the style frames, at most MAX_REFERENCES."""
    cfg, out = project.config, []
    for key in shot.characters:
        out += character_pictures(project, shot, key)[:1]
    location = cfg["locations"].get(shot.location) or {} if shot.location else {}
    out += list(location.get("images") or [])[:1]
    out += list(location["style_images"] if "style_images" in location else cfg["style"].get("images") or [])
    paths, seen = [], set()
    for rel in out:
        p = project.path(str(rel))
        if p.is_file() and p not in seen:
            seen.add(p)
            paths.append(p)
    return paths[:MAX_REFERENCES]


def panel_prompt(project: Project, shot: Shot) -> str:
    cfg = project.config
    parts = [PANEL_LEAD + ai.drawing_style(cfg["style"].get("text") or "")]
    for key in shot.characters:
        c = cfg["characters"][key]
        parts.append(f"{c.get('name') or key}: {(c.get('description') or '').strip()}")
    if shot.location:
        place = cfg["locations"][shot.location]
        parts.append(f"Place: {(place.get('name') or shot.location)}: {(place.get('description') or '').strip()}")
    what = (shot.action or shot.instruction or shot.text or "").strip()
    parts.append(f"The moment shown: {what}")
    if shot.camera:
        parts.append(f"Framing: {shot.camera}.")
    parts.append("One frozen moment with clear, expressive poses. No words or letters anywhere in the picture.")
    return "\n".join(p for p in parts if p.strip())


def panel_key(prompt: str, refs: list[Path]) -> str:
    """What a panel was drawn from: its prompt and its pictures (a changed picture draws it again)."""
    data = {"prompt": prompt, "refs": [(p.name, p.stat().st_size, int(p.stat().st_mtime)) for p in refs]}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


class Comic:
    def __init__(self, project: Project):
        self.project = project
        self.folder = project.root / COMIC_DIR
        self.state_file = self.folder / "panels.json"
        self._lock = threading.Lock()

    def state(self) -> dict:
        if self.state_file.exists():
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        return {}

    def _save(self, state: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")

    def shots(self) -> list[Shot]:
        """The shots that get a panel: all but those that use a real photo or video of their own."""
        return [s for s in self.project.shots if not s.own]

    def panel_file(self, shot: Shot) -> Path:
        return self.folder / "panels" / f"{shot.id}.png"

    def plan(self, shot_ids: list[str] | None = None, again: bool = False) -> dict:
        """Which panels would be drawn now (new, changed, or asked for again) and what it costs."""
        state, todo, kept = self.state(), [], []
        for s in self.shots():
            if shot_ids and s.id not in shot_ids:
                continue
            prompt, refs = panel_prompt(self.project, s), panel_refs(self.project, s)
            done = state.get(s.id)
            if (again or not done or done.get("key") != panel_key(prompt, refs)
                    or not self.panel_file(s).exists()):
                todo.append(s.id)
            else:
                kept.append(s.id)
        return {"draw": todo, "kept": kept, "panels": len(self.shots()), "price_each": ai.IMAGE_PRICE_USD,
                "total": round(len(todo) * ai.IMAGE_PRICE_USD, 2), "currency": "USD"}

    def draw(self, shot_ids: list[str] | None = None, again: bool = False, log=print, workers: int = 3) -> dict:
        """Draws the panels the plan names; each one is saved as soon as it's done."""
        todo = self.plan(shot_ids, again)["draw"]
        by_id = {s.id: s for s in self.shots()}
        landscape = (self.project.config.get("ratio") or "16:9") not in ("9:16", "3:4", "4:5")
        negative = ai.picture_negative(self.project.config["style"].get("text") or "") + NO_TEXT
        made, failed = [], []

        def one(sid: str) -> None:
            shot = by_id[sid]
            prompt, refs = panel_prompt(self.project, shot), panel_refs(self.project, shot)
            try:
                ai.generate_picture(prompt, self.panel_file(shot), portrait=not landscape, references=refs,
                                    negative=negative)
            except Exception as e:  # one refused panel doesn't stop the others
                failed.append(sid)
                log(f"{sid}: {e}")
                return
            with self._lock:
                state = self.state()
                state[sid] = {"key": panel_key(prompt, refs), "file": f"{COMIC_DIR}/panels/{sid}.png"}
                self._save(state)
            made.append(sid)
            log(f"{sid}: drawn ({len(made)}/{len(todo)})")

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(one, todo))
        if made:
            self.build_page()
        return {"made": sorted(made), "failed": sorted(failed),
                "spent": round(len(made) * ai.IMAGE_PRICE_USD, 2), "currency": "USD"}

    def build_page(self) -> Path:
        """comic/comic.html: the pages, the panels in shot order with their narration as captions,
        pictures inside the file so it opens and prints anywhere (Print › Save as PDF)."""
        cfg = self.project.config
        title = cfg.get("title") or self.project.root.name
        panels = []
        for s in self.shots():
            f = self.panel_file(s)
            if f.exists():
                panels.append((s, _jpeg_data(f)))
        if not panels:
            raise ProjectError("no panels yet: draw them first")
        pages = [panels[i:i + PANELS_PER_PAGE] for i in range(0, len(panels), PANELS_PER_PAGE)]
        body = "\n".join(
            '<section class="page">' + "".join(
                f'<figure><img src="{data}" alt="{html.escape(s.id)}">'
                + (f'<figcaption dir="auto">{html.escape(s.text.strip())}</figcaption>' if s.text.strip() else "")
                + "</figure>" for s, data in page) + "</section>" for page in pages)
        page = f"""<!DOCTYPE html>
<html lang="he" dir="auto"><head><meta charset="utf-8"><title>{html.escape(str(title))}</title>
<style>
  @page {{ size: A4; margin: 12mm; }}
  body {{ margin: 0; background: #ddd; font-family: "Comic Sans MS", "Arial Hebrew", Arial, sans-serif; }}
  h1 {{ text-align: center; font-size: 34px; margin: 24px 0 8px; }}
  .page {{ background: #fff; width: 186mm; min-height: 273mm; margin: 12px auto; padding: 0;
          display: grid; grid-template-columns: 1fr 1fr; gap: 5mm; align-content: start;
          break-after: page; page-break-after: always; }}
  figure {{ margin: 0; border: 2.5px solid #111; background: #fff; display: flex; flex-direction: column; }}
  img {{ width: 100%; display: block; }}
  figcaption {{ border-top: 2.5px solid #111; background: #fff8dc; padding: 6px 9px; font-size: 13px;
               line-height: 1.35; unicode-bidi: plaintext; }}
  @media print {{ body {{ background: #fff; }} .page {{ margin: 0 auto; }} h1 {{ margin-top: 0; }} }}
</style></head><body>
<h1 dir="auto">{html.escape(str(title))}</h1>
{body}
</body></html>
"""
        out = self.folder / "comic.html"
        self.folder.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding="utf-8")
        return out


def _jpeg_data(path: Path, width: int = 1100) -> str:
    """A panel as a compact JPEG inside the page (a whole comic stays a few MB)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "p.jpg"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-vf",
                        f"scale='min({width},iw)':-2", "-q:v", "4", "-frames:v", "1", str(out)],
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()
