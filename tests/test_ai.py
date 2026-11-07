import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.conftest import make_image
from storyreel import ai
from storyreel.app.api import App
from storyreel.project import ProjectError
from storyreel.workspace import load_yaml


class FakeAlibaba:
    """Chat completions and async text-to-image, the way Model Studio answers them."""

    def __init__(self, png: bytes, chat_reply: dict | None = None, refuse_picture: bool = False):
        self.png, self.chat_reply, self.refuse_picture = png, chat_reply or {}, refuse_picture
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, data, code=200):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                if self.path.endswith("/chat/completions"):
                    return self._json({"choices": [{"message": {"content": "Sure:\n" + json.dumps(fake.chat_reply)}}]})
                if fake.refuse_picture:
                    return self._json({"code": "DataInspectionFailed", "message": "Input data may contain inappropriate content."}, 400)
                return self._json({"output": {"task_id": "img1", "task_status": "PENDING"}})

            def do_GET(self):
                if self.path == "/picture.png":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(fake.png)))
                    self.end_headers()
                    return self.wfile.write(fake.png)
                url = f"http://127.0.0.1:{fake.port}/picture.png"
                self._json({"output": {"task_status": "SUCCEEDED",
                                       "choices": [{"message": {"content": [{"image": url, "type": "image"}]}}]}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    make_image(tmp_path / "pic.png")
    servers = []

    def start(**kw):
        f = FakeAlibaba((tmp_path / "pic.png").read_bytes(), **kw)
        servers.append(f)
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
        monkeypatch.setattr(ai, "alibaba_base", lambda: f.base)
        return f

    yield start
    for f in servers:
        f.server.shutdown()


def test_story_becomes_suggested_characters_and_places(fake):
    f = fake(chat_reply={
        "characters": [{"name": "Mira", "key": "Mira!", "looks": "A  lighthouse keeper\\nin her 50s.", "story": "Keeps the light."},
                       {"name": "Mira again", "key": "mira", "looks": "duplicate"},
                       {"name": "Tom", "key": "me", "looks": "already in the series"}],
        "places": [{"name": "The lamp room", "key": "lamp_room", "description": "A round room of glass."}]})
    out = ai.extract_bible("When Mira came to the island the light was dark. " * 3, {"me": {"name": "Tom"}}, {})
    assert out["characters"] == [{"key": "mira", "name": "Mira", "looks": "A lighthouse keeper\\nin her 50s.", "story": "Keeps the light."}]
    assert out["places"] == [{"key": "lamp_room", "name": "The lamp room", "description": "A round room of glass."}]
    sent = f.requests[0]
    assert sent["path"] == "/compatible-mode/v1/chat/completions" and sent["body"]["model"] == "qwen3.8-max"
    assert "Already in the series" in sent["body"]["messages"][1]["content"] and "character me: Tom" in sent["body"]["messages"][1]["content"]
    with pytest.raises(ProjectError, match="a bit more"):
        ai.extract_bible("too short")


def test_picture_from_a_description(fake, tmp_path):
    f = fake()
    dest = ai.generate_picture(ai.character_picture_prompt("Ink style.", "Mira", "A keeper."), tmp_path / "out/mira.png",
                               poll_seconds=0.01)
    assert dest.read_bytes() == (tmp_path / "pic.png").read_bytes()
    req = f.requests[0]
    assert req["path"] == "/api/v1/services/aigc/image-generation/generation"
    assert req["headers"]["X-DashScope-Async"] == "enable"
    text = req["body"]["input"]["messages"][0]["content"][0]["text"]
    assert text.startswith("Ink style. Character reference picture of Mira: A keeper.") and "plain light grey" in text
    assert req["body"]["parameters"]["n"] == 1 and req["body"]["model"] == "wan2.6-t2i"
    assert "photorealistic" in req["body"]["parameters"]["negative_prompt"]


KATLOT_STYLE = ("Graphic-novel illustration brought to life, like a hand-inked comic book: confident black ink "
                "outlines, fine crosshatching and gritty texture in the shadows, painted colour with realistic "
                "lighting and natural human proportions, detailed lived-in environments. Muted earthy palette: "
                "institutional green-and-cream prison walls with peeling paint, pale Jerusalem stone, grey concrete. "
                "A documentary memoir with dark satirical touches. No photorealism, no 3D, no anime.")


def test_only_how_it_is_drawn_goes_into_a_picture_prompt():
    style = ai.drawing_style(KATLOT_STYLE)
    assert style.startswith("Graphic-novel illustration") and style.endswith("detailed lived-in environments.")
    assert "Jerusalem" not in style and "photorealism" not in style  # places and "no ..." stay out
    assert ai.drawing_style("Flat 2D. No anime. Bold colours.") == "Flat 2D. Bold colours."


def test_picture_in_the_style_of_the_series_pictures(fake, tmp_path):
    import base64
    import subprocess

    f = fake()
    cutout = tmp_path / "cutout.png"  # a transparent cut-out, like the series' character pictures
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red@0.5:s=300x400,format=rgba",
                    "-frames:v", "1", str(cutout)], check=True)
    prompt = ai.character_picture_prompt(KATLOT_STYLE, "Mishel", "A very thin man around 40.", with_references=True)
    ai.generate_picture(prompt, tmp_path / "out.png", references=[cutout, tmp_path / "pic.png"], poll_seconds=0.01)
    body = f.requests[0]["body"]
    content = body["input"]["messages"][0]["content"]
    assert body["model"] == "wan2.6-image" and body["parameters"]["enable_interleave"] is False
    assert content[0]["text"].startswith("Draw a NEW person in exactly the same illustration style")
    assert [c["image"][:23] for c in content[1:]] == ["data:image/jpeg;base64,"] * 2
    jpeg = base64.b64decode(content[1]["image"].split(",", 1)[1])
    assert jpeg[:3] == b"\xff\xd8\xff"  # JPEG: the transparency was flattened


def test_refused_picture_says_why(fake, tmp_path):
    fake(refuse_picture=True)
    with pytest.raises(ProjectError, match="refused: DataInspectionFailed"):
        ai.generate_picture("x", tmp_path / "x.png", poll_seconds=0.01)


def test_app_suggests_a_picture_and_adds_it(fake, tmp_path, monkeypatch):
    fake()
    monkeypatch.setattr(ai, "generate_picture", _fast(ai.generate_picture))
    app = App(tmp_path / "films")
    series = app.new_series("Show")["path"]
    app.save_bible(series, {"characters": {"mira": {"name": "Mira", "description": "A keeper in her 50s.", "images": []}}})
    job = app.suggest_picture(series, "character", "mira")
    for _ in range(200):
        if app.job(job["id"])["status"] != "running":
            break
        time.sleep(0.05)
    assert app.job(job["id"])["status"] == "done"
    images = load_yaml(f"{series}/series.yaml")["characters"]["mira"]["images"]
    assert len(images) == 1 and images[0].startswith("refs/characters/mira/suggested_")



def test_the_series_pictures_chosen_as_style_references(tmp_path):
    for rel in ("refs/a/front.jpg", "refs/b/cutout/front.png", "refs/c/one.png", "refs/style/wall.jpg"):
        make_image(tmp_path / rel)
    bible = {"characters": {"a": {"images": ["refs/a/front.jpg"]}, "b": {"images": ["refs/b/cutout/front.png"]},
                            "c": {"images": ["refs/c/one.png", "refs/c/two.png"]}, "new": {"images": []},
                            "missing": {"images": ["refs/nowhere.png"]}},
             "locations": {"street": {"images": ["refs/c/one.png"]}, "hall": {"images": []}},
             "style": {"images": ["refs/style/wall.jpg"]}}
    refs = App._style_references(tmp_path, bible, "characters", "new")
    assert [p.relative_to(tmp_path).as_posix() for p in refs] == ["refs/b/cutout/front.png", "refs/a/front.jpg",
                                                                  "refs/c/one.png"]
    assert [p.name for p in App._style_references(tmp_path, bible, "locations", "hall")] == ["one.png", "wall.jpg"]
    assert App._style_references(tmp_path, {"characters": {"new": {}}, "locations": {}, "style": {}},
                                 "characters", "new") == []


def test_settings_choose_the_writing_ai(tmp_path, monkeypatch):
    app = App(tmp_path / "films")
    s = app.save_settings({"llm_provider": "openai", "llm_model": "gpt-4.1-mini", "openai_key": "sk-openai-123456789"})
    assert s["llm_provider"] == "openai" and s["openai_key"].startswith("sk-op")
    url, key, model = ai.llm_target()
    assert url == "https://api.openai.com/v1/chat/completions" and key == "sk-openai-123456789" and model == "gpt-4.1-mini"


def _fast(fn):
    def wrapper(*a, **kw):
        kw["poll_seconds"] = 0.01
        return fn(*a, **kw)
    return wrapper


def test_photos_are_read_by_the_first_vision_model_the_region_has(tmp_path, monkeypatch):
    """Frankfurt has qwen3-vl-plus but not every other vision model: a model the region lacks is skipped."""
    from storyreel import ai

    photo = tmp_path / "p.png"
    photo.write_bytes(b"\x89PNG")
    monkeypatch.setattr(ai, "llm_target", lambda: ("https://ws.eu-central-1.example/v1/chat/completions", "k", "qwen3.8-max"))
    monkeypatch.setattr(ai, "llm_settings", lambda: {"provider": "alibaba", "model": "qwen3.8-max"})
    monkeypatch.delenv("STORYREEL_VISION_MODEL", raising=False)
    monkeypatch.setattr(ai, "_vision_found", {})
    tried = []

    class R:
        def __init__(self, code, body):
            self.status_code, self._body, self.text = code, body, str(body)

        def json(self):
            return self._body

    def post(url, headers, timeout, json):
        tried.append(json["model"])
        if json["model"] == "qwen3-vl-flash":
            return R(200, {"choices": [{"message": {"content": "a girl with long curls"}}]})
        return R(404, {"error": {"code": "model_not_found", "message": "The model does not exist."}})

    monkeypatch.setattr(ai.requests, "post", post)
    assert ai.describe_image(photo, "who?") == "a girl with long curls"
    assert tried == ["qwen3-vl-plus", "qwen3-vl-flash"]
    tried.clear()
    ai.describe_image(photo, "who?")
    assert tried == ["qwen3-vl-flash"]  # remembered: no more misses

    monkeypatch.setattr(ai, "_vision_found", {})
    monkeypatch.setattr(ai.requests, "post", lambda *a, **kw: R(404, {"error": {"code": "model_not_found"}}))
    with pytest.raises(ai.ProjectError, match="no picture-reading model is available"):
        ai.describe_image(photo, "who?")
