import os

from storyreel import cli
from storyreel.project import Project


def test_setup_saves_settings_used_by_every_project(project_dir, isolated_home, monkeypatch):
    answers = iter(["ws-123", ""])  # workspace, region (Enter keeps the default)
    monkeypatch.setattr(cli, "read_line", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk-secret-key-1234")
    assert cli.main(["setup"]) == 0
    saved = (isolated_home / ".storyreel.env").read_text()
    assert "DASHSCOPE_API_KEY=sk-secret-key-1234" in saved and "WAN_WORKSPACE_ID=ws-123" in saved
    assert "WAN_REGION=ap-southeast-1" in saved
    assert oct((isolated_home / ".storyreel.env").stat().st_mode & 0o777) == "0o600"

    # A project whose own .env has an empty key, and no workspace in its config, still works.
    (project_dir / ".env").write_text("DASHSCOPE_API_KEY=\n")
    project = Project(project_dir)
    assert os.environ["DASHSCOPE_API_KEY"] == "sk-secret-key-1234"
    assert project.config["wan"]["workspace_id"] == "ws-123"


def test_project_settings_override_computer_settings(project_dir, isolated_home):
    (isolated_home / ".storyreel.env").write_text("DASHSCOPE_API_KEY=computer\nWAN_REGION=us-east-1\n")
    (project_dir / ".env").write_text("DASHSCOPE_API_KEY=project\n")
    project = Project(project_dir)
    assert os.environ["DASHSCOPE_API_KEY"] == "project"
    assert project.config["wan"]["region"] == "us-east-1"


def test_project_region_wins_over_saved_region(project_dir, isolated_home):
    (isolated_home / ".storyreel.env").write_text("WAN_REGION=us-east-1\n")
    cfg = (project_dir / "project.yaml").read_text().replace("wan:\n", "wan:\n  region: eu-central-1\n")
    (project_dir / "project.yaml").write_text(cfg)
    assert Project(project_dir).config["wan"]["region"] == "eu-central-1"


def test_price_follows_the_region(project_dir, isolated_home):
    project = Project(project_dir)
    project.config["wan"]["region"] = "ap-southeast-1"
    assert project.price_per_second("480P") == 0.37471
    project.config["wan"]["region"] = "us-east-1"
    assert project.price_per_second("480P") == 0.3


def test_settings_saved_before_the_rename_are_used(isolated_home):
    from storyreel.workspace import read_settings

    (isolated_home / ".wanstudio.env").write_text("DASHSCOPE_API_KEY=sk-old-key-123456\nWANSTUDIO_WORKSPACE=/films\n"
                                                  "WANSTUDIO_LLM_PROVIDER=openai\n")
    assert read_settings() == {"DASHSCOPE_API_KEY": "sk-old-key-123456", "STORYREEL_WORKSPACE": "/films",
                               "STORYREEL_LLM_PROVIDER": "openai"}
    assert oct((isolated_home / ".storyreel.env").stat().st_mode & 0o777) == "0o600"
    # Copied once: later changes go to the new file only.
    (isolated_home / ".wanstudio.env").write_text("DASHSCOPE_API_KEY=sk-changed\n")
    assert read_settings()["DASHSCOPE_API_KEY"] == "sk-old-key-123456"


def test_takes_made_before_the_rename_are_kept(project_dir):
    project = Project(project_dir)
    project.state.update_job("abc", shot="S01", cost=1.5)
    state = project_dir / ".storyreel"
    state.rename(project_dir / ".wanstudio")
    moved = Project(project_dir)
    assert (project_dir / ".storyreel/state.json").exists() and not (project_dir / ".wanstudio").exists()
    assert moved.state.get_job("abc")["cost"] == 1.5
