import json as json_module

import yaml

from storyreel import director
from storyreel.project import Project


class FakeResponse:
    status_code = 200

    def __init__(self, content):
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


def test_direct_fills_empty_fields_only(project_dir, monkeypatch):
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["llm"] = {"base_url": "http://llm.test/v1", "model": "m", "api_key_env": "LLM_KEY"}
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("LLM_KEY", "k")
    sent = {}
    reply = {"shots": [
        {"id": "S01", "scene": 1, "characters": ["me"], "location": "street", "action": "NEW", "camera": "pan"},
        {"id": "S02", "scene": 1, "characters": ["me", "ghost"], "location": "nowhere", "action": "x", "camera": "static"},
    ]}

    def fake_post(url, headers, json, timeout):
        sent.update(url=url, body=json)
        return FakeResponse("Here you go:\n" + json_module.dumps(reply))

    monkeypatch.setattr(director.requests, "post", fake_post)
    project = Project(project_dir)
    changed = director.direct(project)
    assert sent["url"] == "http://llm.test/v1/chat/completions"
    assert "Curly hair." in sent["body"]["messages"][1]["content"]
    assert changed == ["S01", "S02"]
    reloaded = Project(project_dir)
    assert reloaded.shot("S01").action == "walks"  # kept: already filled
    assert reloaded.shot("S01").camera == "pan"
    assert reloaded.shot("S02").characters == ["me"]  # unknown keys dropped
    assert reloaded.shot("S02").location is None


def test_story_reaches_the_writer_but_not_wan(project_dir):
    from storyreel.prompts import build_request

    project = Project(project_dir)
    project.config["characters"]["me"]["story"] = "Rowed out to a sinking boat and brought everyone home."
    assert "Story: Rowed out to a sinking boat" in director._bible(project)
    assert "Rowed out" not in build_request(project, project.shot("S01"), "draft", 1).prompt


def _llm(project_dir, monkeypatch, replies):
    """A fake writing AI answering each call with the next reply; returns what it was sent."""
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["llm"] = {"base_url": "http://llm.test/v1", "model": "m", "api_key_env": "LLM_KEY"}
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("LLM_KEY", "k")
    sent = []

    def fake_post(url, headers, json, timeout):
        sent.append(json["messages"][1]["content"])
        return FakeResponse(json_module.dumps({"shots": replies[len(sent) - 1]}))

    monkeypatch.setattr(director.requests, "post", fake_post)
    return sent


def _instruct(project_dir, shot_id, instruction, **fields):
    shots = yaml.safe_load((project_dir / "shots.yaml").read_text())
    for s in shots["shots"]:
        if s["id"] == shot_id:
            s.update(instruction=instruction, **fields)
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(shots, allow_unicode=True))


def test_prompt_is_written_from_the_instruction(project_dir, monkeypatch):
    sent = _llm(project_dir, monkeypatch, [[{"id": "S01", "action": "She lights the lamp.", "camera": "slow push-in"}],
                                           [{"id": "S01", "action": "She closes the shutters."}]])
    _instruct(project_dir, "S01", "היא מדליקה את המנורה")
    project = Project(project_dir)
    assert project.shot("S01").needs_prompt and not project.shot("S03").needs_prompt
    assert director.write_prompts(project) == ["S01"]
    assert "היא מדליקה את המנורה" in sent[0] and "these shots only: S01" in sent[0]
    s = Project(project_dir).shot("S01")
    assert (s.action, s.written_from, s.needs_prompt) == ("She lights the lamp.", "היא מדליקה את המנורה", False)
    assert director.write_prompts(Project(project_dir)) == []  # up to date: no call
    # Changing the instruction makes the prompt out of date again.
    _instruct(project_dir, "S01", "היא סוגרת את התריסים")
    project = Project(project_dir)
    assert project.shot("S01").needs_prompt
    assert director.write_prompts(project) == ["S01"] and Project(project_dir).shot("S01").action == "She closes the shutters."
    assert len(sent) == 2


def test_a_prompt_edited_by_hand_is_kept(project_dir, monkeypatch):
    _llm(project_dir, monkeypatch, [])
    _instruct(project_dir, "S01", "שומרת המגדלור", action="My own words.", written_from="שומרת המגדלור")
    project = Project(project_dir)
    assert not project.shot("S01").needs_prompt and director.write_prompts(project) == []
    assert Project(project_dir).shot("S01").action == "My own words."


def test_render_writes_missing_prompts_first(project_dir, monkeypatch):
    from storyreel.render import Renderer

    sent = _llm(project_dir, monkeypatch, [[{"id": "S01", "action": "She waves from the gallery."}]])
    _instruct(project_dir, "S01", "היא מנופפת מהמרפסת")
    r = Renderer(Project(project_dir), "draft", shot_ids=["S01"], log=lambda m: None)
    item = r.plan()[0]
    assert (item.status, item.request) == ("new", None) and "writes Wan's prompt" in item.note and item.estimate > 0
    assert not sent  # the price check doesn't call the AI
    result = r.run()
    assert result["ok"] == 1 and len(sent) == 1
    s = Project(project_dir).shot("S01")
    assert s.action == "She waves from the gallery." and not s.needs_prompt
    # The take was made from the saved prompt, so it counts as current afterwards.
    again = Renderer(Project(project_dir), "draft", shot_ids=["S01"], log=lambda m: None).plan()[0]
    assert again.status == "cached" and "She waves from the gallery." in again.request.prompt
