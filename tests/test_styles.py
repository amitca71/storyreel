import time
from pathlib import Path

import pytest

from tests.conftest import make_image
from storyreel.app.api import App, AppError
from storyreel.project import Project, ProjectError
from storyreel.workspace import load_yaml, save_yaml


@pytest.fixture
def film(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    app = App(tmp_path / "films")
    series = app.new_series("Film")["path"]
    data = load_yaml(f"{series}/series.yaml")
    data["wan"]["backend"] = "fake"
    save_yaml(f"{series}/series.yaml", data)
    frame = tmp_path / "paper.png"
    make_image(frame)
    up = app.upload(series, "style", "", "paper.png", frame.read_bytes())
    app.save_bible(series, {
        "style": {"text": "A classic illustrated storybook.", "rules": "No text on screen.", "images": []},
        "styles": {"watercolor": {"name": "Soft watercolour", "text": "Loose watercolour washes.", "images": [up["path"]]},
                   "realistic": {"name": "Realistic", "text": "A realistic film look.", "rules": "Natural light."}}})
    ep = app.new_episode("One", series)["path"]
    app.save_shots(ep, [{"id": "S01", "start": 0, "end": 4, "action": "Romi dances."}])
    return app, series, ep


def wait(app, job_id):
    end = time.time() + 60
    while time.time() < end:
        if (j := app.job(job_id))["status"] != "running":
            return j
        time.sleep(0.2)
    raise AssertionError("the render didn't finish")


def test_an_episode_uses_the_default_or_a_style_of_its_choice(film):
    app, series, ep = film
    assert app.episode(ep)["styles"] == {"watercolor": "Soft watercolour", "realistic": "Realistic"}
    prompt = app.plan(ep)["items"][0]["prompt"]
    assert "classic illustrated storybook" in prompt

    assert app.choose_style(ep, "watercolor")["use_style"] == "watercolor"
    assert load_yaml(f"{ep}/project.yaml")["use_style"] == "watercolor"
    prompt = app.plan(ep)["items"][0]["prompt"]
    assert "watercolour washes" in prompt and "storybook" not in prompt
    p = Project(ep)
    assert p.config["style"]["rules"] == "No text on screen."  # the default's rules stay
    assert [str(Path(i).resolve()) for i in p.config["style"]["images"]] == [f"{series}/refs/style/paper.png"]

    p = Project(app.choose_style(ep, "realistic")["path"])
    assert p.config["style"]["rules"] == "Natural light." and p.config["style"]["images"] == []
    assert "use_style" not in load_yaml(f"{app.choose_style(ep, '')['path']}/project.yaml")  # back to the default
    with pytest.raises(AppError, match="no style called"):
        app.choose_style(ep, "noir")


def test_each_style_keeps_its_own_takes_and_picks(film):
    app, series, ep = film
    wait(app, app.render(ep, "draft", takes=2)["id"])
    default_takes = app.takes(ep)["shots"][0]["takes"]
    app.pick(ep, "S01", "draft", default_takes[1]["key"])

    app.choose_style(ep, "watercolor")
    assert app.plan(ep, takes=2)["new"] == 2  # another look: new videos
    wait(app, app.render(ep, "draft", takes=2)["id"])
    assert {t["key"] for t in app.takes(ep)["shots"][0]["takes"]}.isdisjoint({t["key"] for t in default_takes})

    app.choose_style(ep, "")  # back: the default's takes and the pick are still there, nothing to pay for
    assert app.plan(ep, takes=2)["new"] == 0
    takes = app.takes(ep)["shots"][0]
    assert [t["key"] for t in takes["takes"]] == [t["key"] for t in default_takes]
    assert takes["picked"] == default_takes[1]["key"]


def test_a_missing_style_says_so_and_deleting_one_unchooses_it(film):
    app, series, ep = film
    data = load_yaml(f"{ep}/project.yaml")
    data["use_style"] = "noir"
    save_yaml(f"{ep}/project.yaml", data)
    assert "the style 'noir'" in app.episode(ep)["problems"][0]
    with pytest.raises(ProjectError, match="the style 'noir'"):
        Project(ep)  # nothing is made with a style that isn't there

    data = load_yaml(f"{series}/series.yaml")
    data["use_style"] = "realistic"  # the whole series in another look
    save_yaml(f"{series}/series.yaml", data)
    b = app.bible(series)
    del b["styles"]["realistic"]
    app.save_bible(series, {"styles": b["styles"]})
    assert "use_style" not in load_yaml(f"{series}/series.yaml")


def test_the_assistant_adds_a_style_and_an_episode_tries_it(film):
    from tests.test_assistant import Script, call, use

    app, series, ep = film
    script = Script({"content": "", "tool_calls": [
        call("set_style", path="Film/One", key="noir", name="Film noir", text="Black and white, deep shadows."),
        call("choose_style", path="Film/One", key="noir")]}, {"content": "הפרק עכשיו בסגנון נואר."})
    use(app, script)
    app.assistant_send("בוא ננסה סגנון נואר בפרק הזה")
    assert load_yaml(f"{series}/series.yaml")["styles"]["noir"]["text"] == "Black and white, deep shadows."
    assert app.episode(ep)["use_style"] == "noir"
    assert "deep shadows" in app.plan(ep)["items"][0]["prompt"]
