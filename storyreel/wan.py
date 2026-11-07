"""Wan video generation clients: Alibaba Cloud Model Studio (real) and a free local fake.

Model Studio video generation is asynchronous: POST creates a task and returns a
task_id; GET /api/v1/tasks/{task_id} reports PENDING/RUNNING/SUCCEEDED/FAILED.
The video_url of a finished task stays valid for 24 hours.
"""

from __future__ import annotations

import os
import random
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


def make_client(cfg: dict, workdir: Path, backend: str | None = None):
    backend = backend or cfg.get("backend", "alibaba")
    if backend == "fake":
        return FakeWan(cfg, workdir)
    if backend == "alibaba":
        return AlibabaWan(cfg)
    raise WanError(f"unknown wan.backend '{backend}' (use alibaba or fake)")
