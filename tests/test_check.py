import yaml

from storyreel import check, cli
from storyreel.project import Project


class Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


def fake_filter(monkeypatch, banned):
    calls = []

    def post(url, headers, json, timeout):
        text = json["messages"][-1]["content"]
        calls.append(text)
        if any(b in text.lower() for b in banned):
            return Resp(400, '{"code":"data_inspection_failed","message":"Input data may contain inappropriate content."}')
        return Resp(200, '{"choices":[{"message":{"content":"OK"}}]}')

    monkeypatch.setattr(check.requests, "post", post)
    return calls


def setup_llm(project_dir, monkeypatch):
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["llm"] = {"base_url": "http://llm.test/v1", "model": "m", "api_key_env": "LLM_KEY"}
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("LLM_KEY", "k")


def test_check_points_at_the_refused_part(project_dir, monkeypatch, capsys):
    setup_llm(project_dir, monkeypatch)
    fake_filter(monkeypatch, ["curly hair"])
    project = Project(project_dir)
    assert check.check_shot(project, project.shot("S03")) is None  # S03 has no "me"
    refused = check.check_shot(project, project.shot("S01"))
    assert refused and all("Curly hair" in part for part in refused)

    assert cli.main(["-p", str(project_dir), "check"]) == 0
    out = capsys.readouterr().out
    assert "S01  REFUSED" in out and "S03  ok" in out and "Curly hair" in out


def test_check_reports_combination_only_refusals(project_dir, monkeypatch):
    setup_llm(project_dir, monkeypatch)
    calls = fake_filter(monkeypatch, [])
    project = Project(project_dir)

    def post(url, headers, json, timeout):
        text = json["messages"][-1]["content"]
        both = "curly hair" in text.lower() and "walks" in text.lower()
        return Resp(400, "data_inspection_failed") if both else Resp(200, "{}")

    monkeypatch.setattr(check.requests, "post", post)
    assert check.check_shot(project, project.shot("S01")) == []
