import subprocess

import pytest

from storyreel.app.api import App, AppError
from storyreel.workspace import load_yaml, save_yaml


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A series folder cloned from a pretend GitHub (a bare repository), on main."""
    for k, v in {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "T",
                 "GIT_COMMITTER_EMAIL": "t@x"}.items():
        monkeypatch.setenv(k, v)
    hub = tmp_path / "hub.git"
    git("init", "--bare", "-b", "main", str(hub), cwd=tmp_path)
    app = App(tmp_path / "films")
    series = app.new_series("Film")["path"]
    git("init", "-b", "main", cwd=series)
    (tmp_path / "films" / "Film" / ".gitignore").write_text("renders/\n.storyreel/\n")
    git("add", "-A", cwd=series)
    git("commit", "-m", "start", cwd=series)
    git("remote", "add", "origin", str(hub), cwd=series)
    git("push", "-u", "origin", "main", cwd=series)
    return app, series, hub


def test_saving_on_main_makes_a_branch_then_keeps_using_it(setup):
    app, series, hub = setup
    assert app.git_status(series) == {"repo": True, "root": series, "branch": "main", "changes": 0, "unpushed": 0,
                                      "remote": True, "on_main": True}
    app.save_bible(series, {"characters": {"romi": {"name": "Romi", "description": "A girl.", "images": []}}})
    assert app.git_status(series)["changes"] == 1

    first = app.git_save(series)
    assert first["saved"] and first["created"] and first["branch"].startswith("storyreel/")
    assert "romi" in git("show", f"{first['branch']}:series.yaml", cwd=hub)
    assert "romi" not in git("show", "main:series.yaml", cwd=hub)  # main changes only through a merge
    assert git("log", "-1", "--format=%s", first["branch"], cwd=hub) == "Changes from the Storyreel app: series.yaml"

    app.new_episode("One", series)
    second = app.git_save(series, "The first episode")
    assert second["branch"] == first["branch"] and not second["created"]  # the same branch, not a new one
    assert git("log", "-1", "--format=%s", first["branch"], cwd=hub) == "The first episode"
    assert app.git_status(series)["changes"] == 0 and app.git_status(series)["unpushed"] == 0
    assert app.git_save(series)["note"] == "nothing new to save"


def test_ignored_and_too_big_files_stay_out(setup, monkeypatch):
    app, series, hub = setup
    monkeypatch.setattr("storyreel.gitsave.MAX_FILE", 10)
    (app.workspace / "Film" / "renders").mkdir()
    (app.workspace / "Film" / "renders" / "S01.mp4").write_bytes(b"0" * 100)  # ignored by .gitignore
    (app.workspace / "Film" / "big.mov").write_bytes(b"0" * 100)              # over the limit
    (app.workspace / "Film" / "notes.txt").write_text("hi")
    out = app.git_save(series)
    assert out["skipped"] == ["big.mov"] and out["files"] == 1
    files = git("ls-tree", "-r", "--name-only", out["branch"], cwd=hub).splitlines()
    assert "notes.txt" in files and "big.mov" not in files and not any(f.startswith("renders/") for f in files)


def test_not_a_repository(tmp_path):
    app = App(tmp_path / "films")
    series = app.new_series("Loose")["path"]
    assert app.git_status(series)["repo"] is False
    with pytest.raises(AppError, match="isn't saved with git"):
        app.git_save(series)


def test_hebrew_names_and_videos(setup):
    app, series, hub = setup
    ep = app.new_episode("2 · רומי ועידו רוקדים סלואו", series)["path"]
    (app.workspace / "Film" / "2 · רומי ועידו רוקדים סלואו" / "2 · רומי ועידו רוקדים סלואו.mp4").write_bytes(b"0" * 10)
    out = app.git_save(series)
    assert out["saved"] and out["skipped"] == ["2 · רומי ועידו רוקדים סלואו/2 · רומי ועידו רוקדים סלואו.mp4"]
    files = git("-c", "core.quotepath=off", "ls-tree", "-r", "--name-only", out["branch"], cwd=hub).splitlines()
    assert "2 · רומי ועידו רוקדים סלואו/project.yaml" in files
    assert not any(f.endswith(".mp4") for f in files)
    assert ep and app.git_status(series)["changes"] == 0  # the video stays here and doesn't count as unsaved
