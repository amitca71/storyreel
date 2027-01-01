import json
import time
from pathlib import Path

import pytest

from tests.conftest import make_image
from tests.test_assistant import Script, call, use
from storyreel import ai
from storyreel.app.api import App
from storyreel.workspace import load_yaml


@pytest.fixture
def film(tmp_path, monkeypatch):
    app = App(tmp_path / "films")
    series = app.new_series("Kupa")["path"]
    made = []

    def fake_generate(prompt, dest, portrait=True, references=None, negative=None, **kw):
        made.append({"prompt": prompt, "refs": [Path(r).name for r in references or []], "negative": negative})
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        make_image(Path(dest))
        return Path(dest)

    monkeypatch.setattr(ai, "generate_picture", fake_generate)
    frame = tmp_path / "frame.png"
    make_image(frame)
    up = app.upload(series, "style", "realistic", "frame.png", frame.read_bytes())
    aisle = tmp_path / "aisle.jpg"
    make_image(aisle)
    shop = app.upload(series, "location", "shop", "aisle.jpg", aisle.read_bytes())
    app.save_bible(series, {
        "style": {"text": "Hand-drawn 2D animation, thick ink outlines. No photorealism, no 3D.", "images": []},
        "styles": {"realistic": {"name": "Realistic", "text": "A realistic live-action film look, natural light.",
                                 "images": [up["path"]]}},
        "characters": {"ramezi": {"name": "Ramezi", "description": "A stocky man in his fifties.", "images": []}},
        "locations": {"shop": {"name": "The aisle", "description": "A supermarket aisle with tall shelves.",
                               "images": [shop["path"]]}}})
    return app, series, made


def wait(app, job_id):
    end = time.time() + 30
    while time.time() < end:
        if (j := app.job(job_id))["status"] != "running":
            return j
        time.sleep(0.1)
    raise AssertionError("the picture didn't finish")


def test_realistic_or_drawn():
    assert ai.is_realistic("A realistic live-action film look, natural light.")
    assert not ai.is_realistic("Hand-drawn 2D animation traced from realistic reference: thick ink outlines. "
                               "No photorealism, no 3D, no anime.")
    assert "photorealistic" not in ai.picture_negative("A realistic film look.")
    assert "photorealistic" in ai.picture_negative("A storybook, pen and ink.")


def test_a_picture_is_drawn_in_the_style_asked(film):
    app, series, made = film
    assert wait(app, app.suggest_picture(series, "character", "ramezi")["id"])["status"] == "done"
    assert "Hand-drawn 2D" in made[-1]["prompt"] and "photorealistic" in made[-1]["negative"]
    assert wait(app, app.suggest_picture(series, "character", "ramezi", style="realistic")["id"])["status"] == "done"
    assert "realistic live-action" in made[-1]["prompt"] and "Hand-drawn" not in made[-1]["prompt"]
    assert "photorealistic" not in made[-1]["negative"] and made[-1]["refs"] == ["frame.png"]  # its own frames


def test_the_assistant_takes_the_people_out_of_a_photo_once_approved(film):
    app, series, made = film
    use(app, Script({"content": "", "tool_calls": [call(
        "edit_picture", path="Kupa", kind="location", key="shop", picture="aisle.jpg",
        change="Remove the couple and all other shoppers; the aisle is empty.")]}, {"content": "לאשר?"}))
    out = app.assistant_send("תנקה את הזוג מהתמונה של המעבר")
    p = [m for m in out["messages"] if m["role"] == "proposal"][-1]
    assert p["kind"] == "edit" and p["status"] == "waiting" and not made  # nothing until approved
    job = app.assistant_approve(p["id"])["job"]
    assert wait(app, job["id"])["status"] == "done"
    assert "Remove the couple" in made[-1]["prompt"] and "Keep everything else exactly" in made[-1]["prompt"]
    assert made[-1]["refs"] == ["aisle.jpg"] and made[-1]["negative"] == ""
    images = load_yaml(f"{series}/series.yaml")["locations"]["shop"]["images"]
    assert len(images) == 1 and images[0].startswith("refs/locations/aisle_edited_")
    assert (Path(series) / "refs/locations/aisle.jpg").exists()  # the old photo stays in the folder


def test_a_picture_can_skip_the_other_characters_pictures(film):
    app, series, made = film
    face = Path(series) / "face.png"
    make_image(face)
    up = app.upload(series, "character", "ramezi", "face.png", face.read_bytes())
    app.save_bible(series, {"characters": {
        "ramezi": {"name": "Ramezi", "description": "A stocky man in his fifties.", "images": [up["path"]]},
        "noga": {"name": "Noga", "description": "A tall woman with a high ponytail.", "images": []}}})
    assert wait(app, app.suggest_picture(series, "character", "noga")["id"])["status"] == "done"
    assert made[-1]["refs"] == ["face.png"] and "NEW person" in made[-1]["prompt"]  # Ramezi's picture shows the style
    assert wait(app, app.suggest_picture(series, "character", "noga", match_others=False)["id"])["status"] == "done"
    assert made[-1]["refs"] == [] and "NEW person" not in made[-1]["prompt"]  # from the text alone


def test_a_refused_picture_says_what_to_reword(film, monkeypatch):
    app, series, made = film

    def refuse(*a, **kw):
        raise ai.ProjectError("the picture failed: Green net check failed for text: Input data may contain "
                              "inappropriate content.")

    monkeypatch.setattr(ai, "generate_picture", refuse)
    app.save_bible(series, {"characters": {"ramezi": {
        "name": "Ramezi", "description": "A 15-year-old girl, pens in the breast pocket.", "images": []}}})
    job = wait(app, app.suggest_picture(series, "character", "ramezi")["id"])
    error = [l for l in job["lines"] if l.startswith("error")][-1]
    assert job["status"] == "error" and "nothing was charged" in error
    assert "breast" in error and "shirt pocket" in error and "teenage student" in error
    assert ai.picture_risks("A stocky man with a grey beard.") == []


def test_a_character_is_drawn_from_a_photo(film):
    app, series, made = film
    old = Path(series) / "old.png"
    make_image(old)
    kept = app.upload(series, "character", "ramezi", "old.png", old.read_bytes())["path"]
    photo = Path(series) / "me.jpg"
    make_image(photo)
    shot = app.upload(series, "character", "ramezi", "me.jpg", photo.read_bytes())["path"]
    app.save_bible(series, {"characters": {"ramezi": {"name": "Ramezi", "description": "A stocky man.",
                                                      "images": [kept, shot]}}})
    job = wait(app, app.picture_from_photo(series, "ramezi", shot)["id"])
    assert job["status"] == "done"
    assert made[-1]["refs"] == ["me.jpg"] and "reference photo" in made[-1]["prompt"]
    assert "Hand-drawn 2D" in made[-1]["prompt"] and "photorealistic" in made[-1]["negative"]
    images = load_yaml(f"{series}/series.yaml")["characters"]["ramezi"]["images"]
    assert images[0].startswith("refs/characters/ramezi/from_photo_") and images[1:] == [kept]  # photo left the list
    assert (Path(series) / shot).exists()  # but stays in the folder
    with pytest.raises(Exception):
        app.picture_from_photo(series, "ramezi", "../../outside.jpg")
