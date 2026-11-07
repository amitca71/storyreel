import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from storyreel import media
from storyreel.project import Project
from storyreel.render import Renderer
from storyreel.wan import AlibabaWan


def quiet(_msg):
    pass


def test_fake_run_then_cached(project):
    r = Renderer(project, "draft", takes=2, log=quiet)
    plan = r.plan()
    assert [(i.shot.id, i.status) for i in plan] == [
        ("S01", "new"), ("S01", "new"), ("S02", "waits"), ("S02", "waits"), ("S03", "new"), ("S03", "new"),
    ]
    result = r.run()
    assert result == {"ok": 6, "failed": 0, "spent": pytest.approx(r.estimate(5) * 2 + r.estimate(4) * 4), "currency": "CNY"}
    chain = project.state.chosen("S02", "draft")
    assert chain["mode"] == "chain" and Path(project.path(chain["file"])).exists()

    again = Renderer(Project(project.root), "draft", takes=2, log=quiet)
    assert {i.status for i in again.plan()} == {"cached"}
    assert again.run()["spent"] == 0


def test_pick_changes_chained_shot(project):
    Renderer(project, "draft", takes=2, log=quiet).run()
    take2 = [j for j in project.state.succeeded("S01", "draft") if j["take"] == 2][0]
    project.state.pick("S01", "draft", take2["key"])
    plan = {(i.shot.id, i.take): i.status for i in Renderer(project, "draft", takes=2, log=quiet).plan()}
    assert plan[("S01", 1)] == "cached" and plan[("S02", 1)] == "new"


def test_budget_stops_submissions(project):
    r = Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], budget=2.0, log=quiet)
    result = r.run()  # each shot ~1.2-1.5 CNY at 480P: only one fits
    assert result["ok"] == 1 and result["failed"] == 1
    assert any(j["status"] == "SKIPPED_BUDGET" for j in project.state.jobs.values())


def test_final_pass_uses_picked_seed(project):
    Renderer(project, "draft", takes=2, log=quiet).run()
    take2 = [j for j in project.state.succeeded("S03", "draft") if j["take"] == 2][0]
    project.state.pick("S03", "draft", take2["key"])
    final = Renderer(project, "final", shot_ids=["S03"], log=quiet)
    req = final.requests_for(project.shot("S03"))[0]
    assert req.seed == take2["seed"] and req.resolution == "1080P"


# -- Alibaba client against a local mock of the Model Studio API ---------------

class MockWan:
    def __init__(self, video: Path, fail_first: bool = False, refuse: bool = False, invalid: bool = False,
                 bad_key: bool = False, gateway_error: bool = False):
        self.video = video
        self.bad_key = bad_key
        self.gateway_error = gateway_error
        self.fail_first = fail_first
        self.refuse = refuse
        self.invalid = invalid
        self.creates: list[dict] = []
        self.polls: dict[str, int] = {}
        mock = self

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
                mock.creates.append({"headers": dict(self.headers), "body": body})
                if self.headers.get("X-DashScope-Async") != "enable":
                    return self._json({"code": "InvalidParameter", "message": "sync not supported"}, 400)
                if mock.bad_key:
                    return self._json({"code": "InvalidApiKey", "message": "Invalid API-key provided."}, 401)
                if mock.gateway_error:  # the task may or may not exist now
                    return self._json({"message": "bad gateway"}, 502)
                task = f"t{len(mock.creates)}"
                self._json({"output": {"task_id": task, "task_status": "PENDING"}, "request_id": "r"})

            def do_GET(self):
                if self.path.startswith("/video/"):
                    data = mock.video.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                task = self.path.rsplit("/", 1)[-1]
                n = mock.polls[task] = mock.polls.get(task, 0) + 1
                if n == 1:
                    return self._json({"output": {"task_id": task, "task_status": "RUNNING"}})
                if mock.invalid:
                    return self._json({"output": {"task_id": task, "task_status": "FAILED", "message":
                                       'Error validating image resolution: {"code": "InvalidParameter"}'}})
                if mock.refuse:
                    return self._json({"output": {"task_id": task, "task_status": "FAILED",
                                                  "message": "Green net check rejected text (input)"}})
                if mock.fail_first and task == "t1":
                    return self._json({"output": {"task_id": task, "task_status": "FAILED", "message": "boom"}})
                url = f"http://127.0.0.1:{mock.port}/video/{task}.mp4"
                self._json({"output": {"task_id": task, "task_status": "SUCCEEDED", "video_url": url},
                            "usage": {"output_video_duration": 5.0}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def mock_wan(project_dir, monkeypatch, tmp_path_factory):
    video = media.placeholder_video(tmp_path_factory.mktemp("v") / "clip.mp4", 5, 320, 240, "mock")
    servers = []

    def start(**kw):
        m = MockWan(video, **kw)
        servers.append(m)
        cfg = (project_dir / "project.yaml").read_text().replace("backend: fake", "backend: alibaba")
        (project_dir / "project.yaml").write_text(cfg)
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
        p = Project(project_dir)
        p.config["wan"].update(base_url=f"http://127.0.0.1:{m.port}", poll_seconds=0.01)
        return m, p

    yield start
    for m in servers:
        m.close()


def test_alibaba_request_shape_and_retry(mock_wan):
    mock, project = mock_wan(fail_first=True)
    result = Renderer(project, "draft", takes=1, shot_ids=["S01"], log=quiet).run()
    assert result["ok"] == 1
    assert len(mock.creates) == 2  # FAILED task retried once
    first = mock.creates[0]
    assert first["headers"]["Authorization"] == "Bearer test-key"
    assert first["body"]["model"] == "wan3.0-video"
    assert first["body"]["parameters"]["resolution"] == "480P"
    job = project.state.chosen("S01", "draft")
    assert job["task_id"] == "t2" and job["cost"] == pytest.approx(5 * project.price_per_second("480P"), abs=1e-3)


def test_resume_polls_saved_task_instead_of_paying_again(mock_wan):
    mock, project = mock_wan()
    r = Renderer(project, "draft", takes=1, shot_ids=["S01"], log=quiet)
    req = r.requests_for(project.shot("S01"))[0]
    # Simulate a run that created the task and then crashed.
    task = AlibabaWan(project.config["wan"]).create(req.body)
    project.state.update_job(req.key, shot="S01", **{"pass": "draft"}, take=1, status="PENDING",
                             task_id=task, submitted=time.time())
    assert r.plan()[0].status == "resume"
    r.run()
    assert len(mock.creates) == 1
    assert project.state.chosen("S01", "draft")["task_id"] == task


def test_content_refusal_is_not_retried(mock_wan):
    mock, project = mock_wan(refuse=True)
    logs = []
    result = Renderer(project, "draft", takes=1, shot_ids=["S01"], log=logs.append).run()
    assert result["ok"] == 0 and len(mock.creates) == 1
    assert any("content filter" in line for line in logs)


def test_invalid_request_is_not_retried(mock_wan):
    mock, project = mock_wan(invalid=True)
    logs = []
    assert Renderer(project, "draft", takes=1, shot_ids=["S01"], log=logs.append).run()["ok"] == 0
    assert len(mock.creates) == 1 and any("retrying won't help" in line for line in logs)


def test_one_take_per_shot_by_default(project):
    assert {i.take for i in Renderer(project, "draft", log=quiet).plan()} == {1}


def test_bad_key_stops_the_run_and_says_where_the_key_came_from(mock_wan):
    mock, project = mock_wan(bad_key=True)
    project.config["wan"]["concurrency"] = 1
    lines = []
    result = Renderer(project, "draft", takes=1, log=lines.append).run()
    assert len(mock.creates) == 1  # the other shots are never sent
    assert result["ok"] == 0 and result["spent"] == 0
    out = "\n".join(lines)
    assert "no more shots are sent" in out and "key used:" in out
    assert "your terminal" in out and f"127.0.0.1:{mock.port}" in out


def test_plan_prints_the_exact_prompts(project, capsys):
    from storyreel import cli

    assert cli.main(["-p", str(project.root), "plan", "--prompts", "--shots", "S01,S02"]) == 0
    out = capsys.readouterr().out
    assert "===== S01: the exact text sent to Wan =====" in out and "Style: Flat 2D animation." in out
    assert "===== S02" in out and "not ready" in out  # a chain shot waits for S01's render


def test_show_prints_one_shot(project, capsys):
    from storyreel import cli

    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=quiet).run()
    assert cli.main(["-p", str(project.root), "show", "s01", "--prompt"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("S01  0.00–") and "Action:" in out
    assert "draft takes of this version:" in out and "<- used" in out
    assert "===== the exact text sent to Wan =====" in out


def test_confirmation_survives_hebrew_keyboard(monkeypatch, capsys):
    import io
    import sys

    from storyreel import cli

    for raw, expected in ((b"y\n", True), ("ט\n".encode(), True), ("כן\n".encode(), True),
                          (b"\xd7\n", False), (b"n\n", False), (b"\n", False)):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
        assert cli.ask_yes("go? ") is expected


def test_keep_adopts_existing_takes_after_the_bible_changes(project, capsys):
    from storyreel import cli
    from storyreel.render import current_choice

    Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=quiet).run()
    spent = sum(j.get("cost", 0) for j in project.state.jobs.values())
    import yaml
    cfg = yaml.safe_load((project.root / "project.yaml").read_text())
    cfg["style"]["text"] = "Watercolour."  # every shot changes
    (project.root / "project.yaml").write_text(yaml.safe_dump(cfg))

    changed = Project(project.root)
    assert current_choice(changed, changed.shot("S01"), "draft") is None
    assert cli.main(["-p", str(project.root), "keep", "--all", "--except", "S03"]) == 0
    assert "S01: keeping t1" in capsys.readouterr().out

    after = Project(project.root)
    kept = current_choice(after, after.shot("S01"), "draft")
    assert kept and after.path(kept["file"]).exists()
    assert current_choice(after, after.shot("S03"), "draft") is None  # left out: renders again
    plan = {(i.shot.id, i.take): i.status for i in Renderer(after, "draft", takes=1, log=quiet).plan()}
    assert plan[("S01", 1)] == "cached" and plan[("S03", 1)] == "new"
    assert sum(j.get("cost", 0) for j in after.state.jobs.values()) == pytest.approx(spent)


def test_task_creation_is_not_repeated_after_an_ambiguous_failure(mock_wan):
    mock, project = mock_wan(gateway_error=True)
    lines = []
    result = Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lines.append).run()
    assert len(mock.creates) == 1  # a 502 may mean the task exists: sending it again could bill twice
    assert result["ok"] == 0 and "may have reached Alibaba" in "\n".join(lines)


def test_finished_task_without_its_download_is_not_cached(project):
    r = Renderer(project, "draft", takes=1, shot_ids=["S01"], log=quiet)
    req = r.requests_for(project.shot("S01"))[0]
    project.state.update_job(req.key, shot="S01", **{"pass": "draft"}, take=1, status="SUCCEEDED",
                             task_id="t1", submitted=time.time(), video_url="http://x/v.mp4",
                             message="download failed: timeout")
    assert r.plan()[0].status == "resume"  # collect the video again, don't treat it as done
    assert project.state.succeeded("S01", "draft") == []


def test_keep_rejects_unknown_shots_in_except(project, capsys):
    from storyreel import cli

    assert cli.main(["-p", str(project.root), "keep", "--all", "--except", "S9"]) == 2
    assert "don't exist: S9" in capsys.readouterr().err


def test_the_same_episode_in_two_formats(project):
    from storyreel.export import export_fcpxml
    from storyreel.render import current_choice, current_takes

    Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=quiet).run()
    vertical = Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=quiet, resolution="720P", ratio="9:16")
    assert {i.status for i in vertical.plan()} == {"new"}  # a new format is its own set of videos
    assert vertical.estimate(5) == pytest.approx(5 * project.price_per_second("720P"))
    vertical.run()

    shot = project.shot("S01")
    wide, tall = current_choice(project, shot, "draft"), current_choice(project, shot, "draft", "720P", "9:16")
    assert wide["key"] != tall["key"] and tall["ratio"] == "9:16" and tall["resolution"] == "720P"
    info = media.probe(project.path(tall["file"]))
    assert info["height"] > info["width"]
    assert len(current_takes(project, shot, "draft")) == 1  # the 16:9 list doesn't show the vertical take

    project.state.pick("S01", "draft@720P@9:16", tall["key"])
    assert current_choice(project, shot, "draft")["key"] == wide["key"]  # picks stay per format
    out, _ = export_fcpxml(project, resolution="720P", ratio="9:16")
    assert out.name.endswith("-9x16-720P.fcpxml")


def test_renders_of_a_shot_are_numbered_in_order(project):
    from storyreel.render import Renderer

    Renderer(project, "draft", takes=2, shot_ids=["S01"], log=lambda m: None).run()
    shot = project.shot("S01")
    shot.action = "walks faster"  # a new version: its take 1 is the shot's third render
    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lambda m: None).run()
    done = sorted(project.state.succeeded("S01", "draft"), key=lambda j: j["number"])
    assert [j["number"] for j in done] == [1, 2, 3] and [j["take"] for j in done] == [1, 2, 1]
    assert [j["file"].split("/")[-1][:6] for j in done] == ["S01_01", "S01_02", "S01_03"]
    # Rendering again what's already there gives no new number.
    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lambda m: None).run()
    assert project.state.next_number("S01", "draft") == 4


def test_renders_made_before_numbering_are_numbered_by_age(project):
    state = project.state
    state.update_job("old1", shot="S01", **{"pass": "draft"}, file="renders/draft/a.mp4", status="SUCCEEDED", submitted=1)
    state.update_job("old2", shot="S01", **{"pass": "draft"}, file="renders/draft/b.mp4", status="SUCCEEDED", submitted=2)
    assert [state.render_number(state.get_job(k)) for k in ("old1", "old2")] == [1, 2]
    assert state.next_number("S01", "draft") == 3


def test_stop_cancels_waiting_tasks_and_sends_nothing_more(project, monkeypatch):
    import threading
    import time

    from storyreel.render import Renderer

    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "3")  # practice tasks wait in the "queue" for 3 s
    project.config["wan"]["concurrency"] = 1          # one at a time: the others aren't sent yet
    lines = []
    r = Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=lines.append)
    out = {}
    t = threading.Thread(target=lambda: out.update(r.run())); t.start()
    time.sleep(0.8)
    r.cancel()
    t.join(10)
    assert not t.is_alive() and out["ok"] == 0 and out["spent"] == 0
    jobs = list(project.state.jobs.values())
    assert [j["status"] for j in jobs] == ["CANCELED"] and not jobs[0].get("file")
    assert any("not charged" in l for l in lines)
    # The next render makes them normally.
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    assert Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=lambda m: None).run()["ok"] == 2


def test_the_app_stops_a_render(tmp_path, monkeypatch):
    import time

    from storyreel.app.api import App
    from storyreel.workspace import load_yaml, save_yaml

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "3")
    app = App(tmp_path / "films")
    series = app.new_series("S")["path"]
    d = load_yaml(f"{series}/series.yaml"); d["wan"]["backend"] = "fake"; save_yaml(f"{series}/series.yaml", d)
    ep = app.new_episode("E", series)["path"]
    app.save_shots(ep, [{"id": "S01", "start": 0, "end": 4, "action": "a"}])
    job = app.render(ep)
    time.sleep(0.8)
    assert app.stop(job["id"]) == {"ok": True}
    for _ in range(50):
        if app.job(job["id"])["status"] != "running":
            break
        time.sleep(0.2)
    assert app.job(job["id"])["status"] == "stopped"


def test_keep_from_another_shot_and_undo(project, project_dir):
    import yaml

    from storyreel.project import Project
    from storyreel.render import Renderer, current_choice, keep_take, undo_keep

    Renderer(project, "draft", takes=1, log=lambda m: None).run()
    s03_file = current_choice(project, project.shot("S03"), "draft")["file"]
    data = yaml.safe_load((project_dir / "shots.yaml").read_text())
    for s in data["shots"]:
        s["action"] = (s.get("action") or "") + " Changed."
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(data))
    project = Project(project_dir)

    assert keep_take(project, project.shot("S01"), source="S03")["file"] == s03_file  # S03's take, now S01's
    assert current_choice(project, project.shot("S01"), "draft")["file"] == s03_file
    assert keep_take(project, project.shot("S03"))  # its own old take
    assert undo_keep(project, project.shot("S03"))
    assert current_choice(project, project.shot("S03"), "draft") is None  # renders again
    assert Renderer(project, "draft", takes=1, log=lambda m: None).plan()[2].status == "new"
