"""Parallel renderer.

Shots run in parallel up to `wan.concurrency`. A shot in chain mode starts from the
last frame of the previous shot in its scene, so it waits for that shot; everything
else is independent. Every result is cached by a hash of its exact request, task IDs
are saved the moment a task is created, and a budget cap stops new submissions.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import media
from .project import Project, ProjectError, Shot
from .prompts import Request, build_request, resolve_mode
from .wan import TERMINAL, TransientError, WanError, make_client

TASK_TTL = 23 * 3600  # task IDs and video URLs expire after 24h


CONTENT_REFUSAL_HINTS = ("green net", "datainspection", "data_inspection", "inappropriate", "content security",
                         "sensitive")


ACCOUNT_ERROR_HINTS = ("invalidapikey", "invalid api-key", "accessdenied", "arrearage", "unauthorized")


def is_account_error(message: str | None) -> bool:
    """The key or the account was refused; every other shot would be refused the same way."""
    text = (message or "").lower().replace(" ", "")
    return any(h.replace(" ", "") in text for h in ACCOUNT_ERROR_HINTS)


def is_invalid_request(message: str | None) -> bool:
    """The request itself is wrong (a bad image or parameter); the same request will fail again."""
    text = (message or "").lower()
    return "invalidparameter" in text or "error validating" in text


def is_content_refusal(message: str | None) -> bool:
    """Alibaba's content filter rejected the prompt or images; the same request will fail again."""
    text = (message or "").lower()
    return any(h in text for h in CONTENT_REFUSAL_HINTS)


class Budget:
    def __init__(self, limit: float):
        self.limit = float(limit or 0)
        self.spent = 0.0
        self.reserved = 0.0
        self.lock = threading.Lock()

    def reserve(self, amount: float, force: bool = False) -> bool:
        with self.lock:
            if not force and self.limit and self.spent + self.reserved + amount > self.limit + 1e-9:
                return False
            self.reserved += amount
            return True

    def settle(self, reserved: float, actual: float) -> None:
        with self.lock:
            self.reserved -= reserved
            self.spent += actual


@dataclass
class PlanItem:
    shot: Shot
    take: int
    status: str  # cached | resume | new | waits
    estimate: float
    request: Request | None
    note: str = ""


class Renderer:
    def __init__(
        self,
        project: Project,
        pass_name: str = "draft",
        *,
        takes: int | None = None,
        shot_ids: list[str] | None = None,
        backend: str | None = None,
        budget: float | None = None,
        log=print,
        resolution: str | None = None,
        ratio: str | None = None,
    ):
        self.project = project
        self.pass_name = pass_name
        self.pass_cfg = project.pass_config(pass_name)
        # A format (resolution + frame shape) is chosen per run; the episode stays the same.
        self.resolution = resolution or self.pass_cfg["resolution"]
        self.asked_resolution = resolution or None  # as chosen for this run (None = the pass's own), like export
        self.ratio = ratio or None
        self.track = track_name(project, pass_name, self.resolution, ratio)
        self.takes = int(takes or self.pass_cfg.get("takes", 1))
        self.wan_cfg = project.config["wan"]
        self.backend = backend or self.wan_cfg.get("backend", "alibaba")
        self.seed_from = self.pass_cfg.get("seed_from")
        self.own_shots: list[Shot] = []
        self.shots = self._select(shot_ids)
        limit = project.config["budget"].get("max_per_run", 0) if budget is None else budget
        self.budget = Budget(limit)
        self.price = project.price_per_second(self.resolution)
        self.currency = project.config["pricing"].get("currency", "")
        self._log_lock = threading.Lock()
        self._log = log
        self.results: dict[str, list[dict | None]] = {}
        self.stopped: str | None = None  # set on an account error or a Stop, so nothing more is sent
        self.cancelled = False  # Stop: send nothing more, cancel what waits in the queue, stop waiting
        self._stop_lock = threading.Lock()
        self.client = None

    def log(self, msg: str) -> None:
        with self._log_lock:
            self._log(msg)

    def _select(self, shot_ids: list[str] | None) -> list[Shot]:
        # Shots with your own photo or video are never generated (they cost nothing); the plan lists
        # them so it's clear where they went.
        chosen = self.project.select(shot_ids)
        self.own_shots = [s for s in chosen if s.own]
        shots = [s for s in chosen if not s.own]
        if not shot_ids and self.seed_from:
            # e.g. the final pass only renders shots that have a draft take.
            shots = [s for s in shots if current_choice(self.project, s, self.seed_from, ratio=self.ratio)]
        return shots

    # -- requests ----------------------------------------------------------
    def seed_for(self, shot: Shot, take: int) -> int | None:
        if self.seed_from:
            source = current_choice(self.project, shot, self.seed_from, ratio=self.ratio)
            if source and source.get("seed") is not None:
                return int(source["seed"]) + take - 1
        return None

    def first_frame_for(self, shot: Shot) -> str | None:
        if resolve_mode(self.project, shot) != "chain":
            return None
        prev = self.project.previous_in_scene(shot)
        if prev is None:
            raise ProjectError(f"shot {shot.id} is in chain mode but is the first shot of its scene")
        chosen = current_choice(self.project, prev, self.pass_name, self.resolution, self.ratio)
        if not chosen or not chosen.get("last_frame"):
            raise ProjectError(f"shot {shot.id} chains from {prev.id}, which has no {self.pass_name} render yet")
        return chosen["last_frame"]

    def requests_for(self, shot: Shot) -> list[Request]:
        first = self.first_frame_for(shot)
        return [
            build_request(
                self.project, shot, self.pass_name, t,
                first_frame=first, seed=self.seed_for(shot, t), backend=self.backend,
                resolution=self.resolution, ratio=self.ratio,
            )
            for t in range(1, self.takes + 1)
        ]

    def estimate(self, req_duration: int) -> float:
        return round(req_duration * self.price, 4)

    def _job_status(self, req: Request) -> str:
        job = self.project.state.get_job(req.key)
        if job and job.get("status") == "SUCCEEDED" and job.get("file") and self.project.path(job["file"]).exists():
            return "cached"
        if job and job.get("task_id") and job.get("status") in ("PENDING", "RUNNING", "SUCCEEDED") \
                and time.time() - job.get("submitted", 0) < TASK_TTL:
            return "resume"
        return "new"

    # -- plan --------------------------------------------------------------
    def plan(self) -> list[PlanItem]:
        """What a run would do, without calling the API."""
        items: list[PlanItem] = []
        pending: set[str] = set()  # shots in this run that will produce new output
        from .prompts import request_duration

        for shot in self.shots:
            if shot.needs_prompt:
                dur = request_duration(shot, float(self.wan_cfg.get("duration_pad") or 0))
                note = "the AI writes Wan's prompt from your instruction first" if not shot.action \
                    else "the instruction changed: the AI rewrites Wan's prompt first"
                for t in range(1, self.takes + 1):
                    items.append(PlanItem(shot, t, "new", self.estimate(dur), None, note))
                pending.add(shot.id)
                continue
            prev = self.project.previous_in_scene(shot)
            waits = resolve_mode(self.project, shot) == "chain" and prev is not None and prev.id in pending
            if waits:
                dur = request_duration(shot, float(self.wan_cfg.get("duration_pad") or 0))
                for t in range(1, self.takes + 1):
                    items.append(PlanItem(shot, t, "waits", self.estimate(dur), None, f"starts from {prev.id}'s last frame"))
                pending.add(shot.id)
                continue
            try:
                reqs = self.requests_for(shot)
            except ProjectError as e:
                items.append(PlanItem(shot, 1, "blocked", 0.0, None, str(e)))
                continue
            for req in reqs:
                status = self._job_status(req)
                est = 0.0 if status == "cached" else self.estimate(req.duration)
                items.append(PlanItem(shot, req.take, status, est, req, "; ".join(req.warnings)))
                if status != "cached":
                    pending.add(shot.id)
        return items

    # -- run ---------------------------------------------------------------
    def run(self) -> dict:
        if any(s.needs_prompt for s in self.shots):
            from .director import write_prompts

            write_prompts(self.project, [s.id for s in self.shots if s.needs_prompt], log=self.log)
        state = self.project.state
        workdir = self.project.path(".storyreel/fake")
        workdir.mkdir(parents=True, exist_ok=True)
        self.client = make_client(self.wan_cfg, workdir, self.backend)
        concurrency = max(1, int(self.wan_cfg.get("concurrency", 4)))
        done = {s.id: threading.Event() for s in self.shots}
        pool = ThreadPoolExecutor(max_workers=concurrency)

        def shot_worker(shot: Shot) -> None:
            try:
                prev = self.project.previous_in_scene(shot)
                if resolve_mode(self.project, shot) == "chain" and prev and prev.id in done:
                    done[prev.id].wait()
                try:
                    reqs = self.requests_for(shot)
                except ProjectError as e:
                    self.log(f"[{shot.id}] skipped: {e}")
                    self.results[shot.id] = [None]
                    return
                for req in reqs:
                    for w in req.warnings:
                        self.log(f"[{shot.id} t{req.take}] warning: {w}")
                futures = [pool.submit(self._run_job, shot, req) for req in reqs]
                self.results[shot.id] = [f.result() for f in futures]
                self._reset_stale_pick(shot, reqs)
            except Exception as e:  # keep other shots going
                self.log(f"[{shot.id}] error: {e}")
                self.results[shot.id] = [None]
            finally:
                done[shot.id].set()

        threads = [threading.Thread(target=shot_worker, args=(s,), daemon=True) for s in self.shots]
        for t in threads:
            t.start()
        try:
            for t in threads:
                while t.is_alive():
                    t.join(0.5)
        except KeyboardInterrupt:
            self.log("\nStopped. Submitted tasks keep running on Alibaba Cloud; run the same command again to collect them.")
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        state.save()
        self._update_edit_clips()
        ok = sum(1 for r in self.results.values() for j in r if j)
        failed = sum(1 for r in self.results.values() for j in r if not j)
        return {"ok": ok, "failed": failed, "spent": round(self.budget.spent, 4), "currency": self.currency}

    def cancel(self) -> None:
        """Stop the run: nothing more is sent; tasks still queued at Alibaba are cancelled (not charged);
        tasks already being made finish there (and are paid) and are collected by the next render."""
        with self._stop_lock:
            self.cancelled = True
            self.stopped = self.stopped or "stopped"
        self.log("Stopping: nothing more is sent; waiting tasks are cancelled…")

    def _stop_for_account(self, tag: str, error: Exception) -> None:
        with self._stop_lock:
            if self.stopped:
                return
            self.stopped = str(error)
        describe = getattr(self.client, "describe", None)
        details = f"\n  {describe()}" if describe else ""
        self.log(f"{tag} rejected: {error}\n"
                 f"Alibaba refused the API key or the account, so no more shots are sent (nothing was charged).{details}\n"
                 "  The key must be created in the same region and workspace as the address above.\n"
                 "  Save the right key with `storyreel setup`. A key in your terminal or in a .env file in the\n"
                 "  episode or series folder wins over the setup settings, so remove those if they're old.")

    def _reset_stale_pick(self, shot: Shot, reqs: list[Request]) -> None:
        state = self.project.state
        key = state.picked_key(shot.id, self.track)
        job = state.get_job(key) if key else None
        if not job:
            return
        take = job.get("take", 1)
        if take <= len(reqs) and reqs[take - 1].key != key:
            state.pick(shot.id, self.track, None)
            self.log(f"[{shot.id}] the shot changed since you picked take {take}; pick cleared")

    def _update_edit_clips(self) -> None:
        """Once the episode was exported for DaVinci, the clips of the shots just rendered are replaced
        in its edit folder (S06.mp4...), so the timeline shows them without exporting again."""
        from .export import edit_folder, update_edit_clip

        if not edit_folder(self.project, self.asked_resolution, self.ratio).is_dir():
            return
        for shot in self.shots:
            if any(self.results.get(shot.id) or []):
                clip = update_edit_clip(self.project, shot.id, self.asked_resolution, self.ratio)
                if clip:
                    self.log(f"[{shot.id}] in DaVinci's folder: {self.project.rel(clip)}")

    def _paths(self, req: Request, number: int | None = None) -> tuple[Path, Path]:
        # S06_03_ab12cd34.mp4: the shot, its render number (1, 2, 3... in the order made), and the version
        stem = f"{req.shot_id}_{number:02d}_{req.key[:8]}" if number else f"{req.shot_id}_t{req.take}_{req.key[:8]}"
        folder = self.project.path(f"renders/{self.pass_name}")
        return folder / f"{stem}.mp4", folder / f"{stem}_last.png"

    def _run_job(self, shot: Shot, req: Request) -> dict | None:
        state = self.project.state
        tag = f"[{shot.id} t{req.take}]"
        video, frame = self._paths(req)
        est = self.estimate(req.duration)
        job = state.get_job(req.key)

        if self._job_status(req) == "cached":
            self.log(f"{tag} cached → {self.project.rel(video if video.exists() else self.project.path(job['file']))}")
            return job
        if self.stopped and not (job and job.get("task_id")):
            return None  # stopped before this one was sent
        with state.lock:  # a new render (or one being resumed) gets the shot's next number
            number = (job or {}).get("number") or state.next_number(shot.id, self.pass_name)
            state.update_job(req.key, shot=shot.id, **{"pass": self.pass_name}, number=number)
        video, frame = self._paths(req, number)
        tag = f"[{shot.id} #{number}]"

        meta = {
            "shot": shot.id, "pass": self.pass_name, "take": req.take, "seed": req.seed,
            "track": self.track, "mode": req.mode, "resolution": req.resolution,
            "ratio": req.body["parameters"]["ratio"], "number": number,
            "duration": req.duration,
            "prompt": req.prompt, "images": req.images, "backend": self.backend,
            "model": req.body["model"], "estimate": est,
        }
        task_id = job.get("task_id") if job and self._job_status(req) == "resume" else None
        reserved = 0.0
        if task_id:
            self.budget.reserve(est, force=True)  # already paid for or in flight
            reserved = est
            self.log(f"{tag} resuming task {task_id}")
        attempts = 0
        max_retries = int(self.wan_cfg.get("max_retries", 2))
        while True:
            if task_id is None:
                if self.stopped:
                    return None
                if not self.budget.reserve(est):
                    state.update_job(req.key, **meta, status="SKIPPED_BUDGET")
                    self.log(f"{tag} skipped: budget of {self.budget.limit} {self.currency} reached")
                    return None
                reserved = est
                try:
                    task_id = self.client.create(req.body, label=f"{shot.id} t{req.take} {req.resolution}")
                except (WanError, TransientError) as e:
                    self.budget.settle(reserved, 0)
                    state.update_job(req.key, **meta, status="FAILED", message=str(e))
                    if is_account_error(str(e)):
                        self._stop_for_account(tag, e)
                        return None
                    self.log(f"{tag} rejected: {e}")
                    if isinstance(e, TransientError) and not e.safe:
                        self.log(f"{tag} the request may have reached Alibaba before the connection failed. Check the "
                                 "task list in the Model Studio console before rendering this shot again, so it isn't paid twice.")
                    if is_content_refusal(str(e)):
                        self.log(f"{tag} that's Alibaba's content filter: reword the shot's text, then render it again.")
                    return None
                state.update_job(req.key, **meta, status="PENDING", task_id=task_id, submitted=time.time(), message=None)
                self.log(f"{tag} submitted ({req.mode}, {req.duration}s {req.resolution}, seed {req.seed})")

            try:
                result = self._poll(req.key, task_id)
            except _Cancelled:
                if self.client.cancel(task_id):
                    self.budget.settle(reserved, 0)
                    state.update_job(req.key, status="CANCELED", task_id=None, message="stopped before it started")
                    self.log(f"{tag} cancelled before Alibaba started it: not charged")
                else:
                    self.budget.settle(reserved, est)
                    self.log(f"{tag} Alibaba was already making it, so it will be charged; "
                             "render again later to collect it (it isn't paid twice)")
                return None
            except (WanError, TransientError) as e:
                self.budget.settle(reserved, 0)
                self.log(f"{tag} lost contact while polling ({e}); run again to resume")
                return None

            if result["status"] == "SUCCEEDED":
                try:
                    if not video.exists():
                        self.client.download(result["video_url"], video)
                    media.last_frame(video, frame)
                except Exception as e:
                    self.budget.settle(reserved, est)
                    state.update_job(req.key, **meta, status="SUCCEEDED", video_url=result["video_url"],
                                     message=f"download failed: {e}")
                    self.log(f"{tag} finished but download failed ({e}); run again within 24h to retry")
                    return None
                seconds = float(result.get("duration") or req.duration)
                cost = round(seconds * self.price, 4)
                self.budget.settle(reserved, cost)
                rec = state.update_job(
                    req.key, **meta, status="SUCCEEDED", video_url=result["video_url"],
                    file=self.project.rel(video), last_frame=self.project.rel(frame),
                    seconds=seconds, cost=cost, finished=time.time(), message=None,
                )
                self.log(f"{tag} done → {self.project.rel(video)} ({cost:.2f} {self.currency}{' simulated' if self.backend == 'fake' else ''})")
                return rec

            self.budget.settle(reserved, 0)  # failed tasks aren't billed
            reserved = 0.0
            if result["status"] == "UNKNOWN":
                self.log(f"{tag} task {task_id} expired or unknown; submitting again")
            else:
                attempts += 1
                self.log(f"{tag} {result['status'].lower()}: {result.get('message') or 'no reason given'}")
                if is_content_refusal(result.get("message")):
                    state.update_job(req.key, **meta, status="FAILED", message=result.get("message"))
                    self.log(f"{tag} Alibaba's content filter refused this shot, so retrying won't help. "
                             "Reword its text in shots.yaml or the character descriptions (names or words that "
                             "sound violent, hateful or political are the usual triggers), then render it again.")
                    return None
                if is_invalid_request(result.get("message")):
                    state.update_job(req.key, **meta, status="FAILED", message=result.get("message"))
                    self.log(f"{tag} Wan rejected the request itself (see the message above), so retrying won't help.")
                    return None
                if attempts > max_retries:
                    state.update_job(req.key, **meta, status="FAILED", message=result.get("message"))
                    return None
                self.log(f"{tag} retrying ({attempts}/{max_retries})")
            task_id = None

    def _poll(self, key: str, task_id: str) -> dict:
        interval = 0.3 if self.backend == "fake" else float(self.wan_cfg.get("poll_seconds", 15))
        deadline = time.time() + float(self.wan_cfg.get("max_wait_minutes", 60)) * 60
        last = None
        while True:
            if self.cancelled:
                raise _Cancelled()
            if time.time() > deadline:
                raise TransientError(f"task {task_id} is still running after {self.wan_cfg.get('max_wait_minutes', 60)} minutes")
            result = self.client.get(task_id)
            if result["status"] in TERMINAL:
                return result
            if result["status"] != last:
                self.project.state.update_job(key, status=result["status"])
                last = result["status"]
            for _ in range(int(max(interval, 0.3) / 0.3)):  # wake up soon after a Stop
                if self.cancelled:
                    break
                time.sleep(0.3)


class _Cancelled(Exception):
    """The run was stopped while waiting for a task."""


def track_name(project: Project, pass_name: str, resolution: str | None = None, ratio: str | None = None) -> str:
    """Where picks are kept: the pass alone for its own format, else the pass plus the format."""
    default_res = project.pass_config(pass_name)["resolution"]
    default_ratio = project.config.get("ratio") or "adaptive"
    # Each style keeps its own picks, so switching an episode's style back and forth keeps them.
    look = f"~{project.style_name}" if getattr(project, "style_name", None) else ""
    if (resolution or default_res) == default_res and (ratio or default_ratio) == default_ratio:
        return pass_name + look
    return f"{pass_name}@{resolution or default_res}@{ratio or default_ratio}{look}"


def current_takes(project: Project, shot: Shot, pass_name: str, resolution: str | None = None,
                  ratio: str | None = None) -> list[dict]:
    """Finished takes of the shot as it is now, in this format: the same prompt, pictures, length and
    settings. Takes of earlier versions, or of other formats, stay on disk but are left out."""
    done = project.state.succeeded(shot.id, pass_name)
    if not done:
        return []
    most = max(int(j.get("take", 1)) for j in done)
    keys = set()
    # Each take's fingerprint includes the backend it was made with (real or practice).
    for backend in {j.get("backend") or project.config["wan"].get("backend", "alibaba") for j in done}:
        try:
            reqs = Renderer(project, pass_name, takes=most, shot_ids=[shot.id], backend=backend,
                            log=lambda m: None, resolution=resolution, ratio=ratio).requests_for(shot)
        except ProjectError:
            continue
        keys |= {r.key for r in reqs}
    return sorted((j for j in done if j["key"] in keys), key=lambda j: j.get("take", 1))


def current_choice(project: Project, shot: Shot, pass_name: str, resolution: str | None = None,
                   ratio: str | None = None) -> dict | None:
    """The take to use: the one you picked if it belongs to the current version, else take 1."""
    takes = current_takes(project, shot, pass_name, resolution, ratio)
    picked = project.state.picked_key(shot.id, track_name(project, pass_name, resolution, ratio))
    for j in takes:
        if j["key"] == picked:
            return j
    return takes[0] if takes else None


def keep_take(project: Project, shot: Shot, pass_name: str = "draft", resolution: str | None = None,
              ratio: str | None = None, source: str | None = None) -> dict | None:
    """Adopt the take in use as the current version of a shot that changed since (its text, the
    bible, the photos), so it isn't rendered again. With `source`, adopt the take in use of another
    shot (when shots were renumbered and a take now belongs to a different shot). Returns the
    adopted take, or None when the shot is already current or has nothing to keep."""
    if current_takes(project, shot, pass_name, resolution, ratio):
        return None
    track = track_name(project, pass_name, resolution, ratio)
    old = project.state.chosen(source or shot.id, track)
    if not old or not old.get("file") or not project.path(old["file"]).exists():
        return None
    renderer = Renderer(project, pass_name, takes=1, shot_ids=[shot.id], log=lambda m: None,
                        resolution=resolution, ratio=ratio)
    try:
        req = renderer.requests_for(shot)[0]
    except ProjectError:
        return None
    fields = {k: v for k, v in old.items() if k not in ("key", "created", "updated")}
    fields.update(shot=shot.id, take=1, prompt=req.prompt, backend=renderer.backend, cost=0, estimate=0,
                  kept_from=old["key"], kept_at=time.time())
    if source:
        fields["kept_from_shot"] = source
    job = project.state.update_job(req.key, **fields)
    project.state.pick(shot.id, track, req.key)
    return job


def undo_keep(project: Project, shot: Shot, pass_name: str = "draft", resolution: str | None = None,
              ratio: str | None = None) -> list[str]:
    """Undoes `keep` for a shot: its kept takes of the current version are forgotten (the video files
    stay), so the shot renders again. Returns the keys removed."""
    removed = []
    for job in current_takes(project, shot, pass_name, resolution, ratio):
        if job.get("kept_from"):
            project.state.remove_job(job["key"])
            removed.append(job["key"])
    return removed
