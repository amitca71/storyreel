"""Local review page: watch every take next to its narration and pick the one to keep.

`storyreel review` serves it on http://localhost:8765. Picks are saved to the
project state and drive the final pass, chaining and the DaVinci export.
"""

from __future__ import annotations

import html
import json
import mimetypes
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .project import Project

CSS = """
:root{--bg:#0f1012;--card:#191b1f;--line:#2a2d33;--text:#e8e8ea;--muted:#9a9ca3;--accent:#3ecf8e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,sans-serif}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:12px 20px;display:flex;gap:16px;align-items:center;z-index:2}
header h1{font-size:16px;margin:0}header a{color:var(--muted);text-decoration:none}header a.on{color:var(--accent)}
main{padding:20px;display:grid;gap:16px;max-width:1400px;margin:auto}
.shot{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.meta{color:var(--muted);font-size:12px}.text{margin:6px 0 10px}.action{color:var(--muted)}
.takes{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;margin-top:12px}
.take{border:2px solid var(--line);border-radius:10px;padding:8px}.take.chosen{border-color:var(--accent)}
video,img.key{width:100%;border-radius:6px;background:#000;display:block}img.key{max-width:280px}
button{background:none;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:4px 10px;cursor:pointer;margin:6px 6px 0 0}
button:hover,button:focus-visible{border-color:var(--accent);outline:none}.chosen .pick{background:var(--accent);color:#000}
details{margin-top:6px}pre{white-space:pre-wrap;color:var(--muted);font-size:12px}.empty{color:var(--muted)}
"""

JS = """
const narr=document.getElementById('narr');let stopAt=null;
if(narr){narr.addEventListener('timeupdate',()=>{if(stopAt!==null&&narr.currentTime>=stopAt){narr.pause();stopAt=null}})}
function withNarration(btn,start,end){const v=btn.closest('.take').querySelector('video');
 v.currentTime=0;v.muted=true;v.play();if(narr){narr.currentTime=start;stopAt=end;narr.play()}}
async function pick(shot,pass,key){await fetch('/api/pick',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({shot,pass,key})});location.reload()}
"""


RANGE_CHUNK = 2 * 1024 * 1024


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Browsers drop video connections all the time; only report real errors.
        import sys

        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def _tc(seconds: float) -> str:
    m, s = divmod(seconds, 60)
    return f"{int(m):02d}:{s:05.2f}"


def render_page(project: Project, pass_name: str) -> str:
    state = project.state
    esc = html.escape
    passes = list(project.config["passes"])
    tabs = " ".join(
        f'<a href="/?pass={p}" class="{"on" if p == pass_name else ""}">{esc(p)}</a>' for p in passes
    )
    audio = project.config.get("audio_file")
    narr = f'<audio id="narr" src="/media/{urllib.parse.quote(audio)}" preload="auto"></audio>' if audio else ""
    rows = []
    from .render import current_choice, current_takes

    for shot in project.shots:
        # Only takes of the shot as it is now; earlier versions stay on disk but aren't offered.
        chosen = current_choice(project, shot, pass_name)
        picked = state.picked_key(shot.id, pass_name)
        takes = current_takes(project, shot, pass_name)
        older = len(state.succeeded(shot.id, pass_name)) - len(takes)
        cards = []
        for j in takes:
            is_chosen = chosen and j["key"] == chosen["key"]
            label = "picked" if j["key"] == picked else ("default" if is_chosen else "pick")
            cards.append(f"""
<div class="take{' chosen' if is_chosen else ''}">
  <video src="/media/{urllib.parse.quote(j['file'])}" controls loop preload="metadata" playsinline></video>
  <div class="meta">take {j.get('take')} · seed {j.get('seed')} · {esc(str(j.get('resolution')))} · {j.get('seconds', j.get('duration'))}s · {j.get('cost', 0):.2f}{' (fake)' if j.get('backend') == 'fake' else ''}</div>
  <button class="pick" onclick="pick('{esc(shot.id)}','{esc(pass_name)}','{j['key']}')">{label}</button>
  {f'<button onclick="withNarration(this,{shot.start},{shot.end})">play with narration</button>' if audio else ''}
  <details><summary class="meta">prompt</summary><pre>{esc(j.get('prompt', ''))}</pre></details>
</div>""")
        keyframe = (
            f'<img class="key" src="/media/{urllib.parse.quote(shot.keyframe)}" alt="keyframe for {esc(shot.id)}">'
            if shot.keyframe and project.path(shot.keyframe).exists() else ""
        )
        rows.append(f"""
<section class="shot" id="{esc(shot.id)}">
  <div class="meta">{esc(shot.id)} · scene {esc(str(shot.scene))} · {_tc(shot.start)}–{_tc(shot.end)} ({shot.duration:.1f}s) · {esc(shot.mode)}</div>
  <div class="text">{esc(shot.text) or '<span class="empty">(no narration)</span>'}</div>
  <div class="action">{esc(shot.action)}{(' — ' + esc(shot.camera)) if shot.camera else ''}</div>
  {keyframe}
  <div class="takes">{''.join(cards) or '<div class="empty">no takes of the current version yet</div>'}</div>
  {f'<div class="meta">{older} take(s) of earlier versions of this shot are hidden</div>' if older else ''}
</section>""")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(project.config['title'])} · review</title>
<style>{CSS}</style></head><body>
<header><h1>{esc(project.config['title'])}</h1>{tabs}</header>{narr}
<main>{''.join(rows) or '<p class="empty">No shots yet.</p>'}</main><script>{JS}</script></body></html>"""


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """A `bytes=` Range header as (start, end) inclusive, or None when it can't be served."""
    start_s, _, end_s = header[len("bytes="):].split(",")[0].strip().partition("-")
    try:
        if start_s:
            start = int(start_s)
            end = min(int(end_s), size - 1) if end_s else min(size - 1, start + RANGE_CHUNK - 1)
        else:  # the last N bytes
            start, end = max(0, size - int(end_s)), size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, end


def same_origin(headers) -> bool:
    """Browsers send Origin on cross-site POSTs; only this local page may change picks."""
    origin = headers.get("Origin")
    if not origin:
        return True
    host = urllib.parse.urlparse(origin).netloc
    return host == headers.get("Host")


def make_handler(project: Project):
    root = project.root

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    # The browser hung up mid-video (it does when seeking or once it has
                    # buffered enough); nothing is wrong.
                    self.close_connection = True

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/":
                pass_name = urllib.parse.parse_qs(url.query).get("pass", ["draft"])[0]
                if pass_name not in project.config["passes"]:
                    pass_name = "draft"
                return self._send(200, render_page(project, pass_name).encode(), "text/html; charset=utf-8")
            if url.path.startswith("/media/"):
                return self._media(urllib.parse.unquote(url.path[len("/media/"):]))
            self._send(404, b"not found", "text/plain")

        do_HEAD = do_GET

        def _media(self, rel: str):
            path = (root / rel).resolve()
            if root not in path.parents or not path.is_file():
                return self._send(404, b"not found", "text/plain")
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            rng = self.headers.get("Range")
            # Safari only plays video when byte ranges are supported.
            if rng and rng.startswith("bytes="):
                span = parse_range(rng, size)
                if span is None:
                    return self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                start, end = span
                with open(path, "rb") as f:
                    f.seek(start)
                    body = f.read(end - start + 1)
                return self._send(206, body, ctype, {"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})
            self._send(200, path.read_bytes(), ctype, {"Accept-Ranges": "bytes"})

        def do_POST(self):
            if self.path != "/api/pick":
                return self._send(404, b"not found", "text/plain")
            if not same_origin(self.headers):
                return self._send(403, b'{"error":"cross-site request"}', "application/json")
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            job = project.state.get_job(data.get("key", ""))
            pass_name = data.get("pass", "draft")
            if not job or job.get("shot") != data.get("shot") or job.get("pass") != pass_name:
                return self._send(400, b'{"error":"unknown take"}', "application/json")
            project.state.pick(data["shot"], pass_name, data["key"])
            self._send(200, b'{"ok":true}', "application/json")

    return Handler


def serve(project: Project, port: int = 8765, open_browser: bool = True) -> None:
    server = QuietServer(("127.0.0.1", port), make_handler(project))
    url = f"http://localhost:{port}/"
    print(f"Review page: {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
