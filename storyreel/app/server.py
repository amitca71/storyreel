"""The app's web server: serves the page and turns its requests into App calls.

On your computer it listens on 127.0.0.1 only. Every change (POST) must carry the token printed
into the page and come from the page's own origin, so other websites can't drive it.

On a server (`storyreel app --host 0.0.0.0`, e.g. a Hugging Face Space) it asks for a password
(STORYREEL_PASSWORD) first: the page gets its token only after logging in, and then every request,
reading ones included, must carry it. Without a password it refuses to start there, because anyone
who found the address could spend your money.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import secrets
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler
from importlib import resources
from pathlib import Path

from ..project import ProjectError
from ..review import QuietServer, parse_range, same_origin
from .api import App, AppError

MAX_UPLOAD = 500 * 1024 * 1024
MAX_PROJECT_UPLOAD = 2 * 1024**3  # a zipped project, renders and all
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
OPEN_PATHS = {"/", "/app.js", "/app.css"}  # the page itself; everything else needs the token when hosted


def session_token(password: str) -> str:
    """The token a hosted page gets after logging in. It comes from the password, so it outlives a
    restart (↻ Reload) and changes when the password does."""
    return hashlib.sha256(b"storyreel-app-session:" + password.encode()).hexdigest()


def _static(name: str) -> bytes:
    return (resources.files("storyreel.app") / "static" / name).read_bytes()


def make_handler(app: App, token: str, password: str | None = None):
    hosted = password is not None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        # -- responses -----------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _error(self, message: str, code: int = 400) -> None:
            self._json({"error": message}, code)

        def _authorized(self, q: dict) -> bool:
            sent = self.headers.get("X-Storyreel-Token") or q.get("t") or ""
            return hmac.compare_digest(sent.encode(), token.encode())

        def _login_needed(self) -> None:
            self._json({"error": "log in first", "login": True}, 401)

        # -- GET -------------------------------------------------------------
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            if url.path == "/":
                page = _static("index.html").decode().replace("__TOKEN__", "" if hosted else token)
                page = page.replace("__HOSTED__", "1" if hosted else "")
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            if url.path in ("/app.js", "/app.css"):
                ctype = "text/javascript" if url.path.endswith(".js") else "text/css"
                return self._send(200, _static(url.path[1:]), f"{ctype}; charset=utf-8")
            if hosted and url.path not in OPEN_PATHS and not self._authorized(q):
                return self._login_needed()
            if url.path == "/media":
                return self._media(q.get("path", ""))
            if url.path == "/download":
                return self._download(q)
            routes = {
                "/api/overview": lambda: app.overview(),
                "/api/bible": lambda: app.bible(q.get("path")),
                "/api/episode": lambda: app.episode(q.get("path")),
                "/api/plan": lambda: app.plan(q.get("path"), q.get("pass", "draft"), _list(q.get("shots")),
                                              _int(q.get("takes")), q.get("resolution"), q.get("ratio")),
                "/api/job": lambda: app.job(q.get("id", ""), int(q.get("since", 0))),
                "/api/takes": lambda: app.takes(q.get("path"), q.get("pass", "draft"), q.get("resolution"), q.get("ratio")),
                "/api/story": lambda: app.story(q.get("path")),
                "/api/comic": lambda: app.comic(q.get("path")),
                "/api/assistant": lambda: app.assistant_history(),
                "/api/git": lambda: app.git_status(q.get("path")),
            }
            if url.path not in routes:
                return self._send(404, b"not found", "text/plain")
            self._call(routes[url.path])

        do_HEAD = do_GET

        def _media(self, path: str) -> None:
            try:
                file = app.resolve(path)
            except AppError:
                return self._send(404, b"not found", "text/plain")
            if not file.is_file():
                return self._send(404, b"not found", "text/plain")
            size = file.stat().st_size
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                span = parse_range(rng, size)
                if span is None:
                    return self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                start, end = span
                with open(file, "rb") as f:
                    f.seek(start)
                    body = f.read(end - start + 1)
                return self._send(206, body, ctype, {"Content-Range": f"bytes {start}-{end}/{size}",
                                                     "Accept-Ranges": "bytes", **_named(file)})
            self._send(200, file.read_bytes(), ctype, {"Accept-Ranges": "bytes", **_named(file)})

        def _download(self, q: dict) -> None:
            """A folder, or an episode's DaVinci timeline with its files, as a .zip."""
            with tempfile.TemporaryFile() as tmp:
                try:
                    if q.get("kind") == "davinci":
                        name = app.davinci_download(q.get("path"), tmp, q.get("use", "best"), q.get("resolution"),
                                                    q.get("ratio"))
                    else:
                        name = app.download(q.get("path"), tmp)
                except (AppError, ProjectError) as e:
                    return self._error(str(e))
                size = tmp.tell()
                tmp.seek(0)
                quoted = urllib.parse.quote(name)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
                self.end_headers()
                try:
                    while chunk := tmp.read(1024 * 1024):
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

        # -- POST ------------------------------------------------------------
        def do_POST(self):
            if not same_origin(self.headers):
                return self._error("this request didn't come from the app's own page", 403)
            url = urllib.parse.urlparse(self.path)
            if url.path == "/api/login":
                return self._login()
            if hosted and not self._authorized({}):
                return self._login_needed()
            if self.headers.get("X-Storyreel-Token") != token:
                # Most often a tab left open from before Storyreel was restarted: the page reloads.
                return self._json({"error": "Storyreel was restarted since this page opened, so nothing was "
                                            "saved. Reloading the page: please do it again.", "reload": True}, 403)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            length = int(self.headers.get("Content-Length") or 0)
            if url.path == "/api/import" and length > MAX_PROJECT_UPLOAD:
                return self._error("that zip is too big (over 2 GB)", 413)
            if url.path != "/api/import" and length > MAX_UPLOAD:
                return self._error("that file is too big (over 500 MB)", 413)
            raw = self.rfile.read(length) if length else b""
            if url.path == "/api/import":
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
                return self._call(lambda: app.import_zip(name, raw))
            if url.path == "/api/assistant/attach":
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
                return self._call(lambda: app.assistant_attach(name, raw))
            if url.path == "/api/upload":
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
                return self._call(lambda: app.upload(q.get("path"), q.get("kind", ""), q.get("key", ""), name, raw))
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._error("the request wasn't valid JSON")
            routes = {
                "/api/settings": lambda: app.save_settings(body),
                "/api/llm-test": lambda: app.test_llm(),
                "/api/extract": lambda: app.extract(body.get("path"), body.get("story", "")),
                "/api/picture": lambda: app.suggest_picture(body.get("path"), body.get("kind", ""), body.get("key", ""),
                                                            body.get("style"), body.get("match_others", True) is not False),
                "/api/picture-from-photo": lambda: app.picture_from_photo(body.get("path"), body.get("key", ""),
                                                                          body.get("photo", ""), body.get("style")),
                "/api/series": lambda: app.new_series(body.get("name", "")),
                "/api/episode": lambda: app.new_episode(body.get("name", ""), body.get("series")),
                "/api/bible": lambda: app.save_bible(body.get("path"), body),
                "/api/shots": lambda: app.save_shots(body.get("path"), body.get("shots") or []),
                "/api/split": lambda: app.split(body.get("path"), body.get("source", ""), body.get("language"),
                                                bool(body.get("force")), bool(body.get("per_line"))),
                "/api/direct": lambda: app.direct(body.get("path"), bool(body.get("overwrite"))),
                "/api/outside": lambda: app.outside_instructions(body.get("path"), body.get("source", "")),
                "/api/outside-import": lambda: app.outside_import(body.get("path"), body.get("source", ""),
                                                                  body.get("answer", "")),
                "/api/assistant": lambda: app.assistant_send(body.get("text", ""), body.get("files") or [],
                                                             body.get("page", "")),
                "/api/assistant/approve": lambda: app.assistant_approve(body.get("id", "")),
                "/api/assistant/decline": lambda: app.assistant_decline(body.get("id", "")),
                "/api/assistant/reset": lambda: app.assistant_reset(),
                "/api/git/save": lambda: app.git_save(body.get("path"), body.get("message", ""), bool(body.get("force"))),
                "/api/episode-style": lambda: app.choose_style(body.get("path"), body.get("style", "")),
                "/api/comic-draw": lambda: app.draw_comic(body.get("path"), body.get("shots") or None,
                                                          bool(body.get("again"))),
                "/api/comic-page": lambda: app.comic_page(body.get("path")),
                "/api/episode-backend": lambda: app.choose_backend(body.get("path"), body.get("backend", "")),
                "/api/restart": lambda: restart(app),
                "/api/stop": lambda: app.stop(body.get("id", "")),
                "/api/edit-folder": lambda: app.show_edit_folder(body.get("path"), body.get("resolution"),
                                                                 body.get("ratio")),
                "/api/script": lambda: app.save_script(body.get("path"), body.get("text", "")),
                "/api/prompts": lambda: app.write_prompts(body.get("path"), body.get("shots"), bool(body.get("again"))),
                "/api/render": lambda: app.render(body.get("path"), body.get("pass", "draft"), body.get("shots"),
                                                  _int(body.get("takes")), body.get("resolution"), body.get("ratio")),
                "/api/pick": lambda: app.pick(body.get("path"), body.get("shot", ""), body.get("pass", "draft"),
                                              body.get("key", ""), body.get("resolution"), body.get("ratio")),
                "/api/keep": lambda: app.keep(body.get("path"), body.get("shots") or [], body.get("resolution"),
                                              body.get("ratio")),
                "/api/movie": lambda: app.movie(body.get("path"), body.get("use", "best"), body.get("resolution"),
                                                body.get("ratio"), body.get("subtitles", False)),
                "/api/export": lambda: app.export(body.get("path"), body.get("use", "best"), body.get("resolution"),
                                                  body.get("ratio")),
            }
            if url.path not in routes:
                return self._send(404, b"not found", "text/plain")
            self._call(routes[url.path])

        def _login(self) -> None:
            if not hosted:
                return self._send(404, b"not found", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(min(length, 10_000)) or b"{}")
            except ValueError:
                body = {}
            if not hmac.compare_digest(str(body.get("password", "")).encode(), password.encode()):
                time.sleep(1)  # slows down guessing
                return self._error("wrong password", 403)
            self._json({"token": token})

        def _call(self, fn) -> None:
            try:
                self._json(fn())
            except (AppError, ProjectError) as e:
                self._error(str(e))
            except Exception as e:  # keep the app alive and say what happened
                self._error(f"{type(e).__name__}: {e}", 500)

    return Handler


def _named(file: Path) -> dict:
    """Downloads keep the file's real name (not "media")."""
    quoted = urllib.parse.quote(file.name)
    return {"Content-Disposition": f"inline; filename*=UTF-8''{quoted}"}


def _list(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def restart(app: App) -> dict:
    """Reload: Storyreel starts again in place, with its newest installed version and every file and
    setting read afresh; the page reloads itself once it's back."""
    running = app.busy()
    if running:
        what = {"render": "videos are being made", "split": "the recording is being split",
                "picture": "a picture is being drawn"}
        raise AppError(f"wait a moment: {', '.join(what.get(k, k) for k in running)}. "
                       "(To refresh only the page, press Cmd+R.)")
    threading.Timer(0.4, _start_again).start()  # after this answer has gone out
    return {"ok": True}


def _start_again() -> None:
    import os
    import sys

    from ..project import ENV_SOURCES, user_env_file
    from ..workspace import read_settings

    # Settings read from files are read again by the new start, not carried over from this one.
    env = dict(os.environ)
    for key in set(ENV_SOURCES) | set(read_settings()):
        env.pop(key, None)
    if sys.argv[0].endswith(("cli.py", "__main__.py")):
        argv = [sys.executable, "-m", "storyreel.cli", *sys.argv[1:]]
    else:
        argv = [sys.executable, sys.argv[0], *sys.argv[1:]]
    if "--no-browser" not in argv:
        argv.append("--no-browser")  # the page that asked is still open
    print("\nReloading Storyreel…", flush=True)
    os.execve(sys.executable, argv, env)


def serve(workspace: Path, port: int = 8770, open_browser: bool = True, host: str = "127.0.0.1",
          password: str | None = None) -> None:
    hosted = host not in LOCAL_HOSTS
    if hosted and not password:
        raise SystemExit("Storyreel on a server needs a password, or anyone who finds the address could spend "
                         "your money: set STORYREEL_PASSWORD (on Hugging Face: a Secret of your Space).")
    if not hosted:
        password = None
    app = App(workspace, hosted=hosted)
    token = session_token(password) if hosted else secrets.token_urlsafe(24)
    server = QuietServer((host, port), make_handler(app, token, password))
    url = f"http://localhost:{port}/"
    if hosted:
        print(f"Storyreel is running on {host}:{port}, with a password.\nWorkspace: {app.workspace}", flush=True)
        open_browser = False
    else:
        print(f"Storyreel is open at {url}\nWorkspace: {app.workspace}\nKeep this window open while you work; "
              "close it (or press Ctrl+C) to stop.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
