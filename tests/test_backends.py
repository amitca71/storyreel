"""The other video services: how a Storyreel request becomes each one's API call, and back."""

import base64
import json
import time

import pytest

from storyreel import wan
from storyreel.prompts import build_request
from storyreel.project import Project
from storyreel.render import Renderer


class Reply:
    def __init__(self, data, status=200):
        self.status_code, self._data = status, data
        self.content = json.dumps(data).encode()
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeSession:
    """Answers requests from a list of (method, url fragment, reply), recording what was sent."""

    def __init__(self, routes):
        self.routes, self.sent, self.headers = routes, [], {}

    def request(self, method, url, timeout=None, **kw):
        self.sent.append({"method": method, "url": url, **kw})
        for m, fragment, reply in self.routes:
            if m == method and fragment in url:
                return reply() if callable(reply) else reply
        raise AssertionError(f"unexpected {method} {url}")


def body(**params):
    media = [{"type": "reference_image", "url": "data:image/png;base64,UkVG"},
             {"type": "reference_image", "url": "data:image/png;base64,U1RZTEU="}]
    if params.pop("first", False):
        media.insert(0, {"type": "first_frame", "url": "data:image/png;base64,RklSU1Q="})
    return {"model": "wan3.0-video", "input": {"prompt": "Mira lights the lamp.", "negative_prompt": "text, logo",
                                               "media": media},
            "parameters": {"resolution": "480P", "ratio": "adaptive", "duration": 5, "seed": 42, "audio": False,
                           **params}}


def test_fal_presets_map_the_request_to_each_models_inputs():
    kling = wan.fal_input("kling/v4/reference-to-video", body(first=True))
    assert kling["start_image_url"].endswith("RklSU1Q=") and len(kling["image_urls"]) == 2
    assert kling["duration"] == 5 and kling["resolution"] == "720p" and kling["aspect_ratio"] == "auto"
    assert "Avoid: text, logo." in kling["prompt"] and "seed" not in kling  # no seed or negative field there

    seed = wan.fal_input("bytedance/seedance-2.5/reference-to-video", body(duration=2, ratio="9:16"))
    assert seed["duration"] == "4" and seed["seed"] == 42 and seed["generate_audio"] is False
    assert seed["task"] == "reference" and seed["aspect_ratio"] == "9:16" and seed["resolution"] == "480p"

    omni = wan.fal_input("google/gemini-omni-flash/v1.1/reference-to-video", body(first=True, duration=15))
    assert omni["image_urls"][0].endswith("RklSU1Q=") and len(omni["image_urls"]) == 3  # first frame leads
    assert omni["duration"] == 10 and omni["resolution"] == "360p" and "aspect_ratio" not in omni


def test_fal_queue_round_trip(monkeypatch):
    monkeypatch.setenv("FAL_KEY", "fal-test-key")
    client = wan.FalVideo({"fal": {"model": "kling/v4/reference-to-video"}})
    states = iter([{"status": "IN_QUEUE"}, {"status": "IN_PROGRESS"}, {"status": "COMPLETED"}])
    client.session = FakeSession([
        ("POST", "queue.fal.run/kling/v4/reference-to-video", Reply({"request_id": "r1"})),
        ("GET", "/requests/r1/status", lambda: Reply(next(states))),
        ("GET", "/requests/r1", Reply({"video": {"url": "https://v3.fal.media/clip.mp4"}})),
    ])
    task = client.create(body())
    assert task == "kling/v4::r1" and client.session.sent[0]["json"]["prompt"].startswith("Mira")
    assert [client.get(task)["status"] for _ in range(3)] == ["PENDING", "RUNNING", "SUCCEEDED"]
    assert client.session.sent[-1]["url"] == "https://queue.fal.run/kling/v4/requests/r1"


def test_kling_request_binds_pictures_and_reads_the_task(monkeypatch):
    monkeypatch.setenv("KLING_API_KEY", "kling-test-key")
    client = wan.KlingVideo({})
    req = client.request(body(first=True, resolution="1080P", ratio="9:16", duration=40))
    kinds = [c["type"] for c in req["contents"]]
    assert kinds == ["first_frame", "prompt", "refer_image", "refer_image"]
    assert req["contents"][0]["url"] == "RklSU1Q="  # bare Base64, no data: prefix
    assert "@image_1, @image_2" in req["contents"][1]["text"] and "Avoid: text, logo." in req["contents"][1]["text"]
    assert req["settings"] == {"resolution": "1080p", "duration": 30, "aspect_ratio": "9:16"}
    client.session = FakeSession([
        ("POST", "/omni-video/kling-4.0", Reply({"data": {"id": "k9", "status": "submitted"}})),
        ("GET", "/tasks", Reply({"data": [{"id": "k9", "status": "succeeded", "usage": {"output_duration": "5"},
                                           "outputs": [{"type": "video", "url": "https://kling/clip.mp4"}]}]})),
    ])
    assert client.create(body()) == "k9"
    got = client.get("k9")
    assert got == {"status": "SUCCEEDED", "video_url": "https://kling/clip.mp4", "duration": 5.0, "message": None}
    assert client.session.sent[-1]["params"] == {"task_ids": "k9"}


def test_google_omni_runs_in_the_background_and_saves_the_clip(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    client = wan.GoogleVideo({}, tmp_path)
    req = client.request(body(first=True, ratio="16:9", resolution="720P"))
    assert [p["type"] for p in req["input"]] == ["image", "image", "image", "text"]
    assert req["input"][0]["data"] == "RklSU1Q=" and req["input"][-1]["text"].startswith("A 5-second shot.")
    assert req["response_format"] == {"type": "video", "resolution": "720p", "aspect_ratio": "16:9"}
    clip = base64.b64encode(b"MP4DATA").decode()
    client.session = FakeSession([("POST", "/interactions", Reply({"status": "completed", "steps": [
        {"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4", "data": clip}]}]}))])
    task = client.create(body())
    for _ in range(50):
        if (got := client.get(task))["status"] != "RUNNING":
            break
        time.sleep(0.05)
    assert got["status"] == "SUCCEEDED"
    client.download(got["video_url"], tmp_path / "out.mp4")
    assert (tmp_path / "out.mp4").read_bytes() == b"MP4DATA"
    assert wan.GoogleVideo({}, tmp_path).get(task)["status"] == "UNKNOWN"  # after a restart


def test_a_missing_key_says_where_to_put_it(tmp_path):
    with pytest.raises(wan.WanError, match="save it in Settings"):
        wan.make_client({"backend": "fal"}, tmp_path)


def test_each_service_has_its_own_price_and_videos(project_dir, monkeypatch):
    project = Project(project_dir)
    shot = project.shots[0]
    alibaba = build_request(project, shot, "draft", 1, backend="alibaba").key
    fal = build_request(project, shot, "draft", 1, backend="fal").key
    project.config["wan"]["fal"]["model"] = "bytedance/seedance-2.5/reference-to-video"
    seedance = build_request(project, shot, "draft", 1, backend="fal").key
    assert len({alibaba, fal, seedance}) == 3  # another service or model is another video
    assert project.price_per_second("480P", "fal") == pytest.approx(0.2205) and project.currency("fal") == "USD"
    assert project.price_per_second("720P", "google") == pytest.approx(0.07)
    project.config["pricing"]["by_backend"] = {"kling": {"currency": "USD", "720P": 0.2}}
    assert project.price_per_second("720P", "kling") == 0.2
    assert project.currency("alibaba") == "CNY"
    monkeypatch.setenv("FAL_KEY", "fal-test-key")
    plan = Renderer(project, "draft", backend="fal", log=lambda m: None)
    assert plan.currency == "USD" and plan.price == pytest.approx(0.2205)


def test_an_episode_chooses_its_video_model(tmp_path):
    from storyreel.app.api import App

    app = App(tmp_path / "films")
    series = app.new_series("S")["path"]
    ep = app.new_episode("E1", series)["path"]
    assert app.episode(ep)["backend"] == "alibaba" and "fal" in app.episode(ep)["backends"]
    assert app.choose_backend(ep, "kling")["backend"] == "kling"
    assert app.choose_backend(ep, "")["backend"] == "alibaba"
    with pytest.raises(Exception):
        app.choose_backend(ep, "midjourney")


def test_video_keys_are_saved_in_settings(tmp_path):
    from storyreel.app.api import App
    from storyreel.workspace import read_settings

    app = App(tmp_path / "films")
    out = app.save_settings({"video_keys": {"FAL_KEY": "fal-1234567890abcdef", "GEMINI_API_KEY": ""}})
    assert read_settings()["FAL_KEY"] == "fal-1234567890abcdef" and "GEMINI_API_KEY" not in read_settings()
    assert out["video_keys"]["FAL_KEY"].startswith("fal-1") and out["video_keys"]["GEMINI_API_KEY"] == ""


def test_claude_and_gemini_write_through_their_compatible_endpoints(monkeypatch):
    from storyreel import ai

    monkeypatch.setenv("STORYREEL_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    url, key, model = ai.llm_target()
    assert url == "https://api.anthropic.com/v1/chat/completions" and key == "sk-ant-test"
    assert model == "claude-sonnet-5-5"
    sent = {}

    class R:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "OK"}}]}

    monkeypatch.setattr(ai.requests, "post", lambda u, **kw: sent.update(url=u, **kw) or R())
    assert ai.chat("system", "hi") == "OK" and sent["json"]["max_tokens"] == 16000
    monkeypatch.setenv("STORYREEL_LLM_PROVIDER", "google")
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    assert ai.llm_target()[0] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    ai.chat("system", "hi")
    assert "max_tokens" not in sent["json"]  # only Claude needs it


def test_check_still_asks_alibabas_filter_when_claude_writes(project_dir, monkeypatch):
    from storyreel import check

    monkeypatch.setenv("STORYREEL_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-dash")
    monkeypatch.setenv("WAN_WORKSPACE_ID", "ws-1")
    url, key, _ = check._filter_target(Project(project_dir))
    assert "maas.aliyuncs.com" in url and key == "sk-dash"


def test_the_assistant_writes_the_narration_and_picks_a_video_model(tmp_path):
    from storyreel.app.api import App
    from storyreel.assistant import Assistant

    app = App(tmp_path / "films")
    series = app.new_series("S")["path"]
    ep = app.new_episode("E1", series)["path"]
    a = Assistant(app)
    assert a.t_set_script(ep, "שורה אחת.\nשורה שתיים.")["lines"] == 2
    assert (tmp_path / "films/S/E1/script.txt").read_text(encoding="utf-8").startswith("שורה אחת.")
    assert a.t_choose_video_model(ep, "fal")["video_model"] == "fal"
