import subprocess

import pytest

from storyreel.app.api import App, AppError
from storyreel.workspace import load_yaml


@pytest.fixture
def series(tmp_path):
    app = App(tmp_path / "films")
    path = app.new_series("Film")["path"]
    app.save_bible(path, {
        "style": {"text": "A storybook.", "rules": "No text.", "images": ["refs/style/a.png"]},
        "characters": {k: {"name": k.title(), "description": f"{k} looks", "story": f"{k} story",
                           "images": [f"refs/characters/{k}/a.png"]} for k in ("romi", "manor", "ido")},
        "locations": {"hall": {"name": "Hall", "description": "A hall.", "images": []}}})
    return app, path


def test_the_assistant_changing_one_character_keeps_the_others_and_its_other_fields(series):
    """The bug: a one-character save through the assistant replaced the whole cast with that one entry."""
    from tests.test_assistant import Script, call, use

    app, path = series
    use(app, Script({"content": "", "tool_calls": [
        call("set_character", path="Film", key="manor", description="Manor, new looks"),
        call("set_character", path="Film", key="dalia", name="Grandma Dalia"),
        call("set_location", path="Film", key="hall", description="A grand hall."),
        call("set_style", path="Film", text="A watercolour storybook.")]}, {"content": "עודכן."}))
    app.assistant_send("עדכן את מנור")
    chars = load_yaml(f"{path}/series.yaml")["characters"]
    assert list(chars) == ["romi", "manor", "ido", "dalia"]
    assert chars["manor"] == {"name": "Manor", "description": "Manor, new looks", "story": "manor story",
                              "images": ["refs/characters/manor/a.png"]}
    assert chars["romi"]["description"] == "romi looks"
    bible = load_yaml(f"{path}/series.yaml")
    assert bible["locations"]["hall"]["name"] == "Hall" and bible["locations"]["hall"]["description"] == "A grand hall."
    assert bible["style"]["rules"] == "No text." and bible["style"]["images"] == ["refs/style/a.png"]


def test_a_save_that_would_drop_several_characters_is_refused(series):
    app, path = series
    with pytest.raises(AppError, match="would remove 2 characters"):
        app.save_bible(path, {"characters": {"romi": app.bible(path)["characters"]["romi"]}})
    assert len(load_yaml(f"{path}/series.yaml")["characters"]) == 3  # nothing written
    b = app.bible(path)
    del b["characters"]["ido"]
    app.save_bible(path, {"characters": b["characters"]})  # deleting one, as the page does, is fine
    assert list(load_yaml(f"{path}/series.yaml")["characters"]) == ["romi", "manor"]


def test_every_save_keeps_a_copy_of_the_file_before_it(series):
    app, path = series
    app.save_bible(path, {"style": {"text": "Another look."}}, partial=True)
    backups = sorted((app.workspace / "Film" / ".storyreel" / "backups").glob("series-*.yaml"))
    assert backups and load_yaml(backups[-1])["style"]["text"] == "A storybook."
    assert load_yaml(f"{path}/series.yaml")["style"]["rules"] == "No text."  # partial: other fields stay


def test_save_to_github_stops_before_sending_a_lost_cast(series, tmp_path, monkeypatch):
    app, path = series
    for k, v in {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "T",
                 "GIT_COMMITTER_EMAIL": "t@x"}.items():
        monkeypatch.setenv(k, v)
    hub = tmp_path / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(hub)], check=True)
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "start"],
                ["remote", "add", "origin", str(hub)], ["push", "-q", "-u", "origin", "main"]):
        subprocess.run(["git", *cmd], cwd=path, check=True)
    (app.workspace / "Film" / ".gitignore").write_text(".storyreel/\n")
    data = load_yaml(f"{path}/series.yaml")
    for k in ("manor", "ido"):
        del data["characters"][k]  # the cast lost, by whatever means
    from storyreel.workspace import save_yaml
    save_yaml(f"{path}/series.yaml", data)
    with pytest.raises(AppError, match="would delete 2 characters from series.yaml: manor, ido"):
        app.git_save(path)
    assert subprocess.run(["git", "branch", "-a"], cwd=path, capture_output=True, text=True).stdout.count("storyreel/") == 0
    assert app.git_save(path, force=True)["saved"]  # when it's meant, it can still be saved
