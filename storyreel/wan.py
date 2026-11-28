"""Video generation clients: Wan on Alibaba Cloud Model Studio, other models (fal.ai, Kling,
Google Gemini Omni), and a free local fake.

Every client takes the same request (Storyreel builds it in Model Studio's shape: a prompt, a
negative prompt, reference images and first/last frames, resolution, ratio, duration and seed) and
reports the same task states: PENDING/RUNNING/SUCCEEDED/FAILED. The other services' clients turn
the request into their own API's fields; what a model can't take (a seed, a negative prompt) is
left out or written into the prompt.

Model Studio video generation is asynchronous: POST creates a task and returns a
task_id; GET /api/v1/tasks/{task_id} reports PENDING/RUNNING/SUCCEEDED/FAILED.
The video_url of a finished task stays valid for 24 hours.
"""

from __future__ import annotations

import base64
import json
import os
import random
import threading
import shutil
import time
import uuid
from pathlib import Path

import requests

from . import media

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELED", "UNKNOWN"}
TRANSIENT_HTTP = {429, 500, 502, 503, 504}


class WanError(Exception):
    """A request the API rejected; retrying the same request won't help."""


class TransientError(Exception):
    """Rate limit, server or network error; worth retrying.

    `safe` is False when the request may have reached the server (a read timeout, a dropped
    connection, a 5xx): repeating a task-creation POST then could create and bill a second task."""

    def __init__(self, message: str, safe: bool = True):
        super().__init__(message)
        self.safe = safe


def _with_retries(fn, attempts: int = 5, only_safe: bool = False):
    delay = 2.0
    for i in range(attempts):
        try:
            return fn()
        except TransientError as e:
            if i == attempts - 1 or (only_safe and not e.safe):
                raise
            time.sleep(delay + random.random())
            delay = min(delay * 2, 60)


class AlibabaWan:
    name = "alibaba"

    def __init__(self, cfg: dict):
        key_env = cfg.get("api_key_env") or "DASHSCOPE_API_KEY"
        self.api_key = os.environ.get(key_env, "")
        if not self.api_key:
            raise WanError(f"set your Model Studio API key in the {key_env} environment variable (or the project's .env)")
        base = (cfg.get("base_url") or "").rstrip("/")
        if not base:
            workspace = cfg.get("workspace_id") or os.environ.get("WAN_WORKSPACE_ID", "")
            if not workspace:
                raise WanError("set wan.workspace_id in project.yaml (or WAN_WORKSPACE_ID) — it's in the Model Studio console")
            base = f"https://{workspace}.{cfg.get('region', 'ap-southeast-1')}.maas.aliyuncs.com"
        self.base = base
        self.key_env = key_env
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.api_key}"})

    def describe(self) -> str:
        from .project import env_source

        key = self.api_key
        shown = key[:5] + "…" + key[-4:] if len(key) > 12 else "(too short to be a key)"
        return f"key used: {shown}, from {env_source(self.key_env)}\n  sent to:  {self.base}"

    def _call(self, method: str, url: str, **kw) -> dict:
        try:
            r = self.session.request(method, url, timeout=60, **kw)
        except requests.ConnectTimeout as e:  # never connected: nothing was sent
            raise TransientError(str(e)) from e
        except requests.RequestException as e:
            raise TransientError(str(e), safe=False) from e
        if r.status_code in TRANSIENT_HTTP:
            raise TransientError(f"HTTP {r.status_code}: {r.text[:300]}", safe=r.status_code == 429)
        try:
            data = r.json()
        except ValueError:
            raise WanError(f"HTTP {r.status_code}: {r.text[:300]}")
        if r.status_code >= 400 or data.get("code"):
            raise WanError(f"{data.get('code') or r.status_code}: {data.get('message') or r.text[:300]}")
        return data

    def create(self, body: dict, label: str = "") -> str:
        data = _with_retries(
            lambda: self._call(
                "POST",
                f"{self.base}/api/v1/services/aigc/video-generation/video-synthesis",
                json=body,
                headers={"X-DashScope-Async": "enable", "Content-Type": "application/json"},
            ),
            only_safe=True,
        )
        return data["output"]["task_id"]

    def cancel(self, task_id: str) -> bool:
        """Asks Model Studio to cancel a task. Only a task still waiting in the queue (PENDING) can be
        cancelled, and then it isn't charged; False when it couldn't be (already being made)."""
        try:
            self._call("POST", f"{self.base}/api/v1/tasks/{task_id}/cancel")
            return True
        except (WanError, TransientError, requests.RequestException):
            return False

    def get(self, task_id: str) -> dict:
        """Returns {'status', 'video_url', 'duration', 'message'}."""
        data = _with_retries(lambda: self._call("GET", f"{self.base}/api/v1/tasks/{task_id}"))
        out = data.get("output", {})
        usage = data.get("usage", {}) or {}
        return {
            "status": out.get("task_status", "UNKNOWN"),
            "video_url": out.get("video_url"),
            "duration": usage.get("output_video_duration") or usage.get("duration"),
            "message": out.get("message") or out.get("code"),
        }

    def download(self, url: str, dest: Path) -> None:
        def fetch():
            try:
                with self.session.get(url, stream=True, timeout=300, headers={"Authorization": None}) as r:
                    if r.status_code in TRANSIENT_HTTP:
                        raise TransientError(f"HTTP {r.status_code}")
                    r.raise_for_status()
                    tmp = dest.with_suffix(".part")
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                    os.replace(tmp, dest)
            except requests.RequestException as e:
                raise TransientError(str(e)) from e

        dest.parent.mkdir(parents=True, exist_ok=True)
        _with_retries(fetch)


def frame_size(resolution: str, ratio: str) -> tuple[int, int]:
    short = int(resolution.rstrip("Pp"))
    if ratio in ("adaptive", "", None):
        ratio = "16:9"
    w, h = (int(x) for x in ratio.split(":"))
    if w >= h:
        width, height = short * w / h, short
    else:
        width, height = short, short * h / w
    return int(round(width / 2) * 2), int(round(height / 2) * 2)


class FakeWan:
    """Makes placeholder clips locally with ffmpeg, so the whole pipeline can be tried for free."""

    name = "fake"

    def __init__(self, cfg: dict, workdir: Path):
        self.workdir = workdir
        self.tasks: dict[str, dict] = {}
        self.delay = float(os.environ.get("STORYREEL_FAKE_DELAY", "1"))

    def create(self, body: dict, label: str = "") -> str:
        task_id = f"fake-{uuid.uuid4().hex[:12]}"
        params = body["parameters"]
        width, height = frame_size(params["resolution"], params.get("ratio", "16:9"))
        label = label or task_id
        out = self.workdir / f"{task_id}.mp4"
        media.placeholder_video(out, int(params["duration"]), width, height, label)
        self.tasks[task_id] = {"ready": time.time() + self.delay, "file": out, "duration": params["duration"]}
        return task_id

    def cancel(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task or time.time() >= task["ready"]:
            return False
        task["canceled"] = True
        return True

    def get(self, task_id: str) -> dict:
        task = self.tasks.get(task_id)
        if task and task.get("canceled"):
            return {"status": "CANCELED", "video_url": None, "duration": None, "message": "canceled"}
        if not task:
            return {"status": "UNKNOWN", "video_url": None, "duration": None, "message": "unknown fake task"}
        if time.time() < task["ready"]:
            return {"status": "RUNNING", "video_url": None, "duration": None, "message": None}
        return {"status": "SUCCEEDED", "video_url": str(task["file"]), "duration": task["duration"], "message": None}

    def download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(url, dest)


# -- other video models ----------------------------------------------------------------
BACKENDS = {
    "alibaba": "Wan on Alibaba Model Studio",
    "fal": "fal.ai (Kling, Seedance, Gemini Omni and more, one key)",
    "kling": "Kling AI (direct)",
    "google": "Google Gemini Omni Flash (direct)",
    "fake": "Practice: free placeholder clips",
}


def _key(cfg: dict, default_env: str, label: str) -> tuple[str, str]:
    env = cfg.get("api_key_env") or default_env
    from .project import load_dotenv, user_env_file

    load_dotenv(user_env_file())  # keys saved in Settings, if not already in the environment
    key = os.environ.get(env, "").strip()
    if not key:
        raise WanError(f"no {label} API key yet: save it in Settings (or set {env})")
    return key, env


def _parts(body: dict) -> dict:
    """The parts of a Storyreel request that every model understands."""
    inp, params = body.get("input") or {}, body.get("parameters") or {}
    media = inp.get("media") or []
    return {
        "prompt": inp.get("prompt") or "",
        "negative": inp.get("negative_prompt") or "",
        "refs": [m["url"] for m in media if m.get("type") == "reference_image"],
        "first": next((m["url"] for m in media if m.get("type") == "first_frame"), None),
        "last": next((m["url"] for m in media if m.get("type") == "last_frame"), None),
        "resolution": str(params.get("resolution") or "720P").upper(),
        "ratio": params.get("ratio") or "adaptive",
        "duration": int(params.get("duration") or 5),
        "seed": params.get("seed"),
        "audio": bool(params.get("audio")),
    }


def _with_negative(prompt: str, negative: str) -> str:
    """For models without a negative prompt field: what must not appear, said in the prompt."""
    return f"{prompt}\n\nAvoid: {negative}." if negative else prompt


def _clamp(n: int, low: int, high: int) -> int:
    return max(low, min(high, int(n)))


class _HTTPClient:
    """Shared request handling: transient errors are retried, others are reported."""

    session: requests.Session

    def _call(self, method: str, url: str, **kw):
        try:
            r = self.session.request(method, url, timeout=kw.pop("timeout", 60), **kw)
        except requests.ConnectTimeout as e:
            raise TransientError(str(e)) from e
        except requests.RequestException as e:
            raise TransientError(str(e), safe=False) from e
        if r.status_code in TRANSIENT_HTTP:
            raise TransientError(f"HTTP {r.status_code}: {r.text[:300]}", safe=r.status_code == 429)
        try:
            data = r.json() if r.content else {}
        except ValueError:
            raise WanError(f"HTTP {r.status_code}: {r.text[:300]}")
        if r.status_code >= 400:
            detail = data.get("detail") or data.get("message") or data.get("error") or r.text[:300]
            raise WanError(f"HTTP {r.status_code}: {json.dumps(detail)[:400] if not isinstance(detail, str) else detail}")
        return data

    def download(self, url: str, dest: Path) -> None:
        def fetch():
            try:
                with requests.get(url, stream=True, timeout=300) as r:
                    if r.status_code in TRANSIENT_HTTP:
                        raise TransientError(f"HTTP {r.status_code}")
                    r.raise_for_status()
                    tmp = dest.with_suffix(".part")
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                    os.replace(tmp, dest)
            except requests.RequestException as e:
                raise TransientError(str(e)) from e

        dest.parent.mkdir(parents=True, exist_ok=True)
        _with_retries(fetch)


# fal.ai hosts many video models behind one queue API; each model names its inputs its own way.
# A preset says how a Storyreel request becomes that model's inputs, and what it costs (USD per second
# by Storyreel resolution, from fal's model pages). `wan.fal.model` can name any of these, or another
# reference-to-video endpoint (it then gets the "generic" mapping; set its price under pricing.by_backend.fal).
FAL_PRESETS = {
    "kling/v4/reference-to-video": {
        "label": "Kling 4.0 reference to video", "refs": "image_urls", "max_refs": 10,
        "first": "start_image_url", "last": "end_image_url", "duration": (3, 30, int),
        "resolution": {"480P": "720p", "720P": "720p", "1080P": "1080p"},
        "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], "auto": "auto",
        "price": {"480P": 0.157, "720P": 0.157, "1080P": 0.235},
    },
    "bytedance/seedance-2.5/reference-to-video": {
        "label": "Seedance 2.5 reference to video", "refs": "image_urls", "max_refs": 30,
        "duration": (4, 30, str), "seed": True, "audio": "generate_audio", "extra": {"task": "reference"},
        "resolution": {"480P": "480p", "720P": "720p", "1080P": "1080p"},
        "ratios": ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"], "auto": "auto",
        "price": {"480P": 0.2205, "720P": 0.473, "1080P": 1.164},
    },
    "google/gemini-omni-flash/v1.1/reference-to-video": {
        "label": "Gemini Omni Flash 1.1 reference to video", "refs": "image_urls", "max_refs": 10,
        "duration": (3, 10, int), "resolution": {"480P": "360p", "720P": "720p", "1080P": "1080p"},
        "ratios": ["16:9", "9:16"], "auto": None,
        "price": {"480P": 0.03, "720P": 0.10, "1080P": 0.15},
    },
    "generic": {
        "label": "another fal model", "refs": "image_urls", "max_refs": 10, "first": None, "last": None,
        "duration": (3, 10, int), "resolution": {"480P": "480p", "720P": "720p", "1080P": "1080p"},
        "ratios": ["16:9", "9:16", "1:1"], "auto": None, "price": {},
    },
}
FAL_DEFAULT_MODEL = "kling/v4/reference-to-video"


def fal_preset(model: str) -> dict:
    return FAL_PRESETS.get(model or FAL_DEFAULT_MODEL, FAL_PRESETS["generic"])


def fal_input(model: str, body: dict) -> dict:
    """A Storyreel request as the inputs of a fal model."""
    preset, p = fal_preset(model), _parts(body)
    out: dict = {"prompt": _with_negative(p["prompt"], p["negative"])}
    refs = list(p["refs"])
    if p["first"] and not preset.get("first"):
        refs.insert(0, p["first"])  # no first-frame field: the frame becomes the first reference
    if refs:
        out[preset["refs"]] = refs[: preset["max_refs"]]
    if p["first"] and preset.get("first"):
        out[preset["first"]] = p["first"]
    if p["last"] and preset.get("last"):
        out[preset["last"]] = p["last"]
    low, high, kind = preset["duration"]
    out["duration"] = kind(_clamp(p["duration"], low, high))
    out["resolution"] = preset["resolution"].get(p["resolution"], "720p")
    ratio = p["ratio"]
    if ratio in preset["ratios"]:
        out["aspect_ratio"] = ratio
    elif preset.get("auto"):
        out["aspect_ratio"] = preset["auto"]
    if preset.get("seed") and p["seed"] is not None:
        out["seed"] = int(p["seed"])
    if preset.get("audio"):
        out[preset["audio"]] = p["audio"]
    out.update(preset.get("extra") or {})
    return out


class FalVideo(_HTTPClient):
    """fal.ai's queue: POST queue.fal.run/<model> → request_id; poll .../requests/<id>/status; the
    result's video.url is the clip. The task ID keeps the app part of the model's path, which the
    status and result URLs use."""

    name = "fal"
    base = "https://queue.fal.run"

    def __init__(self, cfg: dict):
        sub = cfg.get("fal") or {}
        self.model = (sub.get("model") or FAL_DEFAULT_MODEL).strip("/")
        self.key, self.key_env = _key(sub, "FAL_KEY", "fal.ai")
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Key {self.key}", "Content-Type": "application/json"})

    def describe(self) -> str:
        return f"fal.ai model {self.model} ({fal_preset(self.model)['label']})"

    def _app(self) -> str:
        return "/".join(self.model.split("/")[:2])

    def create(self, body: dict, label: str = "") -> str:
        data = _with_retries(lambda: self._call("POST", f"{self.base}/{self.model}", json=fal_input(self.model, body)),
                             only_safe=True)
        return f"{self._app()}::{data['request_id']}"

    def _urls(self, task_id: str) -> tuple[str, str]:
        app, rid = task_id.split("::", 1)
        return f"{self.base}/{app}/requests/{rid}", f"{self.base}/{app}/requests/{rid}/status"

    def cancel(self, task_id: str) -> bool:
        result, _ = self._urls(task_id)
        try:
            self._call("PUT", f"{result}/cancel")
            return True
        except (WanError, TransientError):
            return False

    def get(self, task_id: str) -> dict:
        result, status_url = self._urls(task_id)
        st = _with_retries(lambda: self._call("GET", status_url))
        status = st.get("status")
        if status in ("IN_QUEUE",):
            return {"status": "PENDING", "video_url": None, "duration": None, "message": None}
        if status == "IN_PROGRESS":
            return {"status": "RUNNING", "video_url": None, "duration": None, "message": None}
        if status != "COMPLETED":
            return {"status": "UNKNOWN", "video_url": None, "duration": None, "message": f"fal status {status}"}
        try:
            out = _with_retries(lambda: self._call("GET", result))
        except WanError as e:  # a failed request reports its error on the result
            return {"status": "FAILED", "video_url": None, "duration": None, "message": str(e)}
        video = (out.get("video") or {}).get("url") if isinstance(out.get("video"), dict) else None
        if not video:
            return {"status": "FAILED", "video_url": None, "duration": None,
                    "message": f"no video in the result: {json.dumps(out)[:300]}"}
        return {"status": "SUCCEEDED", "video_url": video, "duration": out.get("duration"), "message": None}


class KlingVideo(_HTTPClient):
    """Kling AI's own API (the API-key standard): POST /omni-video/<model> with `contents` (the prompt,
    reference images as @image_N, first/last frames) and `settings`; GET /tasks?task_ids=<id>."""

    name = "kling"

    def __init__(self, cfg: dict):
        sub = cfg.get("kling") or {}
        self.base = (sub.get("base_url") or "https://api-singapore.klingai.com").rstrip("/")
        self.endpoint = (sub.get("endpoint") or "omni-video/kling-4.0").strip("/")
        self.key, self.key_env = _key(sub, "KLING_API_KEY", "Kling")
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})

    def describe(self) -> str:
        return f"Kling {self.endpoint} at {self.base}"

    def request(self, body: dict) -> dict:
        p = _parts(body)
        prompt = p["prompt"]
        refs = p["refs"][: 10 - bool(p["first"]) - bool(p["last"])]
        if refs:  # Kling binds pictures to the prompt by id
            prompt = ("Reference pictures: " + ", ".join(f"@image_{i + 1}" for i in range(len(refs)))
                      + " show the characters, places and style.\n\n" + prompt)
        contents: list[dict] = []
        if p["first"]:
            contents.append({"type": "first_frame", "url": _kling_image(p["first"])})
        contents.append({"type": "prompt", "text": _with_negative(prompt, p["negative"])})
        contents += [{"type": "refer_image", "url": _kling_image(u), "id": f"image_{i + 1}"} for i, u in enumerate(refs)]
        if p["last"]:
            contents.append({"type": "last_frame", "url": _kling_image(p["last"])})
        ratio = p["ratio"] if p["ratio"] in ("21:9", "16:9", "9:16", "1:1", "4:3", "3:4") else "adaptive"
        return {"contents": contents, "settings": {
            "resolution": "1080p" if p["resolution"] == "1080P" else "720p",
            "duration": _clamp(p["duration"], 3, 30), "aspect_ratio": ratio}}

    def create(self, body: dict, label: str = "") -> str:
        data = _with_retries(lambda: self._call("POST", f"{self.base}/{self.endpoint}", json=self.request(body)),
                             only_safe=True)
        return str((data.get("data") or {}).get("id"))

    def cancel(self, task_id: str) -> bool:
        return False  # the API has no cancel

    def get(self, task_id: str) -> dict:
        data = _with_retries(lambda: self._call("GET", f"{self.base}/tasks", params={"task_ids": task_id}))
        items = data.get("data") or []
        task = items[0] if isinstance(items, list) and items else {}
        if not task:
            return {"status": "UNKNOWN", "video_url": None, "duration": None, "message": f"Kling has no task {task_id}"}
        status = {"submitted": "PENDING", "processing": "RUNNING", "succeeded": "SUCCEEDED",
                  "failed": "FAILED"}.get(task.get("status"), "RUNNING")  # a new state: keep waiting, never pay twice
        url = next((o.get("url") for o in task.get("outputs") or [] if o.get("type") == "video"), None)
        usage = task.get("usage") or {}
        message = task.get("status_message") or task.get("message") or task.get("error")
        return {"status": status, "video_url": url,
                "duration": float(usage["output_duration"]) if usage.get("output_duration") else None,
                "message": message if status in ("FAILED", "UNKNOWN") else None}


def _kling_image(url: str) -> str:
    """Kling takes a URL or the bare Base64 of an image (no data: prefix)."""
    return url.split(",", 1)[1] if url.startswith("data:") else url


class GoogleVideo(_HTTPClient):
    """Google's Gemini Omni Flash through the Gemini API (the Veo previews there were shut down in
    October 2026). The Interactions API answers once the video is made, so each request runs in a
    thread here and the task is that thread: a task can't be picked up again after Storyreel restarts."""

    name = "google"
    base = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, cfg: dict, workdir: Path):
        sub = cfg.get("google") or {}
        self.model = sub.get("model") or "gemini-omni-1.2-flash"
        self.key, self.key_env = _key(sub, "GEMINI_API_KEY", "Gemini")
        self.workdir = workdir
        self.tasks: dict[str, dict] = {}
        self.session = requests.Session()
        self.session.headers.update({"x-goog-api-key": self.key, "Content-Type": "application/json"})

    def describe(self) -> str:
        return f"Google {self.model} through the Gemini API"

    def request(self, body: dict) -> dict:
        p = _parts(body)
        parts: list[dict] = []
        images = ([p["first"]] if p["first"] else []) + p["refs"]
        for url in images:
            mime, data = _inline(url)
            parts.append({"type": "image", "data": data, "mime_type": mime})
        text = p["prompt"]
        if p["first"]:
            text = "The first picture is the first frame of the shot. " + text
        text = f"A {p['duration']}-second shot. {text}"
        parts.append({"type": "text", "text": _with_negative(text, p["negative"])})
        fmt = {"type": "video", "resolution": {"480P": "360p", "720P": "720p", "1080P": "1080p"}.get(p["resolution"], "720p")}
        if p["ratio"] in ("16:9", "9:16"):
            fmt["aspect_ratio"] = p["ratio"]
        return {"model": self.model, "input": parts, "response_format": fmt, "store": False}

    def create(self, body: dict, label: str = "") -> str:
        task_id = f"google-{uuid.uuid4().hex[:12]}"
        task = self.tasks[task_id] = {"status": "RUNNING", "file": None, "message": None}
        payload = self.request(body)

        def run():
            try:
                data = self._call("POST", f"{self.base}/interactions", json=payload, timeout=900)
                video = _omni_video(data)
                if not video:
                    task.update(status="FAILED", message=f"no video in the answer: {json.dumps(data)[:300]}")
                    return
                out = self.workdir / f"{task_id}.mp4"
                out.parent.mkdir(parents=True, exist_ok=True)
                if video.get("data"):
                    out.write_bytes(base64.b64decode(video["data"]))
                else:
                    self._fetch(video["uri"], out)
                task.update(status="SUCCEEDED", file=out)
            except (WanError, TransientError) as e:
                task.update(status="FAILED", message=str(e))

        threading.Thread(target=run, daemon=True).start()
        return task_id

    def _fetch(self, uri: str, dest: Path) -> None:
        with self.session.get(uri, stream=True, timeout=300, allow_redirects=True) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)

    def cancel(self, task_id: str) -> bool:
        return False

    def get(self, task_id: str) -> dict:
        task = self.tasks.get(task_id)
        if not task:
            return {"status": "UNKNOWN", "video_url": None, "duration": None,
                    "message": "this Google task was started before Storyreel restarted; render the shot again"}
        return {"status": task["status"], "video_url": str(task["file"]) if task["file"] else None,
                "duration": None, "message": task["message"]}

    def download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(url, dest)


def _inline(url: str) -> tuple[str, str]:
    if url.startswith("data:"):
        head, data = url.split(",", 1)
        return head[5:].split(";")[0] or "image/png", data
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return r.headers.get("Content-Type", "image/png").split(";")[0], base64.b64encode(r.content).decode()


def _omni_video(data: dict) -> dict | None:
    for step in data.get("steps") or []:
        if step.get("type") == "model_output":
            for item in step.get("content") or []:
                if item.get("type") == "video" and (item.get("data") or item.get("uri")):
                    return item
    return None


def make_client(cfg: dict, workdir: Path, backend: str | None = None):
    backend = backend or cfg.get("backend", "alibaba")
    if backend == "fake":
        return FakeWan(cfg, workdir)
    if backend == "alibaba":
        return AlibabaWan(cfg)
    if backend == "fal":
        return FalVideo(cfg)
    if backend == "kling":
        return KlingVideo(cfg)
    if backend == "google":
        return GoogleVideo(cfg, workdir)
    raise WanError(f"unknown wan.backend '{backend}' (use {', '.join(BACKENDS)})")


def backend_model(cfg: dict, backend: str) -> str | None:
    """The model a backend uses, for the request's fingerprint: another model is another video."""
    if backend == "fal":
        return (cfg.get("fal") or {}).get("model") or FAL_DEFAULT_MODEL
    if backend == "kling":
        return (cfg.get("kling") or {}).get("endpoint") or "omni-video/kling-4.0"
    if backend == "google":
        return (cfg.get("google") or {}).get("model") or "gemini-omni-1.2-flash"
    return None


# What the other services cost by default, in USD per second of video, by Storyreel resolution;
# pricing.by_backend.<backend> in series.yaml overrides them. Kling's own price list isn't public in its
# API docs, so its default is fal's price for the same model: check your Kling account.
DEFAULT_PRICES = {
    "kling": {"480P": 0.157, "720P": 0.157, "1080P": 0.235},
    "google": {"480P": 0.021, "720P": 0.07, "1080P": 0.105},
}


def default_price(cfg: dict, backend: str, resolution: str) -> float | None:
    if backend == "fal":
        return fal_preset(backend_model(cfg, "fal")).get("price", {}).get(resolution)
    return DEFAULT_PRICES.get(backend, {}).get(resolution)
