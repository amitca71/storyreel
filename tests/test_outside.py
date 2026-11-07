import json

import pytest

from storyreel import outside
from storyreel.project import Project, ProjectError
from storyreel.split import parse_subtitles

SRT = """1
00:00:00,200 --> 00:00:04,000
חזרתי לתא אחרי יום חקירות.

2
00:00:04,900 --> 00:00:08,000
פניתי בנימוס של תור בבנק.

3
00:00:08,700 --> 00:00:15,000
מבעד לענן עשן ענתה לי בת קול.

4
00:00:15,700 --> 00:00:21,300
עליתי למיטה למעלה מימין.
"""


@pytest.fixture
def cues():
    return parse_subtitles(SRT)


def test_the_instructions_hold_the_series_the_lines_and_the_format(project, cues):
    text = outside.instructions(project, cues)
    assert "- me: Me. Looks: Curly hair." in text and "- street: Night street." in text
    assert "1. [0.0–4.9 s, 4.9 s] חזרתי לתא אחרי יום חקירות." in text  # silences join the line before
    assert "4. [15.7–21.8 s, 6.1 s] עליתי למיטה למעלה מימין." in text
    assert "medium shot" in text and "slow push-in" in text and '"lines": [' in text


def test_the_answer_becomes_shots(project, cues):
    answer = "Here you go:\n```json\n" + json.dumps({"shots": [
        {"lines": [1, 2], "scene": 1, "characters": ["me", "ghost"], "location": "street",
         "camera": "medium shot, eye level, static", "instruction": "עמית נכנס לתא ומגלה מישהו על המיטה."},
        {"lines": [3], "scene": "1", "characters": [], "location": "moon", "camera": "drone swoop",
         "instruction": "ענן עשן סמיך מעל המיטה."},
        {"lines": [4], "scene": 2, "characters": ["me"], "location": None, "camera": "", "instruction": ""},
    ]}, ensure_ascii=False) + "\n```"
    shots, notes = outside.plan_shots(project, cues, answer)
    assert [(s.id, s.start, s.end, s.scene) for s in shots] == [("S01", 0.0, 8.7, 1), ("S02", 8.7, 15.7, 1),
                                                                 ("S03", 15.7, 21.8, 2)]
    assert shots[0].text == "חזרתי לתא אחרי יום חקירות. פניתי בנימוס של תור בבנק."
    assert shots[0].characters == ["me"] and shots[0].location == "street" and shots[0].needs_prompt
    assert shots[1].location is None and shots[1].camera == "drone swoop"
    assert notes == ["S01: left out ghost (not in the series' cast)", "S02: place moon isn't in the series, left empty",
                     "S02: camera 'drone swoop' isn't from the lists; kept as written", "S03: no instruction"]


@pytest.mark.parametrize("shots, message", [
    ([{"lines": [1]}, {"lines": [3, 4]}], "line 2 comes next"),
    ([{"lines": [1, 2]}], "stops at line 2 of 4"),
    ([{"lines": [1, 2, 3, 4, 5]}], "only 4 lines"),
    ([{"scene": 1}], "no line numbers"),
])
def test_an_answer_that_misses_lines_is_refused(project, cues, shots, message):
    with pytest.raises(ProjectError, match=message):
        outside.plan_shots(project, cues, json.dumps({"shots": shots}))


def test_an_answer_without_json_is_refused(project, cues):
    with pytest.raises(ProjectError, match="no JSON"):
        outside.plan_shots(project, cues, "Sorry, I can't help with that.")


def test_the_app_replaces_the_shots(project_dir, tmp_path, monkeypatch):
    from storyreel.app.api import App

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    app = App(project_dir.parent)
    (project_dir / "audio").mkdir(exist_ok=True)
    (project_dir / "audio" / "ep.srt").write_text(SRT, encoding="utf-8")
    assert "THE SUBTITLE LINES" in app.outside_instructions(str(project_dir), "ep.srt")["text"]
    answer = json.dumps({"shots": [{"lines": [1, 2, 3], "scene": 1, "characters": ["me"], "instruction": "א"},
                                   {"lines": [4], "scene": 2, "characters": [], "instruction": "ב"}]})
    r = app.outside_import(str(project_dir), "ep.srt", answer)
    assert [s["id"] for s in r["shots"]] == ["S01", "S02"]
    assert r["notes"] == ["S01: 15.7 s, longer than Wan's clips; consider splitting it"]
    assert [s.instruction for s in Project(project_dir).shots] == ["א", "ב"]
