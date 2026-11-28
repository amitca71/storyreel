"""Comics mode: a drawn panel per shot, the cast as references, the narration as captions."""

import time
from pathlib import Path

import pytest
import yaml

from tests.conftest import make_image
from storyreel import ai
from storyreel.comic import Comic, panel_prompt, panel_refs
from storyreel.project import Project


@pytest.fixture
def drawn(monkeypatch):
    made = []

    def fake(prompt, dest, portrait=True, references=None, negative=None, **kw):
        made.append({"prompt": prompt, "refs": [Path(r).name for r in references or []],
                     "negative": negative, "portrait": portrait})
        make_image(Path(dest), "purple")
        return Path(dest)

    monkeypatch.setattr(ai, "generate_picture", fake)
    return made


def with_text(project_dir):
    shots = yaml.safe_load((project_dir / "shots.yaml").read_text())
    shots["shots"][0]["text"] = "קציצו וכנרת נוסעים באוטובוס."
    shots["shots"][1]["own"] = "refs/key.png"  # a real photo of its own: no panel
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(shots, allow_unicode=True))
    return Project(project_dir)


def test_a_panel_is_drawn_from_the_shot_with_the_cast_as_references(project_dir):
    p = Project(project_dir)
    shot = p.shots[0]
    assert [r.name for r in panel_refs(p, shot)] == ["me.png", "style.png"]  # character first, then style
    prompt = panel_prompt(p, shot)
    assert prompt.startswith("A single comic-book panel.") and "Me: Curly hair." in prompt
    assert "Night street." in prompt and "The moment shown: walks" in prompt and "No words or letters" in prompt


def test_draw_plan_redraw_and_page(project_dir, drawn):
    p = with_text(project_dir)
    comic = Comic(p)
    plan = comic.plan()
    assert plan["draw"] == ["S01", "S03"] and plan["panels"] == 2  # S02 uses its own photo
    assert plan["total"] == pytest.approx(2 * ai.IMAGE_PRICE_USD)
    out = comic.draw(log=lambda m: None)
    assert out["made"] == ["S01", "S03"] and not out["failed"]
    assert "speech bubble" in drawn[-1]["negative"] and drawn[-1]["portrait"] is False  # 16:9 → landscape
    assert comic.plan()["draw"] == []  # nothing changed: nothing to pay for
    shots = yaml.safe_load((project_dir / "shots.yaml").read_text())
    shots["shots"][2]["action"] = "the door slams"
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(shots, allow_unicode=True))
    assert Comic(Project(project_dir)).plan()["draw"] == ["S03"]  # only the changed shot
    page = (project_dir / "comic/comic.html").read_text(encoding="utf-8")
    assert page.count("<figure>") == 2 and "data:image/jpeg;base64," in page
    assert 'dir="auto">קציצו וכנרת נוסעים באוטובוס.</figcaption>' in page


def test_a_refused_panel_does_not_stop_the_others(project_dir, monkeypatch):
    p = with_text(project_dir)

    def picky(prompt, dest, **kw):
        if "door" in prompt:
            raise ai.ProjectError("the picture failed: Green net check failed")
        make_image(Path(dest))
        return Path(dest)

    monkeypatch.setattr(ai, "generate_picture", picky)
    out = Comic(p).draw(log=lambda m: None)
    assert out["made"] == ["S01"] and out["failed"] == ["S03"] and out["spent"] == pytest.approx(ai.IMAGE_PRICE_USD)


def test_the_app_and_the_assistant_draw_a_comic_after_a_yes(tmp_path, drawn):
    from storyreel.app.api import App
    from tests.test_assistant import Script, call, use

    app = App(tmp_path / "films")
    series = app.new_series("S")["path"]
    ep = app.new_episode("E1", series)["path"]
    pic = tmp_path / "me.png"
    make_image(pic)
    up = app.upload(series, "character", "me", "me.png", pic.read_bytes())
    app.save_bible(series, {"characters": {"me": {"name": "Me", "description": "Curly hair.", "images": [up["path"]]}}})
    app.save_shots(ep, [{"id": "S01", "start": 0, "end": 4, "characters": ["me"], "action": "waves", "text": "שלום"}])
    c = app.comic(ep)
    assert c["draw"] == ["S01"] and c["panels_list"][0]["file"] is None
    use(app, Script({"content": "", "tool_calls": [call("propose_comic", path=ep)]}, {"content": "לאשר?"}))
    out = app.assistant_send("תעשה מזה קומיקס")
    prop = [m for m in out["messages"] if m["role"] == "proposal"][-1]
    assert prop["kind"] == "comic" and not drawn  # nothing drawn before the yes
    job = app.assistant_approve(prop["id"])["job"]
    end = time.time() + 30
    while app.job(job["id"])["status"] == "running" and time.time() < end:
        time.sleep(0.05)
    assert app.job(job["id"])["status"] == "done" and drawn[-1]["refs"] == ["me.png"]
    c = app.comic(ep)
    assert c["draw"] == [] and c["page"].endswith("comic/comic.html") and c["panels_list"][0]["file"]
