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
