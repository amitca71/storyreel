import json as json_module
from pathlib import Path

import yaml

from tests.conftest import make_image
from storyreel import cli, director
from storyreel.project import Project


class FakeResponse:
    status_code = 200

    def __init__(self, content):
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


def fake_llm(monkeypatch, shots, sent=None):
    def post(url, headers, json, timeout):
        if sent is not None:
            sent.append({"url": url, "body": json})
        n = int(json["messages"][1]["content"].split("Number of shots: ")[1].split("\n")[0])
        return FakeResponse(json_module.dumps({"shots": shots[:n]}))

    monkeypatch.setattr(director.requests, "post", post)


def make_series(tmp_path: Path) -> Path:
    series = tmp_path / "lighthouse"
    assert cli.main(["series", str(series)]) == 0
    make_image(series / "refs/characters/keeper.png")
    cfg = yaml.safe_load((series / "series.yaml").read_text())
    cfg["wan"].update(backend="fake", workspace_id="ws1", region="ap-southeast-1")
    cfg["characters"] = {"keeper": {"name": "The keeper", "description": "Bald, tired.",
                                   "images": ["refs/characters/keeper.png"]}}
    cfg["locations"] = {"lamp_room": {"description": "A narrow lamp room at the top of the tower."}}
    (series / "series.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))
    (series / ".env").write_text("DASHSCOPE_API_KEY=test\n")
    return series


def test_episode_uses_series_bible(tmp_path):
    series = make_series(tmp_path)
    assert cli.main(["init", str(series / "ep01"), "--series", str(series / "series.yaml")]) == 0
    project = Project(series / "ep01")
    assert "thick ink outlines" in project.config["style"]["text"]
    image = project.config["characters"]["keeper"]["images"][0]
    assert Path(image).is_absolute() and Path(image).exists()
    assert project.shots == []


def test_shot_writes_prompt_and_renders(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    series = make_series(tmp_path)
    ep = series / "ep01"
    cli.main(["init", str(ep), "--series", str(series / "series.yaml")])
    sent = []
    fake_llm(monkeypatch, [
        {"characters": ["keeper"], "location": "lamp_room", "action": "The keeper finds a bottle on the beach.", "camera": "slow push-in"},
        {"characters": ["keeper", "nobody"], "location": "kitchen", "action": "He screams.", "camera": "static wide shot"},
    ], sent)

    assert cli.main(["-p", str(ep), "shot", "שומרת המגדלור מוצאת בקבוק", "--seconds", "14", "--fake"]) == 0
    out = capsys.readouterr().out
    assert sent[0]["url"] == "https://ws1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert sent[0]["body"]["model"] == "qwen3.8-max"
    assert "שומרת המגדלור מוצאת בקבוק" in sent[0]["body"]["messages"][1]["content"]
    assert "thick ink outlines" in out and "\nThe keeper (Image 1) finds a bottle on the beach." in out  # a prose prompt (new series)

    project = Project(ep)
    assert [(s.id, s.start, s.end, s.scene) for s in project.shots] == [("S01", 0.0, 7.0, 1), ("S02", 7.0, 14.0, 1)]
    assert project.shots[1].characters == ["keeper"] and project.shots[1].location is None
    assert project.state.chosen("S01", "draft") and project.state.chosen("S02", "draft")

    # The next situation continues the numbering and the timeline, as a new scene.
    assert cli.main(["-p", str(ep), "shot", "the bottle floats away", "--no-render"]) == 0
    project = Project(ep)
    assert [(s.id, s.start, s.scene) for s in project.shots][-1] == ("S03", 14.0, 2)
    assert "Previous shots, for continuity" in sent[-1]["body"]["messages"][1]["content"]


def test_shot_rejects_unknown_character(tmp_path, monkeypatch, capsys):
    series = make_series(tmp_path)
    ep = series / "ep01"
    cli.main(["init", str(ep), "--series", str(series / "series.yaml")])
    assert cli.main(["-p", str(ep), "shot", "x", "--characters", "dana", "--no-render"]) == 2
    assert "unknown character" in capsys.readouterr().err


def test_series_location_style_images_resolve_from_the_series_folder(tmp_path):
    series = make_series(tmp_path)
    make_image(series / "refs/style/door.png")
    cfg = yaml.safe_load((series / "series.yaml").read_text())
    cfg["locations"]["lamp_room"]["style_images"] = ["refs/style/door.png"]
    (series / "series.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))
    cli.main(["init", str(series / "ep01"), "--series", str(series / "series.yaml")])
    project = Project(series / "ep01")
    path = Path(project.config["locations"]["lamp_room"]["style_images"][0])
    assert path.is_absolute() and path.exists()
