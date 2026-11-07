import json
import subprocess
import threading
import time
import urllib.error
import urllib.request

import pytest

from tests.conftest import make_image
from storyreel.app.api import App, AppError
from storyreel.app.server import make_handler
from storyreel.review import QuietServer
from storyreel.workspace import load_yaml, save_yaml


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    return App(tmp_path / "films")


def wait(app, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        job = app.job(job_id)
        if job["status"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("render didn't finish")


def test_whole_episode_from_the_app(app, tmp_path):
    series = app.new_series("Lighthouse")["path"]
    # practice mode, so the test renders free placeholder clips
    data = load_yaml(f"{series}/series.yaml")
    data["wan"]["backend"] = "fake"
    save_yaml(f"{series}/series.yaml", data)

    photo = tmp_path / "mira.png"
    make_image(photo)
    up = app.upload(series, "character", "mira", "Mira front.png", photo.read_bytes())
    assert up["path"] == "refs/characters/mira/Mira front.png"
    app.save_bible(series, {"characters": {"mira": {"name": "Mira", "description": "A keeper.", "story": "Keeps the light.",
                                                     "images": [up["path"]]}},
                            "locations": {"lamp_room": {"name": "Lamp room", "description": "A round room of glass.", "images": []}}})
    text = open(f"{series}/series.yaml", encoding="utf-8").read()
    assert "# Your API key, workspace ID and region are saved once" in text  # comments survive app edits
    assert app.bible(series)["characters"]["mira"]["images"] == [up["path"]]

    ep = app.new_episode("The Storm", series)["path"]
    narration = tmp_path / "narration.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=8", str(narration)], check=True)
    app.upload(ep, "audio", "", "narration.wav", narration.read_bytes())
    info = app.save_shots(ep, [
        {"id": "S01", "start": 0, "end": 4, "scene": 1, "text": "The storm came.", "characters": ["mira"],
         "location": "lamp_room", "action": "Mira stands in the lamp room.", "camera": "static",
         "pictures": {"mira": ["Mira front.png"]}},
        {"id": "S02", "start": 4, "end": 8, "scene": 2, "text": "", "characters": [], "action": "The empty lamp room."},
    ])
    assert info["audio_file"] == "audio/narration.wav" and [s["id"] for s in info["shots"]] == ["S01", "S02"]
    assert info["character_pictures"] == "main" and info["pictures"]["mira"][0]["name"] == "Mira front.png"
    assert info["shots"][0]["pictures"] == {"mira": ["Mira front.png"]} and "pictures" not in info["shots"][1]

    plan = app.plan(ep)
    assert plan["new"] == 2 and plan["backend"] == "fake"
    assert "Mira (Image 1) stands in the lamp room." in plan["items"][0]["prompt"]
    job = wait(app, app.render(ep)["id"])
    assert job["status"] == "done" and job["result"]["ok"] == 2

    takes = app.takes(ep)["shots"]
    key = takes[0]["takes"][0]["key"]
    assert app.pick(ep, "S01", "draft", key) == {"ok": True, "edit_file": "edit/S01.mp4"}  # the DaVinci clip
    out = app.export(ep)
    assert out["name"].endswith(".fcpxml") and out["notes"] == []


def test_bad_input_is_refused(app, tmp_path):
    with pytest.raises(AppError, match="outside the workspace"):
        app.resolve(str(tmp_path / "elsewhere"))
    with pytest.raises(AppError, match="outside the workspace"):
        app.resolve("../../etc")
    series = app.new_series("Show")["path"]
    with pytest.raises(AppError, match="already exists"):
        app.new_series("Show")
    with pytest.raises(AppError, match="image"):
        app.upload(series, "character", "x", "notes.txt", b"hi")
    ep = app.new_episode("Ep 1", series)["path"]
    with pytest.raises(AppError, match="no character called ghost"):
        app.save_shots(ep, [{"id": "S01", "start": 0, "end": 4, "characters": ["ghost"]}])


def test_server_only_accepts_changes_from_its_own_page(app):
    server = QuietServer(("127.0.0.1", 0), make_handler(app, "secret-token"))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode()
        assert 'content="secret-token"' in page
        overview = json.loads(urllib.request.urlopen(base + "/api/overview").read())
        assert overview["series"] == []

        def post(headers):
            req = urllib.request.Request(base + "/api/series", data=b'{"name": "New"}', method="POST",
                                         headers={"Content-Type": "application/json", **headers})
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as e:
                return e.code

        assert post({}) == 403
        # A page left open from before a restart has an old token: it's told to reload.
        stale = urllib.request.Request(base + "/api/series", data=b"{}", method="POST",
                                       headers={"Content-Type": "application/json", "X-Storyreel-Token": "old"})
        try:
            urllib.request.urlopen(stale)
        except urllib.error.HTTPError as e:
            body = json.loads(e.read())
            assert e.code == 403 and body["reload"] is True and "restarted" in body["error"]
        assert post({"X-Storyreel-Token": "secret-token", "Origin": "http://evil.example"}) == 403
        assert post({"X-Storyreel-Token": "secret-token"}) == 200
    finally:
        server.shutdown()


def test_split_runs_in_the_background_one_at_a_time(app, monkeypatch):
    from storyreel import split as split_mod

    series = app.new_series("Office")["path"]
    ep = app.new_episode("Sick Day", series)["path"]
    srt = "1\n00:00:00,000 --> 00:00:05,000\nThe storm came.\n\n2\n00:00:05,000 --> 00:00:10,000\nShe did not sleep.\n"
    app.upload(ep, "audio", "", "story.srt", srt.encode())
    gate, real = threading.Event(), split_mod.parse_subtitles
    monkeypatch.setattr(split_mod, "parse_subtitles", lambda text: (gate.wait(10), real(text))[1])
    job = app.split(ep, "story.srt", None, False)
    assert job["status"] == "running" and app.episode(ep)["running"] == {"id": job["id"], "kind": "split"}
    with pytest.raises(AppError, match="busy splitting"):  # a second press doesn't start another
        app.split(ep, "story.srt", None, False)
    gate.set()
    done = wait(app, job["id"])
    assert done["status"] == "done" and done["result"] == {"shots": 2} and "Made 2 shots." in done["lines"]
    assert app.episode(ep)["running"] is None and len(app.episode(ep)["shots"]) == 2


def test_split_takes_the_lines_from_the_episode_text(app, monkeypatch):
    from storyreel import split as split_mod
    from storyreel.split import Cue

    series = app.new_series("Office")["path"]
    ep = app.new_episode("Sick Day", series)["path"]
    app.upload(ep, "audio", "", "rec.m4a", b"not really audio")
    info = app.save_script(ep, "רמזי שוכב על הרצפה.\nשירה לא מאמינה לו.")
    assert info["script"].startswith("רמזי שוכב")
    used = {}

    def fake(text, audio, model_size="small", language=None, progress=None):
        used.update(text=text, audio=audio.name)
        return [Cue(0, 5, "רמזי שוכב על הרצפה."), Cue(5, 10, "שירה לא מאמינה לו.")]

    monkeypatch.setattr(split_mod, "split_script", fake)
    done = wait(app, app.split(ep, "rec.m4a", "he", False)["id"])
    assert done["status"] == "done" and used == {"text": info["script"], "audio": "rec.m4a"}
    assert [s["text"] for s in app.episode(ep)["shots"]] == ["רמזי שוכב על הרצפה.", "שירה לא מאמינה לו."]
    assert app.save_script(ep, "  ")["script"] == ""  # cleared


def test_reload_waits_for_running_work(app, monkeypatch):
    from storyreel.app import server
    from storyreel.app.api import Job

    started = []
    monkeypatch.setattr(server, "_start_again", lambda: started.append(True))
    job = Job("render"); app.jobs[job.id] = job
    with pytest.raises(AppError, match="videos are being made"):
        server.restart(app)
    job.status = "done"
    assert server.restart(app) == {"ok": True}
    time.sleep(0.6)
    assert started == [True]
