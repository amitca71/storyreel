"""ffmpeg / ffprobe helpers."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


class MediaError(Exception):
    pass


def require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise MediaError(f"{tool} not found. Install ffmpeg (macOS: `brew install ffmpeg`, Windows: `winget install ffmpeg`).")
    return path


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    # ffmpeg changes the terminal's keyboard settings when it can read from it, and
    # parallel runs restore them wrongly (Enter then shows ^M). Keep it off the terminal.
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)


def probe(path: Path) -> dict:
    """Returns duration (s), width, height, fps, has_video, has_audio, audio_rate, audio_channels."""
    out = _run([require("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    if out.returncode != 0:
        raise MediaError(f"ffprobe failed on {path}: {out.stderr.strip()}")
    data = json.loads(out.stdout)
    info = {
        "duration": float(data.get("format", {}).get("duration") or 0),
        "has_video": False,
        "has_audio": False,
    }
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info["has_video"]:
            info["has_video"] = True
            info["width"], info["height"] = int(s["width"]), int(s["height"])
            num, _, den = (s.get("avg_frame_rate") or "30/1").partition("/")
            info["fps"] = round(float(num) / float(den or 1), 3) if float(den or 1) else 30.0
        elif s.get("codec_type") == "audio" and not info["has_audio"]:
            info["has_audio"] = True
            info["audio_rate"] = int(s.get("sample_rate") or 48000)
            info["audio_channels"] = int(s.get("channels") or 2)
    return info


PHOTO_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp", ".tif", ".tiff"}


def frame_size(ratio: str | None) -> tuple[int, int]:
    """The clip size for a photo shot in this shape (1080p)."""
    return {"9:16": (1080, 1920), "1:1": (1080, 1080), "4:3": (1440, 1080), "3:4": (1080, 1440),
            "21:9": (2520, 1080)}.get(ratio or "16:9", (1920, 1080))


def photo_clip(photo: Path, out: Path, seconds: float, fps: int = 30, size: tuple[int, int] = (1920, 1080),
               zoom: float = 1.08) -> Path:
    """A photo as a video clip of `seconds`: the whole photo over a blurred copy of itself (so a portrait
    photo fills a wide frame without being cropped), with a slow push-in to `zoom`."""
    w, h = size
    frames = max(1, round(seconds * fps))
    big_w, big_h = w * 2, h * 2  # zoom on a larger frame, so the motion stays smooth
    step = (zoom - 1) / frames
    graph = (f"[0:v]scale={big_w}:{big_h}:force_original_aspect_ratio=increase,crop={big_w}:{big_h},"
             f"boxblur=40:2,eq=brightness=-0.06[bg];"
             f"[0:v]scale={big_w}:{big_h}:force_original_aspect_ratio=decrease[fg];"
             f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,"
             f"zoompan=z='min(1+{step:.6f}*on,{zoom})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
             f":d={frames}:s={w}x{h}:fps={fps},format=yuv420p[v]")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.stem}.tmp{out.suffix}")
    result = _run([require("ffmpeg"), "-nostdin", "-y", "-v", "error", "-i", str(photo), "-filter_complex", graph,
                   "-map", "[v]", "-frames:v", str(frames), "-c:v", "libx264", "-crf", "18", "-preset", "medium",
                   str(tmp)])
    if result.returncode != 0 or not tmp.exists():
        raise MediaError(f"could not make a clip from {photo.name}: {result.stderr.strip()[-300:]}")
    tmp.replace(out)
    return out


def last_frame(video: Path, out: Path) -> Path:
    """Saves the final frame of a video as PNG (used to chain the next shot)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    # Seek close to the end and keep overwriting the output: the last decoded frame wins.
    result = _run([require("ffmpeg"), "-nostdin", "-y", "-v", "error", "-sseof", "-0.5", "-i", str(video),
                   "-update", "1", "-frames:v", "1000", str(out)])
    if result.returncode != 0 or not out.exists():
        raise MediaError(f"could not extract last frame of {video}: {result.stderr.strip()}")
    return out


def placeholder_video(out: Path, seconds: int, width: int, height: int, label: str) -> Path:
    """A free test clip for the fake backend."""
    out.parent.mkdir(parents=True, exist_ok=True)
    src = f"testsrc2=size={width}x{height}:rate=30:duration={seconds}"
    text = label.replace(":", r"\:").replace("'", "")
    base = [require("ffmpeg"), "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", src]
    tail = ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(out)]
    draw = f"drawtext=text='{text}':fontsize={max(16, height // 12)}:fontcolor=white:box=1:boxcolor=black@0.6:x=(w-tw)/2:y=(h-th)/2"
    result = _run(base + ["-vf", draw] + tail)
    if result.returncode != 0:  # drawtext needs fonts; fall back to the plain test pattern
        result = _run(base + tail)
    if result.returncode != 0:
        raise MediaError(f"ffmpeg failed: {result.stderr.strip()}")
    return out


def resize(src: Path, out: Path, width: int, height: int) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    result = _run([require("ffmpeg"), "-nostdin", "-y", "-v", "error", "-i", str(src),
                   "-vf", f"scale={width}:{height}:flags=lanczos", "-q:v", "2", str(out)])
    if result.returncode != 0 or not out.exists():
        raise MediaError(f"could not resize {src}: {result.stderr.strip()}")
    return out
