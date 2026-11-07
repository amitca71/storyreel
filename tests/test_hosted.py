"""Storyreel on a server (e.g. a Hugging Face Space): the password, and projects as .zip files."""

import io
import json
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from storyreel.app.api import App, AppError
from storyreel.app.bundle import BundleError, davinci_zip, import_zip, zip_folder
from storyreel.app.server import make_handler, serve, session_token
from storyreel.review import QuietServer


def zipped(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_a_zipped_folder_comes_back_as_that_folder(tmp_path):
    data = zipped({"My film/series.yaml": b"title: x\n", "My film/ep1/project.yaml": b"title: one\n",
                   "__MACOSX/My film/._series.yaml": b"junk", "My film/.DS_Store": b"junk"})
    folder = import_zip(data, tmp_path, "whatever.zip")
    assert folder == tmp_path / "My film"
    assert (folder / "ep1" / "project.yaml").read_text() == "title: one\n"
    assert not (tmp_path / "__MACOSX").exists() and not (folder / ".DS_Store").exists()
    # Uploading it again never overwrites: the new copy gets a number.
    assert import_zip(data, tmp_path, "whatever.zip") == tmp_path / "My film 2"


def test_loose_files_go_into_a_folder_named_after_the_zip(tmp_path):
    folder = import_zip(zipped({"project.yaml": b"title: one\n", "shots.yaml": b"shots: []\n"}), tmp_path, "ep 3.zip")
    assert folder == tmp_path / "ep 3" and (folder / "shots.yaml").exists()


@pytest.mark.parametrize("name", ["../evil.txt", "/etc/evil.txt", "a/../../evil.txt"])
def test_unsafe_paths_are_refused(tmp_path, name):
    with pytest.raises(BundleError):
        import_zip(zipped({name: b"x"}), tmp_path / "ws", "x.zip")
    assert not (tmp_path / "evil.txt").exists()


def test_not_a_zip_is_refused(tmp_path):
    with pytest.raises(BundleError, match="isn't a .zip"):
        import_zip(b"hello", tmp_path, "x.zip")


def test_a_folder_downloads_with_everything_in_it(tmp_path):
    ep = tmp_path / "ep1"
    (ep / "renders").mkdir(parents=True)
    (ep / "project.yaml").write_text("title: one\n")
    (ep / "renders" / "S01.mp4").write_bytes(b"\x00video")
    buf = io.BytesIO()
    zip_folder(ep, buf)
    with zipfile.ZipFile(buf) as zf:
        assert sorted(zf.namelist()) == ["ep1/project.yaml", "ep1/renders/S01.mp4"]
        assert zf.getinfo("ep1/renders/S01.mp4").compress_type == zipfile.ZIP_STORED


def test_the_davinci_zip_points_at_its_own_files(tmp_path):
    ep = tmp_path / "series" / "ep1"
    (ep / "edit").mkdir(parents=True)
    clip = ep / "edit" / "S01.mp4"
    clip.write_bytes(b"clip")
    voice = tmp_path / "series" / "voice" / "narration take.m4a"
    voice.parent.mkdir()
    voice.write_bytes(b"voice")
    gone = tmp_path / "gone.mp3"
    timeline = ep / "ep1.fcpxml"
    timeline.write_text(f'<fcpxml><asset><media-rep src="{clip.as_uri()}"/></asset>'
                        f'<asset><media-rep src="{voice.as_uri()}"/></asset>'
                        f'<asset><media-rep src="{gone.as_uri()}"/></asset></fcpxml>')
    buf = io.BytesIO()
    notes = davinci_zip(timeline, ep, buf)
    with zipfile.ZipFile(buf) as zf:
        names = set(zf.namelist())
        text = zf.read("ep1/ep1.fcpxml").decode()
    assert {"ep1/ep1.fcpxml", "ep1/README.txt", "ep1/edit/S01.mp4", "ep1/media/narration take.m4a"} <= names
    assert 'src="edit/S01.mp4"' in text and 'src="media/narration%20take.m4a"' in text
    assert "file:" not in text.replace(gone.as_uri(), "") and str(tmp_path) not in text.replace(gone.as_uri(), "")
    assert notes == ["missing, so not in the zip: gone.mp3"]


def test_app_imports_and_downloads(tmp_path):
    app = App(tmp_path / "ws", hosted=True)
    r = app.import_zip("film.zip", zipped({"film/series.yaml": b"title: Film\n",
                                            "film/ep1/project.yaml": b"title: One\nseries: ../series.yaml\n"}))
    assert r["series"] == 1 and r["episodes"] == 1
    assert app.overview()["hosted"] is True
    buf = io.BytesIO()
    assert app.download(r["path"], buf) == "film.zip"
    with pytest.raises(AppError):
        app.import_zip("film.txt", b"x")
    with pytest.raises(AppError):
        app.download(str(tmp_path), io.BytesIO())  # outside the workspace


def test_a_server_needs_a_password(tmp_path):
    with pytest.raises(SystemExit, match="STORYREEL_PASSWORD"):
        serve(tmp_path, port=0, open_browser=False, host="0.0.0.0", password=None)


def test_hosted_server_asks_for_the_password_first(tmp_path):
    app = App(tmp_path / "ws", hosted=True)
    (app.workspace / "film").mkdir()
    (app.workspace / "film" / "project.yaml").write_text("title: One\n")
    token = session_token("open sesame")
    server = QuietServer(("127.0.0.1", 0), make_handler(app, token, "open sesame"))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, data=None, headers=None):
        req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        status, page = call("/")
        assert status == 200 and token not in page.decode() and 'name="hosted" content="1"' in page.decode()
        assert call("/api/overview")[0] == 401
        assert call("/media?path=film/project.yaml")[0] == 401
        assert call("/download?path=film")[0] == 401
        assert call("/api/series", b'{"name": "x"}')[0] == 401
        assert call("/api/login", b'{"password": "wrong"}')[0] == 403
        status, body = call("/api/login", b'{"password": "open sesame"}')
        assert status == 200 and json.loads(body)["token"] == token
        status, body = call("/api/overview", headers={"X-Storyreel-Token": token})
        assert status == 200 and json.loads(body)["hosted"] is True
        assert call(f"/media?path=film/project.yaml&t={token}") == (200, b"title: One\n")
        status, body = call(f"/download?path=film&t={token}")
        assert status == 200 and zipfile.ZipFile(io.BytesIO(body)).namelist() == ["film/project.yaml"]
        status, body = call("/api/import", zipped({"two/project.yaml": b"title: Two\n"}),
                            {"X-Storyreel-Token": token, "X-Filename": "two.zip", "Content-Type": "application/zip"})
        assert status == 200 and Path(json.loads(body)["path"]).name == "two"
    finally:
        server.shutdown()


def test_the_local_app_has_no_login(tmp_path):
    app = App(tmp_path / "ws")
    server = QuietServer(("127.0.0.1", 0), make_handler(app, "tok"))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert json.loads(urllib.request.urlopen(base + "/api/overview").read())["hosted"] is False
        req = urllib.request.Request(base + "/api/login", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 404
    finally:
        server.shutdown()
